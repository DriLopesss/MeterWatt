"""Cópias de segurança: cifradas, restauráveis e com limpeza das antigas."""
import os
import sqlite3

import pytest

from conftest import conta_pronta
from meterwatt import config, copia


def test_backup_cifrado_e_restauracao(cliente, plataforma, tmp_path):
    conta_pronta(cliente, plataforma)
    arquivo = copia.fazer(plataforma.cfg)
    bruto = open(arquivo, "rb").read()
    assert b"ana@exemplo.com.br" not in bruto and b"SQLite format" not in bruto      # nada legível sem a chave
    if os.name != "nt":   # o Windows não tem as permissões 600 do Linux (lá vale a da pasta do usuário)
        assert oct(os.stat(arquivo).st_mode)[-3:] == "600"
    destino = str(tmp_path / "restaurado.sqlite3")
    r = copia.restaurar(plataforma.cfg, arquivo, destino)
    assert r["contas"] == 1
    conn = sqlite3.connect(destino)
    assert conn.execute("SELECT email FROM usuarios").fetchone()[0] == "ana@exemplo.com.br"
    conn.close()
    with pytest.raises(FileExistsError):
        copia.restaurar(plataforma.cfg, arquivo, destino)                         # nunca sobrescreve


def test_outra_chave_ou_arquivo_estragado_nao_abre(cliente, plataforma, ambiente, tmp_path):
    arquivo = copia.fazer(plataforma.cfg)
    outra = config.carregar({**ambiente, "MW_CHAVE_CRIPTO": config.gerar_chave()})
    with pytest.raises(ValueError):
        copia.restaurar(outra, arquivo, str(tmp_path / "a.sqlite3"))
    with open(arquivo, "r+b") as f:
        f.seek(100)
        f.write(b"XXXX")
    with pytest.raises(ValueError):
        copia.restaurar(plataforma.cfg, arquivo, str(tmp_path / "b.sqlite3"))
    assert not os.path.exists(tmp_path / "a.sqlite3") and not os.path.exists(tmp_path / "b.sqlite3")


def test_guarda_so_as_mais_novas(plataforma, ambiente):
    cfg = config.carregar({**ambiente, "MW_BACKUP_MANTER": "3"})
    for i in range(5):
        copia.fazer(cfg, agora=1_800_000_000 + i * 86400)
    nomes = copia.listar(cfg)
    assert len(nomes) == 3 and nomes == sorted(nomes)
    assert not copia.precisa(cfg) and copia.precisa(cfg, agora=os.path.getmtime(nomes[-1]) + 25 * 3600)


# ------------------------------------------------------------------ formato 2: em blocos, memória constante

@pytest.fixture
def blocos_pequenos(monkeypatch):
    """Blocos de 4 KB: um banco pequeno já vira vários blocos (o de verdade usa 4 MB)."""
    monkeypatch.setattr(copia, "BLOCO", 4096)
    monkeypatch.setattr(copia, "LEITURA", 4096)


def _cheio(plataforma, cliente):
    conta_pronta(cliente, plataforma)
    with plataforma.db() as conn:                      # dados que não compactam muito: vários blocos
        conn.execute("CREATE TABLE enchimento (x BLOB)")
        conn.executemany("INSERT INTO enchimento VALUES (?)", [(os.urandom(2000),) for _ in range(40)])
    return copia.fazer(plataforma.cfg)


def _blocos(caminho):
    import struct
    dados = open(caminho, "rb").read()
    assert dados.startswith(copia.MAGICO)
    pos, partes = len(copia.MAGICO), []
    while pos < len(dados):
        n = struct.unpack(">I", dados[pos:pos + 4])[0]
        partes.append(dados[pos:pos + 4 + n])
        pos += 4 + n
    return partes


def test_formato_2_em_blocos_restaura(cliente, plataforma, tmp_path, blocos_pequenos):
    arquivo = _cheio(plataforma, cliente)
    assert len(_blocos(arquivo)) > 5
    assert oct(os.stat(arquivo).st_mode & 0o777) == "0o600" or os.name == "nt"
    r = copia.restaurar(plataforma.cfg, arquivo, str(tmp_path / "r.db"))
    assert r["contas"] == 1
    assert sqlite3.connect(r["arquivo"]).execute("SELECT COUNT(*) FROM enchimento").fetchone()[0] == 40


@pytest.mark.parametrize("estrago", ["cortado", "trocados", "faltando", "sobra", "outra_chave"])
def test_formato_2_recusa_arquivo_mexido(cliente, plataforma, ambiente, tmp_path, blocos_pequenos, estrago):
    arquivo = _cheio(plataforma, cliente)
    partes = _blocos(arquivo)
    cfg = plataforma.cfg
    if estrago == "cortado":
        novas = partes[:-1]                                   # sem o último bloco
    elif estrago == "trocados":
        novas = [partes[1], partes[0]] + partes[2:]
    elif estrago == "faltando":
        novas = partes[:2] + partes[3:]
    elif estrago == "sobra":
        novas = partes + [partes[0]]                          # algo depois do fim
    else:
        novas = partes
        cfg = config.carregar({**ambiente, "MW_CHAVE_CRIPTO": config.gerar_chave()})
    mexido = tmp_path / "mexido.mwbackup"
    mexido.write_bytes(copia.MAGICO + b"".join(novas))
    destino = tmp_path / "r.db"
    with pytest.raises(ValueError):
        copia.restaurar(cfg, str(mexido), str(destino))
    assert not destino.exists()                               # nada pela metade fica para trás


def test_formato_1_antigo_ainda_restaura(cliente, plataforma, tmp_path):
    """Cópias feitas antes de dez/2026 (o arquivo inteiro num token só)."""
    import gzip
    from cryptography.fernet import Fernet
    conta_pronta(cliente, plataforma)
    banco_copia = tmp_path / "copia.db"
    origem = sqlite3.connect(plataforma.cfg.arquivo_banco)
    destino = sqlite3.connect(banco_copia)
    origem.backup(destino)
    origem.close()
    destino.close()
    antigo = tmp_path / "meterwatt-20261101-030000.mwbackup"
    antigo.write_bytes(Fernet(plataforma.cfg.chave_cripto).encrypt(gzip.compress(banco_copia.read_bytes())))
    assert copia.restaurar(plataforma.cfg, str(antigo), str(tmp_path / "r.db"))["contas"] == 1
