"""Cópias de segurança do banco.

- A cópia é tirada com o banco em uso (API de backup do SQLite), compactada e CIFRADA com a
  MW_CHAVE_CRIPTO. O arquivo sozinho não serve para nada: sem a chave, ninguém lê.
- Fica em instancia/backups. Levar esses arquivos para FORA do servidor (outro provedor,
  outro disco) é com vocês: um backup que mora no mesmo lugar do original cai junto com ele.
- A chave precisa estar guardada em outro lugar. Perdeu a chave, perdeu os backups.
- Restaurar nunca sobrescreve o banco em uso: grava um arquivo novo para você conferir.

Formato 2 (dez/2026): compacta e cifra em blocos de ~4 MB, com memória constante. O formato 1 cifrava o arquivo
inteiro de uma vez: com 200 medidores (banco de 375 MB), a cópia chegava a 706 MB de memória e a restauração a 955 MB,
mais do que sobra num servidor de 1 GB (medido com tools/teste_carga.py e um banco desse tamanho). Cada bloco leva o
número dele e a marca de último, cifrados junto: bloco que falte, troque de lugar ou arquivo cortado não restaura.
Cópias do formato 1 continuam restaurando.
"""
import gzip
import os
import sqlite3
import struct
import tempfile
import time
import zlib

from cryptography.fernet import Fernet, InvalidToken

from .config import criar_pasta_privada

SUFIXO = ".mwbackup"
MAGICO = b"MWBK2\n"
BLOCO = 4 * 1024 * 1024                # bytes compactados por bloco cifrado
LEITURA = 4 * 1024 * 1024              # bytes do banco lidos de cada vez
MAXIMO_TOKEN = 64 * 1024 * 1024        # um bloco cifrado nunca chega perto disto: arquivo estragado
_CABECA = struct.Struct(">QB")         # número do bloco, é o último (0/1)
_TAMANHO = struct.Struct(">I")


def pasta(cfg):
    caminho = os.path.join(cfg.pasta_instancia, "backups")
    criar_pasta_privada(caminho)
    return caminho


def listar(cfg):
    p = pasta(cfg)
    return sorted(os.path.join(p, n) for n in os.listdir(p) if n.endswith(SUFIXO))


def _cifrar_em_blocos(origem, saida, fernet):
    compactador = zlib.compressobj(6, zlib.DEFLATED, 31)        # 31 = formato gzip
    pendente, numero = bytearray(), 0

    def gravar(dados, ultimo):
        nonlocal numero
        token = fernet.encrypt(_CABECA.pack(numero, 1 if ultimo else 0) + bytes(dados))
        saida.write(_TAMANHO.pack(len(token)))
        saida.write(token)
        numero += 1

    saida.write(MAGICO)
    while True:
        parte = origem.read(LEITURA)
        if not parte:
            break
        pendente += compactador.compress(parte)
        while len(pendente) >= BLOCO:
            gravar(pendente[:BLOCO], False)
            del pendente[:BLOCO]
    pendente += compactador.flush()
    gravar(pendente, True)


def fazer(cfg, agora=None):
    """Tira uma cópia e apaga as mais antigas. Devolve o caminho do arquivo novo."""
    agora = time.time() if agora is None else agora
    destino = os.path.join(pasta(cfg), time.strftime("meterwatt-%Y%m%d-%H%M%S", time.localtime(agora)) + SUFIXO)
    descritor, temporario = tempfile.mkstemp(dir=pasta(cfg), suffix=".tmp")
    os.close(descritor)
    try:
        origem = sqlite3.connect(cfg.arquivo_banco, timeout=30)
        copia = sqlite3.connect(temporario)
        try:
            origem.backup(copia)
        finally:
            copia.close()
            origem.close()
        descritor = os.open(destino + ".parcial", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with open(temporario, "rb") as f, os.fdopen(descritor, "wb") as saida:
            _cifrar_em_blocos(f, saida, Fernet(cfg.chave_cripto))
    finally:
        if os.path.exists(temporario):
            os.remove(temporario)
    os.replace(destino + ".parcial", destino)
    for velho in listar(cfg)[:-cfg.backup_manter]:
        os.remove(velho)
    return destino


def _decifrar_em_blocos(entrada, saida, fernet):
    descompactador = zlib.decompressobj(31)
    esperado, terminou = 0, False
    while True:
        tamanho = entrada.read(_TAMANHO.size)
        if not tamanho:
            break
        if terminou:
            raise ValueError("Há dados depois do fim da cópia: o arquivo foi mexido.")
        if len(tamanho) < _TAMANHO.size or not 0 < _TAMANHO.unpack(tamanho)[0] <= MAXIMO_TOKEN:
            raise ValueError("Não foi possível abrir: o arquivo está corrompido.")
        token = entrada.read(_TAMANHO.unpack(tamanho)[0])
        try:
            claro = fernet.decrypt(token)
        except InvalidToken:
            raise ValueError("Não foi possível abrir: o arquivo está corrompido ou foi cifrado com outra chave.") from None
        numero, ultimo = _CABECA.unpack_from(claro)
        if numero != esperado:
            raise ValueError("Os blocos da cópia estão fora de ordem ou faltando: o arquivo foi mexido.")
        saida.write(descompactador.decompress(claro[_CABECA.size:]))
        esperado += 1
        terminou = bool(ultimo)
    if not terminou:
        raise ValueError("A cópia está incompleta (o arquivo foi cortado).")
    saida.write(descompactador.flush())


def restaurar(cfg, arquivo, destino):
    """Decifra `arquivo` em `destino` (que não pode existir) e confere se o banco está inteiro."""
    if os.path.exists(destino):
        raise FileExistsError(f"{destino} já existe. Escolha outro nome: o restaurar nunca sobrescreve.")
    fernet = Fernet(cfg.chave_cripto)
    descritor = os.open(destino, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with open(arquivo, "rb") as f, os.fdopen(descritor, "wb") as saida:
            if f.read(len(MAGICO)) == MAGICO:
                _decifrar_em_blocos(f, saida, fernet)
            else:                                   # formato 1: o arquivo inteiro num token só
                f.seek(0)
                try:
                    saida.write(gzip.decompress(fernet.decrypt(f.read())))
                except InvalidToken:
                    raise ValueError("Não foi possível abrir: o arquivo está corrompido ou foi cifrado com outra chave.") from None
    except BaseException:
        os.remove(destino)
        raise
    conn = sqlite3.connect(destino)
    try:
        resultado = conn.execute("PRAGMA integrity_check").fetchone()[0]
        contas = conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]
    finally:
        conn.close()
    if resultado != "ok":
        raise ValueError(f"O banco restaurado não passou na conferência: {resultado}")
    return {"arquivo": destino, "contas": contas}


def precisa(cfg, agora=None, horas=24):
    agora = time.time() if agora is None else agora
    copias = listar(cfg)
    return not copias or agora - os.path.getmtime(copias[-1]) > horas * 3600
