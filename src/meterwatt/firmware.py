"""Atualização do firmware dos medidores pela internet (firmware 3.8 em diante; o lado do medidor está em
firmware/mwatt_pzem/atualizacao.h).

- A equipe assina cada versão FORA do servidor (tools/assinar_firmware.py, ECDSA P-256). O servidor só guarda e
  entrega; ele confere a assinatura antes de aceitar uma versão (MW_FIRMWARE_CHAVE_PUBLICA), mas quem garante é o
  medidor, que confere com a chave gravada nele. Invadir o servidor não basta para mandar firmware aos medidores.
- Só medidores pareados baixam: entram com o próprio id e a senha própria (HTTP Basic), conferida pelo HMAC que o
  pareamento guardou (medidores_conhecidos). O binário nunca fica público.
- Envio escalonado: cada versão vale para um percentual dos medidores (sorteio fixo por id), começando pequeno.
- Versão retirada para de ser oferecida na hora. Ninguém recebe versão menor ou igual à que já tem.
"""
import base64
import binascii
import hashlib
import hmac
import os
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_der_public_key

from .config import criar_pasta_privada

VERSAO = re.compile(r"^\d{1,4}(\.\d{1,4}){0,2}$")
TAMANHO_MAXIMO = 4 * 1024 * 1024


def tupla(versao):
    partes = [int(p) for p in versao.split(".")]
    return tuple(partes + [0] * (3 - len(partes)))


def texto_assinado(versao, tamanho, sha256, bancada=False):
    """O que a equipe assina. Na bancada (MW_FIRMWARE_BANCADA, tools/bancada.py) o texto é outro de propósito: uma
    versão de teste nunca confere num medidor de produção, nem se alguém trocar as chaves por engano."""
    prefixo = "meterwatt-firmware-bancada" if bancada else "meterwatt-firmware"
    return f"{prefixo}\n{versao}\n{tamanho}\n{sha256}\n".encode()


def ler_manifesto(texto):
    campos = {}
    for linha in texto.splitlines():
        if "=" in linha:
            k, v = linha.split("=", 1)
            campos[k.strip()] = v.strip()
    versao, sha, assinatura = campos.get("versao", ""), campos.get("sha256", ""), campos.get("assinatura", "")
    if not VERSAO.match(versao) or not re.fullmatch(r"[0-9a-f]{64}", sha) or not re.fullmatch(r"(?:[0-9a-f]{2}){8,72}", assinatura):
        raise ValueError("Manifesto fora do formato (gere com tools/assinar_firmware.py assinar).")
    try:
        tamanho = int(campos.get("tamanho", ""))
    except ValueError:
        raise ValueError("Manifesto sem tamanho.") from None
    return {"versao": versao, "tamanho": tamanho, "sha256": sha, "assinatura": assinatura}


class Firmware:
    def __init__(self, plataforma):
        self.p = plataforma
        self.limite = plataforma.limitador("firmware_medidor", 30, 3600)

    @property
    def pasta(self):
        caminho = os.path.join(self.p.cfg.pasta_instancia, "firmware")
        criar_pasta_privada(caminho)
        return caminho

    def _chave_publica(self):
        texto = self.p.cfg.firmware_chave_publica
        if not texto:
            raise ValueError("Defina MW_FIRMWARE_CHAVE_PUBLICA (tools/assinar_firmware.py gerar-chave mostra a linha).")
        chave = load_der_public_key(base64.b64decode(texto))
        if not isinstance(chave, ec.EllipticCurvePublicKey) or chave.curve.name != "secp256r1":
            raise ValueError("MW_FIRMWARE_CHAVE_PUBLICA precisa ser uma chave ECDSA P-256.")
        return chave

    # ------------------------------------------------------------ equipe (linha de comando)

    def publicar(self, binario, manifesto, percentual=10):
        with open(manifesto, encoding="ascii") as f:
            m = ler_manifesto(f.read())
        with open(binario, "rb") as f:
            dados = f.read()
        if len(dados) != m["tamanho"] or hashlib.sha256(dados).hexdigest() != m["sha256"]:
            raise ValueError("O binário não é o do manifesto (tamanho ou SHA-256 diferentes).")
        if not dados or dados[0] != 0xE9 or len(dados) > TAMANHO_MAXIMO:
            raise ValueError("Isso não parece um firmware de ESP32.")
        try:
            self._chave_publica().verify(bytes.fromhex(m["assinatura"]),
                                         texto_assinado(m["versao"], m["tamanho"], m["sha256"], self.p.cfg.firmware_bancada),
                                         ec.ECDSA(hashes.SHA256()))
        except InvalidSignature:
            outra = "de produção" if self.p.cfg.firmware_bancada else "da bancada (tools/bancada.py)"
            raise ValueError("A assinatura não confere com MW_FIRMWARE_CHAVE_PUBLICA: o medidor recusaria esta versão. "
                             f"(Uma assinatura {outra} também não serve aqui.)") from None
        conn = self.p.db()
        if conn.execute("SELECT 1 FROM firmwares WHERE versao = ?", (m["versao"],)).fetchone():
            raise ValueError(f"A versão {m['versao']} já foi publicada. Cada versão nova precisa de um número novo.")
        destino = os.path.join(self.pasta, f"{m['versao']}.bin")
        with open(destino + ".parcial", "wb") as f:
            f.write(dados)
        os.chmod(destino + ".parcial", 0o600)
        os.replace(destino + ".parcial", destino)
        with conn:
            conn.execute("INSERT INTO firmwares (versao, tamanho, sha256, assinatura, percentual, publicado_em) VALUES (?, ?, ?, ?, ?, ?)",
                         (m["versao"], m["tamanho"], m["sha256"], m["assinatura"], self._percentual(percentual), self.p.agora()))
        return m["versao"]

    @staticmethod
    def _percentual(valor):
        valor = int(valor)
        if not 0 <= valor <= 100:
            raise ValueError("O percentual vai de 0 a 100.")
        return valor

    def mudar_percentual(self, versao, percentual):
        conn = self.p.db()
        with conn:
            if not conn.execute("UPDATE firmwares SET percentual = ? WHERE versao = ? AND retirado_em IS NULL",
                                (self._percentual(percentual), versao)).rowcount:
                raise ValueError(f"Versão {versao} não encontrada (ou retirada).")

    def retirar(self, versao):
        conn = self.p.db()
        with conn:
            if not conn.execute("UPDATE firmwares SET retirado_em = ? WHERE versao = ? AND retirado_em IS NULL",
                                (self.p.agora(), versao)).rowcount:
                raise ValueError(f"Versão {versao} não encontrada (ou já retirada).")

    def listar(self):
        conn = self.p.db()
        saida = []
        for r in conn.execute("SELECT * FROM firmwares ORDER BY publicado_em"):
            com = conn.execute("SELECT COUNT(*) FROM medidores WHERE fw = ?", (r["versao"],)).fetchone()[0]
            saida.append({"versao": r["versao"], "tamanho": r["tamanho"], "percentual": r["percentual"],
                          "publicado_em": self.p.iso(r["publicado_em"]), "retirado": r["retirado_em"] is not None,
                          "medidores_com_ela": com})
        return saida

    # ------------------------------------------------------------ medidor (HTTP)

    def autenticar(self, cabecalho, ip=None):
        """Medidor pareado com a senha própria certa: devolve o id. Senão, None (e conta a tentativa)."""
        agora = self.p.agora()
        if self.limite.esgotado(ip or "-", agora):
            return None
        mid = None
        if cabecalho and cabecalho.startswith("Basic "):
            try:
                texto = base64.b64decode(cabecalho[6:].strip(), validate=True).decode("ascii")
                mid, segredo = texto.split(":", 1)
            except (binascii.Error, UnicodeDecodeError, ValueError):
                mid = None
            if mid:
                conn = self.p.db()
                linha = conn.execute("SELECT c.segredo_hmac FROM medidores_conhecidos c JOIN medidores m ON m.id = c.id "
                                     "WHERE c.id = ?", (mid,)).fetchone()
                if linha and linha["segredo_hmac"] and hmac.compare_digest(self.p.cofre.hmac("medidor:" + segredo), linha["segredo_hmac"]):
                    return mid
        self.limite.registrar(ip or "-", agora)
        return None

    @staticmethod
    def _no_grupo(mid, versao, percentual):
        if percentual >= 100:
            return True
        sorteio = int.from_bytes(hashlib.sha256(f"{versao}:{mid}".encode()).digest()[:4], "big") % 100
        return sorteio < percentual

    def novidade(self, mid, atual):
        """A versão mais nova que este medidor deve receber, ou None."""
        try:
            atual_t = tupla(atual) if VERSAO.match(atual or "") else (0, 0, 0)
        except ValueError:
            atual_t = (0, 0, 0)
        conn = self.p.db()
        candidatas = [r for r in conn.execute("SELECT * FROM firmwares WHERE retirado_em IS NULL")
                      if tupla(r["versao"]) > atual_t and self._no_grupo(mid, r["versao"], r["percentual"])]
        if not candidatas:
            return None
        r = max(candidatas, key=lambda x: tupla(x["versao"]))
        return (f"versao={r['versao']}\ntamanho={r['tamanho']}\nsha256={r['sha256']}\nassinatura={r['assinatura']}\n"
                f"caminho=/api/firmware/arquivo/{r['versao']}\n")

    def arquivo(self, mid, versao):
        """Caminho do binário, se esta versão está liberada para este medidor."""
        if not VERSAO.match(versao or ""):
            return None
        r = self.p.db().execute("SELECT * FROM firmwares WHERE versao = ? AND retirado_em IS NULL", (versao,)).fetchone()
        if not r or not self._no_grupo(mid, versao, r["percentual"]):
            return None
        caminho = os.path.join(self.pasta, f"{versao}.bin")
        return caminho if os.path.exists(caminho) else None
