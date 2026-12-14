"""Cópias de segurança FORA do servidor, num armazenamento compatível com S3 (AWS S3, Cloudflare R2, Backblaze B2,
MinIO, Wasabi, Magalu Cloud...).

- Vai o arquivo que copia.py já gerou: compactado e CIFRADO com a MW_CHAVE_CRIPTO antes de sair do servidor. O
  provedor guarda bytes que não consegue ler (diferente de replicar o banco aberto, como o Litestream faz hoje: a
  versão 0.5 não cifra do lado de cá).
- Depois de enviar, confere o tamanho lá do outro lado. Uma vez por semana, baixa a cópia mais nova, decifra e
  confere o banco inteiro (o "teste de restauração" automático). Qualquer falha avisa pelo vigia.
- Sem biblioteca nova: o protocolo do S3 (assinatura AWS Signature Version 4) está aqui, em ~100 linhas, e é
  testado contra um S3 de mentira completo (moto) nos testes.
- Credencial recomendada: uma chave que só lê e grava neste bucket (e, se o provedor permitir, sem apagar: aí o
  servidor não apaga as antigas e quem apaga é a regra de ciclo de vida do bucket).
"""
import datetime
import hashlib
import hmac
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import copia

NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
ESTADO = "backup-remoto.json"


class ErroRemoto(Exception):
    pass


def _cod(texto, seguro="-_.~"):
    return urllib.parse.quote(texto, safe=seguro)


PARTE = 1024 * 1024            # leitura e escrita em partes: a memória não cresce com o tamanho da cópia

class S3:
    """Cliente mínimo de S3: enviar, baixar, listar, apagar e conferir um objeto."""

    def __init__(self, endpoint, regiao, bucket, chave_id, segredo, estilo="caminho", tempo=60):
        partes = urllib.parse.urlsplit(endpoint.rstrip("/"))
        if partes.scheme not in ("https", "http") or not partes.netloc:
            raise ErroRemoto("MW_BACKUP_S3_ENDPOINT precisa ser um endereço https:// (ex.: https://s3.sa-east-1.amazonaws.com).")
        self.esquema, self.servidor = partes.scheme, partes.netloc
        self.regiao, self.bucket, self.chave_id, self.segredo = regiao, bucket, chave_id, segredo
        self.virtual, self.tempo = estilo == "virtual", tempo
        self.contexto = ssl.create_default_context()

    def _assinar(self, metodo, caminho, busca, cabecalhos, corpo_hash, agora):
        data_hora = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(agora))
        dia = data_hora[:8]
        cabecalhos = {**cabecalhos, "x-amz-date": data_hora, "x-amz-content-sha256": corpo_hash}
        nomes = sorted(k.lower() for k in cabecalhos)
        valores = {k.lower(): " ".join(str(v).split()) for k, v in cabecalhos.items()}
        busca_canonica = "&".join(f"{_cod(k)}={_cod(v)}" for k, v in sorted(busca.items()))
        canonica = "\n".join([metodo, _cod(caminho, "/-_.~"), busca_canonica,
                              "".join(f"{n}:{valores[n]}\n" for n in nomes), ";".join(nomes), corpo_hash])
        escopo = f"{dia}/{self.regiao}/s3/aws4_request"
        texto = f"AWS4-HMAC-SHA256\n{data_hora}\n{escopo}\n{hashlib.sha256(canonica.encode()).hexdigest()}"
        chave = ("AWS4" + self.segredo).encode()
        for parte in (dia, self.regiao, "s3", "aws4_request"):
            chave = hmac.new(chave, parte.encode(), hashlib.sha256).digest()
        assinatura = hmac.new(chave, texto.encode(), hashlib.sha256).hexdigest()
        cabecalhos["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={self.chave_id}/{escopo}, "
                                       f"SignedHeaders={';'.join(nomes)}, Signature={assinatura}")
        return cabecalhos

    def _pedir(self, metodo, chave="", busca=None, corpo=b"", esperado=(200,), arquivo=None, destino=None):
        """`arquivo`: envia esse arquivo aberto (PUT) sem ler tudo para a memória. `destino`: grava a resposta nele."""
        busca = busca or {}
        servidor = f"{self.bucket}.{self.servidor}" if self.virtual else self.servidor
        caminho = "/" + chave if self.virtual else f"/{self.bucket}" + ("/" + chave if chave else "/")
        extras = {}
        if arquivo is not None:
            resumo = hashlib.sha256()
            for parte in iter(lambda: arquivo.read(PARTE), b""):
                resumo.update(parte)
            corpo_hash, tamanho = resumo.hexdigest(), arquivo.tell()
            arquivo.seek(0)
            corpo, extras = arquivo, {"Content-Length": str(tamanho)}
        else:
            corpo_hash = hashlib.sha256(corpo).hexdigest()
        cabecalhos = self._assinar(metodo, caminho, busca, {"host": servidor}, corpo_hash, time.time())
        url = f"{self.esquema}://{servidor}{_cod(caminho, '/-_.~')}"
        if busca:
            url += "?" + "&".join(f"{_cod(k)}={_cod(v)}" for k, v in sorted(busca.items()))
        if metodo == "PUT":
            extras["Content-Type"] = "application/octet-stream"
        pedido = urllib.request.Request(url, data=corpo if metodo == "PUT" else None, method=metodo,
                                        headers={**extras, **{k: v for k, v in cabecalhos.items() if k != "host"}})
        try:
            with urllib.request.urlopen(pedido, timeout=self.tempo, context=self.contexto if self.esquema == "https" else None) as r:
                if r.status not in esperado:
                    raise ErroRemoto(f"{metodo} respondeu {r.status}")
                if destino is not None:
                    for parte in iter(lambda: r.read(PARTE), b""):
                        destino.write(parte)
                    return r.status, dict(r.headers), b""
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            if e.code in esperado:
                return e.code, dict(e.headers), e.read()
            detalhe = e.read()[:300].decode("utf-8", "replace")
            raise ErroRemoto(f"{metodo} {chave or '(bucket)'}: HTTP {e.code} {_resumo_erro(detalhe)}") from None
        except (urllib.error.URLError, OSError) as e:
            raise ErroRemoto(f"{metodo} {chave or '(bucket)'}: sem conexão com o armazenamento ({e})") from None

    def enviar(self, chave, dados):
        self._pedir("PUT", chave, corpo=dados)

    def enviar_arquivo(self, chave, caminho):
        """Envia um arquivo em partes (memória constante, qualquer tamanho até o limite de um PUT do S3)."""
        with open(caminho, "rb") as f:
            self._pedir("PUT", chave, arquivo=f)

    def baixar(self, chave):
        return self._pedir("GET", chave)[2]

    def baixar_para(self, chave, caminho):
        with open(caminho, "wb") as f:
            self._pedir("GET", chave, destino=f)

    def tamanho(self, chave):
        status, cab, _ = self._pedir("HEAD", chave, esperado=(200, 404))
        return int(cab.get("Content-Length", 0)) if status == 200 else None

    def apagar(self, chave):
        self._pedir("DELETE", chave, esperado=(200, 204))

    def listar(self, prefixo):
        nomes, marca = [], None
        while True:
            busca = {"list-type": "2", "prefix": prefixo}
            if marca:
                busca["continuation-token"] = marca
            raiz = ET.fromstring(self._pedir("GET", busca=busca)[2][:5_000_000])
            nomes += [c.findtext(f"{NS}Key") for c in raiz.findall(f"{NS}Contents")]
            if raiz.findtext(f"{NS}IsTruncated") != "true":
                return sorted(n for n in nomes if n)
            marca = raiz.findtext(f"{NS}NextContinuationToken")


def _resumo_erro(xml_texto):
    try:
        raiz = ET.fromstring(xml_texto)
        return raiz.findtext("Code") or raiz.findtext(f"{NS}Code") or ""
    except ET.ParseError:
        return ""


def cliente(cfg):
    if not cfg.backup_s3_bucket:
        return None
    return S3(cfg.backup_s3_endpoint, cfg.backup_s3_regiao, cfg.backup_s3_bucket, cfg.backup_s3_chave_id,
              cfg.backup_s3_segredo, cfg.backup_s3_estilo)


def _estado(cfg):
    try:
        with open(os.path.join(cfg.pasta_instancia, ESTADO), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _gravar_estado(cfg, **mudancas):
    estado = {**_estado(cfg), **mudancas}
    caminho = os.path.join(cfg.pasta_instancia, ESTADO)
    with open(caminho + ".tmp", "w", encoding="utf-8") as f:
        json.dump(estado, f)
    os.replace(caminho + ".tmp", caminho)
    return estado


def estado(cfg):
    """{"ultimo_envio": instante, "ultima_conferencia": instante, "ultimo_erro": texto} (o que já houve)."""
    return _estado(cfg)


def enviar(cfg, arquivo, agora=None):
    """Envia uma cópia (já cifrada) e confere o tamanho do lado de lá. Apaga as remotas além de MW_BACKUP_S3_MANTER."""
    s3 = cliente(cfg)
    if s3 is None:
        return None
    agora = time.time() if agora is None else agora
    nome = cfg.backup_s3_prefixo + os.path.basename(arquivo)
    try:
        s3.enviar_arquivo(nome, arquivo)
        if s3.tamanho(nome) != os.path.getsize(arquivo):
            raise ErroRemoto("o arquivo chegou com outro tamanho")
        if cfg.backup_s3_manter:
            remotos = [n for n in s3.listar(cfg.backup_s3_prefixo) if n.endswith(copia.SUFIXO)]
            for velho in remotos[:-cfg.backup_s3_manter]:
                s3.apagar(velho)
    except ErroRemoto as e:
        _gravar_estado(cfg, ultimo_erro=str(e)[:300], ultimo_erro_em=agora)
        raise
    _gravar_estado(cfg, ultimo_envio=agora, ultimo_arquivo=nome, ultimo_erro=None)
    return nome


def listar(cfg):
    s3 = cliente(cfg)
    if s3 is None:
        raise ErroRemoto("Sem armazenamento externo configurado (MW_BACKUP_S3_BUCKET).")
    return [n for n in s3.listar(cfg.backup_s3_prefixo) if n.endswith(copia.SUFIXO)]


def baixar_e_restaurar(cfg, nome, destino):
    """Baixa uma cópia remota, decifra em `destino` (arquivo novo) e confere o banco. Nunca toca no banco em uso."""
    s3 = cliente(cfg)
    if s3 is None:
        raise ErroRemoto("Sem armazenamento externo configurado (MW_BACKUP_S3_BUCKET).")
    if not nome.startswith(cfg.backup_s3_prefixo):
        nome = cfg.backup_s3_prefixo + nome
    temporario = destino + ".baixado"
    s3.baixar_para(nome, temporario)
    try:
        return copia.restaurar(cfg, temporario, destino)
    finally:
        os.remove(temporario)


def conferir(cfg, agora=None):
    """Teste de restauração: a cópia remota mais nova abre com a chave e o banco está inteiro."""
    import tempfile
    agora = time.time() if agora is None else agora
    try:
        nomes = listar(cfg)
        if not nomes:
            raise ErroRemoto("nenhuma cópia no armazenamento externo")
        with tempfile.TemporaryDirectory() as pasta:
            r = baixar_e_restaurar(cfg, nomes[-1], os.path.join(pasta, "conferencia.db"))
    except (ErroRemoto, ValueError) as e:
        _gravar_estado(cfg, ultimo_erro=f"conferência: {e}"[:300], ultimo_erro_em=agora)
        raise ErroRemoto(f"conferência: {e}") from None
    _gravar_estado(cfg, ultima_conferencia=agora, ultima_conferida=nomes[-1], ultimo_erro=None)
    return {"arquivo": nomes[-1], "contas": r["contas"]}


def precisa_conferir(cfg, agora=None, dias=7):
    agora = time.time() if agora is None else agora
    return agora - (_estado(cfg).get("ultima_conferencia") or 0) > dias * 86400


def iso(instante):
    return datetime.datetime.fromtimestamp(instante).isoformat(timespec="minutes") if instante else None
