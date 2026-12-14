"""Pulso (MW_PULSO_URL): o servidor só dá o sinal para o serviço de fora quando está bem."""
import http.server
import logging
import socket
import threading

import pytest
from werkzeug.serving import make_server

from meterwatt import config, pulso
from meterwatt.mensageiro import MensageiroMemoria
from meterwatt.plataforma import Plataforma
from meterwatt.web import criar_app

SEGREDO = "a1b2c3d4-codigo-secreto"


def porta_livre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServicoDeFora:
    """O serviço de monitoramento: anota cada sinal (caminho e User-Agent) e pode responder com erro."""

    def __init__(self):
        self.recebidos, self.status = [], 200
        dono = self

        class Tratador(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                dono.recebidos.append((self.path, self.headers.get("User-Agent")))
                self.send_response(dono.status)
                self.end_headers()

            def log_message(self, *a):
                pass
        self.servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Tratador)
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.servidor.server_address[1]}/ping/{SEGREDO}"


@pytest.fixture
def fora():
    s = ServicoDeFora()
    yield s
    s.servidor.shutdown()


@pytest.fixture
def mundo(tmp_path, relogio, fora):
    porta = porta_livre()
    cfg = config.carregar({"MW_PASTA_INSTANCIA": str(tmp_path / "i"), "MW_PULSO_URL": fora.url, "MW_HTTP_PORTA": str(porta)})
    p = Plataforma(cfg, MensageiroMemoria(), relogio=relogio)
    site = make_server("127.0.0.1", porta, criar_app(p), threaded=True)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    yield p
    site.shutdown()
    p.fechar_conexao_da_thread()


def test_tudo_bem_da_o_sinal(mundo, fora):
    assert pulso.enviar(mundo) is True
    assert fora.recebidos == [(f"/ping/{SEGREDO}", f"MeterWatt/{pulso.VERSAO} (pulso)")]


def test_sem_endereco_nao_faz_nada(tmp_path, relogio):
    p = Plataforma(config.carregar({"MW_PASTA_INSTANCIA": str(tmp_path / "i")}), MensageiroMemoria(), relogio=relogio)
    assert pulso.enviar(p) is None
    p.fechar_conexao_da_thread()


@pytest.mark.parametrize("quebrar, trecho", [
    ("mqtt", "broker MQTT"),
    ("tarefas", "tarefas periódicas falharam"),
    ("banco", "o banco não respondeu"),
])
def test_com_problema_nao_da_o_sinal(mundo, fora, monkeypatch, quebrar, trecho, caplog):
    rodada_ok = True
    if quebrar == "mqtt":
        mundo.mqtt_conectado = False
    elif quebrar == "tarefas":
        rodada_ok = False
    else:
        class Quebrado:
            def execute(self, *a):
                raise RuntimeError("disco cheio")
        monkeypatch.setattr(mundo, "db", lambda: Quebrado())
    with caplog.at_level(logging.WARNING, "meterwatt.pulso"):
        assert pulso.enviar(mundo, rodada_ok) is False
    assert fora.recebidos == [] and trecho in caplog.text


def test_site_parado_nao_da_o_sinal(tmp_path, relogio, fora):
    cfg = config.carregar({"MW_PASTA_INSTANCIA": str(tmp_path / "i"), "MW_PULSO_URL": fora.url, "MW_HTTP_PORTA": str(porta_livre())})
    p = Plataforma(cfg, MensageiroMemoria(), relogio=relogio)          # ninguém ouvindo na porta do site
    assert pulso.enviar(p) is False and fora.recebidos == []
    p.fechar_conexao_da_thread()


def test_servico_de_fora_com_erro_nao_derruba_e_nao_vaza_o_endereco(mundo, fora, caplog):
    fora.status = 500
    with caplog.at_level(logging.DEBUG, "meterwatt.pulso"):
        assert pulso.enviar(mundo) is False
    assert "respondeu 500" in caplog.text and SEGREDO not in caplog.text
    fora.servidor.shutdown()
    fora.servidor.server_close()
    with caplog.at_level(logging.DEBUG, "meterwatt.pulso"):
        assert pulso.enviar(mundo) is False                              # serviço fora do ar: só registra
    assert SEGREDO not in caplog.text


def test_painel_de_operacao_mostra_o_pulso(mundo, fora, relogio):
    pulso.enviar(mundo)
    relogio.avancar(7 * 60)
    from meterwatt.operacao import Operacao
    monkey = Operacao(mundo)
    monkey.conferir_acesso = lambda sessao: None                         # o acesso já é testado em test_operacao.py
    s = monkey.resumo({"usuario_id": 0})["servidor"]["pulso"]
    assert s == {"site": "127.0.0.1", "ha_min": 7, "enviado": True, "motivo": None}
    assert SEGREDO not in str(s)


def test_producao_exige_https():
    base = {"MW_MODO": "producao", "MW_URL_PUBLICA": "https://painel.exemplo.com.br", "MW_CHAVE_CRIPTO": config.gerar_chave(),
            "MW_SMTP_HOST": "smtp.exemplo.com.br"}
    with pytest.raises(config.ConfiguracaoInvalida, match="MW_PULSO_URL"):
        config.carregar({**base, "MW_PULSO_URL": "http://hc.exemplo.com/abc"})
    assert config.carregar({**base, "MW_PULSO_URL": "https://hc.exemplo.com/abc"}).pulso_url == "https://hc.exemplo.com/abc"
