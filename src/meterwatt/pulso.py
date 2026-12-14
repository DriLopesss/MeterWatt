"""Pulso: avisa um serviço de fora que o servidor está vivo, para alguém ser avisado quando ele cair.

O vigia (vigia.py) só manda e-mail com o servidor de pé. Se a máquina desliga, trava ou fica sem rede, ninguém fica
sabendo. Com MW_PULSO_URL, a cada 5 minutos as tarefas conferem a saúde do servidor e, só se estiver tudo bem, chamam
esse endereço (o "heartbeat" de um serviço de monitoramento). Quando o sinal para de chegar, é o serviço de fora que
avisa. Vale qualquer serviço que aceite um GET num endereço próprio.

Não manda nada de ninguém: é um GET vazio. O endereço tem um código secreto, então nunca vai para o registro (só o
nome do site).
"""
import logging
import urllib.error
import urllib.request
from urllib.parse import urlparse

from . import VERSAO

log = logging.getLogger("meterwatt.pulso")
TEMPO_S = 10


def _url_local(cfg):
    host = cfg.http_host if cfg.http_host not in ("", "0.0.0.0", "::", "localhost") else "127.0.0.1"
    host = f"[{host}]" if ":" in host else host
    return f"http://{host}:{cfg.http_porta}/api/publico/saude"


def saude(plataforma, checar_site=True):
    """(True, None) se o servidor está bem; senão (False, o motivo)."""
    try:
        plataforma.db().execute("SELECT 1").fetchone()
    except Exception as erro:          # noqa: BLE001 - qualquer falha do banco é motivo para não dar o sinal
        return False, f"o banco não respondeu ({type(erro).__name__})"
    if plataforma.mqtt_conectado is False:
        return False, "o servidor está sem conexão com o broker MQTT (os medidores não chegam)"
    if checar_site:
        try:
            local = urllib.request.build_opener(urllib.request.ProxyHandler({}))    # o próprio site, nunca por proxy
            with local.open(_url_local(plataforma.cfg), timeout=TEMPO_S) as r:
                if r.status != 200:
                    return False, f"o site respondeu {r.status}"
        except (OSError, urllib.error.URLError) as erro:
            return False, f"o site não respondeu ({type(erro).__name__})"
    return True, None


def enviar(plataforma, rodada_ok=True, checar_site=True):
    """Uma vez por rodada das tarefas. Devolve True (sinal dado), False (não deu) ou None (sem MW_PULSO_URL)."""
    url = plataforma.cfg.pulso_url
    if not url:
        return None
    site = urlparse(url).hostname
    ok, motivo = (True, None) if rodada_ok else (False, "as tarefas periódicas falharam nesta rodada")
    if ok:
        ok, motivo = saude(plataforma, checar_site)
    if ok:
        pedido = urllib.request.Request(url, headers={"User-Agent": f"MeterWatt/{VERSAO} (pulso)"})
        try:
            with urllib.request.urlopen(pedido, timeout=TEMPO_S) as r:
                if not 200 <= r.status < 300:
                    ok, motivo = False, f"{site} respondeu {r.status}"
        except urllib.error.HTTPError as erro:
            ok, motivo = False, f"{site} respondeu {erro.code}"
        except (OSError, urllib.error.URLError) as erro:
            ok, motivo = False, f"{site} não respondeu ({type(erro).__name__})"
    if ok:
        log.debug("Pulso enviado para %s", site)
    else:
        log.warning("Pulso NÃO enviado: %s", motivo)
    try:
        plataforma.operacao.guardar("pulso", {"enviado": ok, "motivo": motivo, "site": site})
    except Exception:                  # noqa: BLE001 - o painel é detalhe; o sinal é o que importa
        log.exception("Pulso: não deu para guardar o estado para o painel")
    return ok
