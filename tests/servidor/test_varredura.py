"""Varredura: toda rota da API, com valores estranhos no caminho, na busca, no corpo e nos cabeçalhos.

Nada pode virar erro 500 (um 500 é um defeito: às vezes só um susto, às vezes a porta de entrada de um ataque).
A conta está completa (medidor pareado, leituras), para os pedidos chegarem fundo no código.
"""
import json
import random
import re

import pytest

from conftest import conta_pronta, leitura_pzem, parear

ESTRANHOS_TEXTO = ["", " ", "²", "١٢", "0", "-1", "99999999999999999999", "1e309", "NaN", "null", "true", "../../etc/passwd",
                   "%00", "\x00", "a" * 5000, "<script>alert(1)</script>", "' OR 1=1 --", "😀", "‮", "2026-13-45", "9999-99"]
ESTRANHOS_JSON = [None, True, -1, 0, 2 ** 70, 1e308, float("-0"), "", "²", "a" * 3000, [], [1, 2], {}, {"$ne": 1}, [[[[[]]]]],
                  {"a": {"b": {"c": {"d": {}}}}}, "<img src=x onerror=1>", "\x00", "../../x"]
CAMPOS = ["email", "senha", "nome", "token", "codigo", "aceite", "aceites", "convite", "origem", "atual", "nova", "tarifa_kwh",
          "meta_mensal_reais", "ligacao", "endpoint", "keys", "aceito", "papel", "circuito_de", "referencia", "aprovado", "credencial",
          "valor_reais", "kwh", "mes", "inicio", "fim", "precos", "chave", "acao", "potencia_w", "horas", "uso", "nome_aparelho",
          "dias", "frase", "periodo", "tipo", "notificacao", "email_aviso", "limite", "ativo", "id"]
PULAR = {"/api/conta/sair", "/api/privacidade/excluir-conta", "/api/conta/redefinir", "/api/conta/sessoes/encerrar-outras",
         "/api/privacidade/apagar-consumo"}


def _caminhos(regra, sorteio):
    if not regra.arguments:
        yield regra.rule
        return
    for _ in range(4):
        url = regra.rule
        for nome, conv in regra._converters.items():
            if type(conv).__name__ == "IntegerConverter":
                valor = str(sorteio.choice([0, 1, 2, 999999, 2 ** 62]))
            else:
                valor = sorteio.choice(["²", "mw-a1b2c3", "a" * 300, "x.y", "2026-02", "9999-99", "consumo", "%2e%2e", "-", "historico_longo"])
            url = re.sub(r"<(?:\w+:)?" + nome + ">", valor, url)
        yield url


def _corpos(sorteio):
    yield {}
    for _ in range(10):
        yield {c: sorteio.choice(ESTRANHOS_JSON) for c in sorteio.sample(CAMPOS, sorteio.randint(1, 8))}


@pytest.fixture
def conta_completa(cliente, plataforma, relogio):
    conta_pronta(cliente, plataforma)
    mid = parear(cliente, plataforma)
    for i in range(5):
        plataforma.medidores.processar_mqtt(f"meterwatt/{mid}/telemetria", leitura_pzem(500 + i, 1000 + i))
        relogio.avancar(2)
    return cliente


def test_nenhuma_rota_da_erro_500(app, conta_completa, novo_cliente):
    sorteio = random.Random(2026)
    anonimo = novo_cliente()
    falhas = []
    regras = [r for r in app.url_map.iter_rules() if r.rule.startswith("/api/") and r.rule not in PULAR]
    assert len(regras) > 80
    for regra in regras:
        metodos = sorted(m for m in regra.methods if m not in ("HEAD", "OPTIONS"))
        for url in _caminhos(regra, sorteio):
            for metodo in metodos:
                for quem in (conta_completa, anonimo):
                    pedidos = [None] if metodo == "GET" else list(_corpos(sorteio))
                    for corpo in pedidos:
                        if metodo == "GET":
                            busca = {k: sorteio.choice(ESTRANHOS_TEXTO) for k in ("dias", "periodo", "mes")}
                            extra = {"X-MW-Casa": sorteio.choice(["²", "1", "abc", "99999999999999999999"])} if sorteio.random() < .3 else None
                            r = quem.get(url, query_string=busca, headers=extra)
                        else:
                            r = quem.enviar(metodo, url, corpo)
                        if r.status_code >= 500:
                            falhas.append(f"{metodo} {url} {json.dumps(corpo, default=str)[:120]} -> {r.status_code}")
    assert not falhas, "\n".join(falhas[:20])


def test_corpo_que_nao_e_objeto(app, conta_completa):
    http = conta_completa.http
    cab = {"Origin": "http://localhost:8000", "Sec-Fetch-Site": "same-origin", "X-CSRF-Token": conta_completa.csrf}
    for regra in app.url_map.iter_rules():
        if not regra.rule.startswith("/api/") or regra.arguments or regra.rule in PULAR:
            continue
        for metodo in sorted(regra.methods & {"POST", "PUT", "PATCH", "DELETE"}):
            for bruto in (b"[]", b'"x"', b"1", b"null", b"{", b'{"a":' * 200, "\ud800".encode("utf-8", "surrogatepass")):
                r = http.open(regra.rule, method=metodo, data=bruto, content_type="application/json", headers=cab)
                assert r.status_code < 500, (metodo, regra.rule, bruto[:20], r.status_code)


@pytest.mark.parametrize("codigo", ["²²²²²²", "١٢٣٤٥٦", "12345６", "\x00" * 6])
def test_codigo_de_duas_etapas_com_digitos_de_outras_escritas(cliente, plataforma, relogio, codigo):
    from conftest import ativar_2fa, entrar, SENHA
    conta_pronta(cliente, plataforma)
    ativar_2fa(cliente, relogio)
    cliente.post("/api/conta/sair")
    entrar(cliente)
    r = cliente.post("/api/conta/2fa", {"codigo": codigo})
    assert r.status_code == 400
    assert cliente.post("/api/integracao", {"nome": "HA", "senha": SENHA, "codigo": codigo}).status_code in (401, 403)
