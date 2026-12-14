"""Chave e assinatura do firmware atualizado pela internet (firmware 3.8 em diante).

A chave PRIVADA fica com a equipe, FORA do servidor (num pendrive ou gerenciador de senhas, com cópia). É ela que
garante que só vocês conseguem mandar firmware para os medidores: quem invadir o servidor não tem como assinar.

1. Uma vez só, gere o par de chaves:
       python tools/assinar_firmware.py gerar-chave ~/chaves-meterwatt
   Ele grava a privada (firmware-privada.pem, só para você ler), escreve a pública em
   firmware/mwatt_pzem/chave_firmware.h (essa vai no repositório: não é segredo) e mostra a linha
   MW_FIRMWARE_CHAVE_PUBLICA=... para o .env do servidor.
   Grave essa versão do firmware em cada medidor pelo USB (os que não têm a chave não atualizam pela internet).

2. A cada versão nova:
   - Mude VERSAO_FW no mwatt_pzem.ino e exporte o binário (Arduino IDE: Sketch > Export Compiled Binary), com um
     config.h SEM nada de um medidor só (sem CHAVE_FABRICA): o mesmo arquivo vai para todos.
   - Assine:
       python tools/assinar_firmware.py assinar mwatt_pzem.ino.bin --versao 3.8.1 --chave ~/chaves-meterwatt/firmware-privada.pem
     Sai o arquivo mwatt_pzem.ino.bin.manifesto.
   - Publique no servidor (copie os dois arquivos para lá):
       docker compose exec app python -m meterwatt --publicar-firmware /dados/mwatt_pzem.ino.bin /dados/mwatt_pzem.ino.bin.manifesto --percentual 10
     Comece com poucos medidores (10%) e aumente com --percentual-firmware quando der certo.
"""
import argparse
import base64
import hashlib
import os
import re
import sys

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CABECALHO = os.path.join(RAIZ, "firmware", "mwatt_pzem", "chave_firmware.h")
VERSAO = re.compile(r"^\d{1,4}(\.\d{1,4}){0,2}$")


def texto_assinado(versao, tamanho, sha256, bancada=False):
    # Igual a src/meterwatt/firmware.py e atualizacao.h. A bancada (tools/bancada.py) assina outro texto.
    prefixo = "meterwatt-firmware-bancada" if bancada else "meterwatt-firmware"
    return f"{prefixo}\n{versao}\n{tamanho}\n{sha256}\n".encode()


def manifesto(versao, tamanho, sha256, assinatura_hex):
    return (f"versao={versao}\ntamanho={tamanho}\nsha256={sha256}\nassinatura={assinatura_hex}\n"
            f"caminho=/api/firmware/arquivo/{versao}\n")


def versao_no_binario(dados, versao):
    """O VERSAO_FW do .ino fica no binário como texto terminado em zero. Se a versão do manifesto não estiver lá, o
    medidor instalaria, ligaria com a versão antiga, veria a "nova" de novo e baixaria para sempre."""
    return versao.encode() + b"\0" in dados


def assinar_bytes(dados, versao, chave_privada, bancada=False):
    sha = hashlib.sha256(dados).hexdigest()
    assinatura = chave_privada.sign(texto_assinado(versao, len(dados), sha, bancada), ec.ECDSA(hashes.SHA256()))
    return manifesto(versao, len(dados), sha, assinatura.hex())


def cabecalho_c(ponto=None):
    """O ponto público (0x04 || X || Y, 65 bytes), no formato que a API PSA e a mbedTLS importam direto."""
    if ponto is None:
        corpo, tem = ", ".join(["0"] * 65), "false"
    else:
        corpo, tem = ",\n    ".join(", ".join(f"0x{b:02x}" for b in ponto[i:i + 13]) for i in range(0, 65, 13)), "true"
    return ("/*\n * Chave PÚBLICA que confere as atualizações do firmware pela internet (atualizacao.h), ECDSA P-256.\n"
            " * Gerada por tools/assinar_firmware.py gerar-chave. Não é segredo: pode ficar no repositório.\n"
            " * TEM_CHAVE_FIRMWARE false = este firmware não atualiza pela internet (só pelo USB ou pelo Wi-Fi de casa).\n */\n"
            f"#pragma once\n#include <stdint.h>\n\nstatic const bool TEM_CHAVE_FIRMWARE = {tem};\n"
            f"static const uint8_t CHAVE_FIRMWARE[65] = {{\n    {corpo}}};\n")


def gerar_chave(pasta, forcar=False):
    os.makedirs(pasta, exist_ok=True)
    privada_caminho = os.path.join(pasta, "firmware-privada.pem")
    if os.path.exists(privada_caminho) and not forcar:
        raise SystemExit(f"{privada_caminho} já existe. Trocar a chave exige regravar todos os medidores pelo USB; "
                         "se é isso mesmo, use --forcar.")
    chave = ec.generate_private_key(ec.SECP256R1())
    descritor = os.open(privada_caminho, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descritor, "wb") as f:
        f.write(chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    publica = chave.public_key()
    ponto = publica.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    with open(CABECALHO, "w", encoding="utf-8") as f:
        f.write(cabecalho_c(ponto))
    der = publica.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    print(f"Chave privada: {privada_caminho} (guarde com cópia, FORA do servidor; nunca no repositório)")
    print(f"Chave pública escrita em {os.path.relpath(CABECALHO, RAIZ)}")
    print(f"No .env do servidor:\nMW_FIRMWARE_CHAVE_PUBLICA={base64.b64encode(der).decode()}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="comando", required=True)
    g = sub.add_parser("gerar-chave", help="gera o par de chaves (uma vez só)")
    g.add_argument("pasta")
    g.add_argument("--forcar", action="store_true")
    a = sub.add_parser("assinar", help="assina um binário exportado pela Arduino IDE")
    a.add_argument("binario")
    a.add_argument("--versao", required=True)
    a.add_argument("--chave", required=True, help="a firmware-privada.pem")
    args = ap.parse_args(argv)
    if args.comando == "gerar-chave":
        gerar_chave(args.pasta, args.forcar)
        return 0
    if not VERSAO.match(args.versao):
        print("Versão precisa ser como 3.8.1", file=sys.stderr)
        return 2
    with open(args.binario, "rb") as f:
        dados = f.read()
    if not dados or dados[0] != 0xE9:
        print("Isso não parece um firmware de ESP32 (o arquivo .bin exportado começa com o byte 0xE9).", file=sys.stderr)
        return 2
    if not versao_no_binario(dados, args.versao):
        print(f"O binário não tem a versão {args.versao}: mude VERSAO_FW no mwatt_pzem.ino para \"{args.versao}\" e exporte "
              "de novo. Sem isso o medidor baixaria a mesma versão para sempre.", file=sys.stderr)
        return 2
    with open(args.chave, "rb") as f:
        chave = serialization.load_pem_private_key(f.read(), password=None)
    if not isinstance(chave, ec.EllipticCurvePrivateKey) or chave.curve.name != "secp256r1":
        print("A chave precisa ser a firmware-privada.pem (ECDSA P-256).", file=sys.stderr)
        return 2
    saida = args.binario + ".manifesto"
    with open(saida, "w", encoding="ascii") as f:
        f.write(assinar_bytes(dados, args.versao, chave))
    print(f"Manifesto assinado: {saida} (versão {args.versao}, {len(dados)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
