"""Revisão de segurança independente de 08/12/2026: testes de prova.

Cada teste FALHA no código revisado (commit f6c1322) e passa quando a falha for corrigida.
"""
import json
import shutil
import time

import pytest

from conftest import ORIGEM, SENHA, Cliente, conta_pronta
from meterwatt import config
from meterwatt.mensageiro import MensageiroMemoria
from meterwatt.passkeys import b64u
from meterwatt.plataforma import Plataforma
from meterwatt.web import criar_app
from test_mqtt_broker import PLUGIN, Aparelho, broker, esperar, servidor  # noqa: F401 (fixtures)
from test_pagamentos import mp  # noqa: F401 (fixture)
from test_passkeys import Autenticador, criar_passkey


# ======================================================================================================
# 1. ALTA: um "medidor" com o id igual ao usuário administrador do broker troca a senha do administrador
# ======================================================================================================

TEM_MOSQUITTO = bool(shutil.which("mosquitto") and shutil.which("mosquitto_ctrl") and PLUGIN)


@pytest.mark.skipif(not TEM_MOSQUITTO, reason="Mosquitto com dynamic-security não está instalado")
def test_pareamento_com_id_do_admin_do_broker_nao_entrega_o_broker(servidor):
    """Qualquer pessoa com uma conta grátis gera um código e, com a senha de provisão (que está em todo medidor),
    pede o pareamento do "medidor" cujo id é o nome do administrador do broker. O servidor manda ao dynamic-security
    setClientPassword/setClientId para esse nome: a senha do administrador vira a do atacante."""
    p, http, porta = servidor
    codigo = http.post("/api/medidores/codigo").get_json()["codigo"]
    admin = p.cfg.mqtt_usuario                      # "meterwatt-admin" no teste; "meterwatt-servidor" no .env.exemplo
    segredo, cliente = "Z" * 32, admin + "-deadbeef"
    prov = Aparelho(porta, "provisao", "senha-de-provisao", client_id="atacante")
    prov.c.publish(f"meterwatt/{admin}/pareamento",
                   json.dumps({"codigo": codigo, "segredo": segredo, "cliente": cliente}), qos=1).wait_for_publish(3)
    time.sleep(1.5)
    prov.fechar()
    invasor = Aparelho(porta, admin, segredo, client_id=cliente, assinar=["$CONTROL/dynamic-security/v1/response"])
    conectou = invasor.conectado
    if conectou:
        invasor.c.publish("$CONTROL/dynamic-security/v1", json.dumps({"commands": [{"command": "listClients"}]}), qos=1)
        esperar(lambda: invasor.recebidas, 3)
    invasor.fechar()
    assert not conectou, f"o atacante entrou no broker como administrador: {invasor.recebidas}"


class CredenciaisFalsas:
    def __init__(self):
        self.registrados, self.removidos = [], []

    def registrar(self, mid, segredo, cliente=None):
        self.registrados.append(mid)
        return True

    def remover(self, mid):
        self.removidos.append(mid)
        return True


@pytest.mark.parametrize("reservado", ["MQTT_USUARIO", "MW_MQTT_PROVISAO_USUARIO"])
def test_pareamento_recusa_id_igual_a_usuario_do_broker(ambiente, relogio, reservado):
    """O mesmo, sem precisar do Mosquitto: o id pedido é o do servidor (vira administrador do broker) ou o da conta
    de provisão (troca a senha que todo medidor novo usa: ninguém mais pareia)."""
    env = {**ambiente, "MQTT_USUARIO": "meterwatt-servidor", "MQTT_SENHA": "senha-longa-do-admin", "MW_MQTT_DYNSEC": "1",
           "MW_MQTT_PROVISAO_USUARIO": "pareamento", "MW_MQTT_PROVISAO_SENHA": "senha-de-provisao"}
    p = Plataforma(config.carregar(env), MensageiroMemoria(), relogio=relogio)
    p.publicar = lambda *a: None
    p.credenciais = CredenciaisFalsas()
    http = Cliente(criar_app(p))
    conta_pronta(http, p)
    codigo = http.post("/api/medidores/codigo").get_json()["codigo"]
    mid = env[reservado]
    r = p.medidores.processar_mqtt(f"meterwatt/{mid}/pareamento", json.dumps({"codigo": codigo, "segredo": "Z" * 32}).encode())
    p.fechar_conexao_da_thread()
    assert mid not in p.credenciais.registrados, "o servidor mandou trocar a senha de um usuário do próprio broker"
    assert r != "pareado"


# ======================================================================================================
# 2. MÉDIA: "esqueci a senha" e "reenviar confirmação" revelam pelo tempo se o e-mail tem conta
# ======================================================================================================

class MensageiroLento(MensageiroMemoria):
    """Um SMTP de verdade leva centenas de milissegundos (conexão, STARTTLS, login)."""

    imediato = False       # como o SMTP: vai pela fila

    def enviar(self, para, assunto, texto):
        time.sleep(0.3)
        super().enviar(para, assunto, texto)


def test_esqueci_a_senha_gasta_o_mesmo_tempo_com_ou_sem_conta(ambiente, relogio):
    p = Plataforma(config.carregar(ambiente), MensageiroMemoria(), relogio=relogio)
    p.publicar = lambda *a: None
    app = criar_app(p)
    conta_pronta(Cliente(app), p)
    p.mensageiro = MensageiroLento()                 # a partir daqui, como em produção (SMTP síncrono)
    c = Cliente(app)

    def tempo(email):
        inicio = time.perf_counter()
        assert c.post("/api/conta/esqueci", {"email": email}).status_code == 202
        return time.perf_counter() - inicio

    com_conta, sem_conta = tempo("ana@exemplo.com.br"), tempo("ninguem@exemplo.com.br")
    p.esperar_emails()
    assert p.mensageiro.ultimo_para("ana@exemplo.com.br")["assunto"].startswith("Redefinir")     # o e-mail sai, só não segura o pedido
    p.fechar_conexao_da_thread()
    assert abs(com_conta - sem_conta) < 0.15, f"com conta {com_conta:.3f}s, sem conta {sem_conta:.3f}s"


# ======================================================================================================
# 3. BAIXA: o limite de 10 convites por dia não segura quem reenvia o convite (e-mail em massa para terceiros)
# ======================================================================================================

def test_limite_diario_de_convites_vale_para_reenvios(cliente, plataforma):
    conta_pronta(cliente, plataforma)
    vitima = "vitima@exemplo.org"
    status = [cliente.post("/api/casa/convites", {"email": vitima, "senha": SENHA}).status_code for _ in range(15)]
    enviados = sum(1 for m in plataforma.mensageiro.enviados if m["para"] == vitima)
    assert enviados <= 10, f"{enviados} e-mails de convite para o mesmo endereço no mesmo dia (status {status})"


# ======================================================================================================
# 4. BAIXA: o limite de 30 pedidos de entrada por chave de acesso, por rede, zera a cada entrada que dá certo
# ======================================================================================================

def test_limite_de_entrada_por_passkey_nao_zera_com_a_propria_chave(cliente, novo_cliente, plataforma):
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    c = novo_cliente()
    for _ in range(29):
        assert c.post("/api/conta/passkey/opcoes").status_code == 200
    opcoes = c.post("/api/conta/passkey/opcoes").get_json()                    # o 30º
    assert c.post("/api/conta/passkey/entrar", {"credencial": celular.assinar(opcoes)}).status_code == 200
    # docs/seguranca.md: "Pedidos de entrada: 30 a cada 15 minutos por rede". Este é o 31º.
    assert c.post("/api/conta/passkey/opcoes").status_code == 429


# ======================================================================================================
# 5. BAIXA: erros 500 provocáveis (a varredura não alcança estes formatos)
# ======================================================================================================

def test_passkey_origem_que_nao_e_texto_nao_vira_500(novo_cliente):
    """Sem conta nenhuma: "origin" como lista quebra o `in` com um set (TypeError)."""
    c = novo_cliente()
    opcoes = c.post("/api/conta/passkey/opcoes").get_json()
    cliente_json = json.dumps({"type": "webauthn.get", "challenge": opcoes["challenge"], "origin": ["x"]}).encode()
    credencial = {"type": "public-key", "id": "AAAA",
                  "response": {"clientDataJSON": b64u(cliente_json), "authenticatorData": "AAAA", "signature": "AAAA"}}
    assert c.post("/api/conta/passkey/entrar", {"credencial": credencial}).status_code < 500


def test_passkey_user_handle_fora_do_ascii_nao_vira_500(cliente, novo_cliente, plataforma):
    """secrets.compare_digest recusa texto fora do ASCII com TypeError."""
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    c = novo_cliente()
    assinado = celular.assinar(c.post("/api/conta/passkey/opcoes").get_json())
    assinado["response"]["userHandle"] = "é"
    assert c.post("/api/conta/passkey/entrar", {"credencial": assinado}).status_code < 500


def test_cbor_com_texto_utf8_quebrado_nao_vira_500(cliente, plataforma):
    """cbor() decodifica texto sem tratar UnicodeDecodeError."""
    conta_pronta(cliente, plataforma)
    opcoes = cliente.post("/api/conta/passkeys/opcoes", {"senha": SENHA}).get_json()
    credencial = Autenticador().criar(opcoes)
    credencial["response"]["attestationObject"] = b64u(b"\xa1\x61\xff\x00")     # {texto "\xff": 0}
    assert cliente.post("/api/conta/passkeys", {"credencial": credencial}).status_code < 500


def test_token_csrf_fora_do_ascii_nao_vira_500(cliente, plataforma):
    """hmac.compare_digest com texto fora do ASCII (cabeçalho em latin-1) dá TypeError, em toda rota que altera dados."""
    conta_pronta(cliente, plataforma)
    cab = {"Origin": ORIGEM, "Sec-Fetch-Site": "same-origin", "X-CSRF-Token": "\xe9"}
    assert cliente.http.post("/api/medidores/codigo", json={}, headers=cab).status_code == 403
    assert cliente.http.post("/api/conta/sair", json={}, headers=cab).status_code == 403


@pytest.mark.parametrize("dado", ["abc", [1]])
def test_webhook_com_data_que_nao_e_objeto_nao_vira_500(mp, dado):  # noqa: F811
    """Sem assinatura nenhuma: `(corpo.get("data") or {}).get("id")` com texto ou lista dá AttributeError."""
    _p, _cliente, _falso, app = mp
    r = app.test_client().post("/api/pagamentos/webhook/mercadopago", json={"type": "x", "data": dado})
    assert r.status_code == 401
