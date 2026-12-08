"""Endurecimento de 08/12/2026: cabeçalhos, relatórios da CSP, senha de novo para acessos que duram e limite nos links."""
import json
import logging

from conftest import SENHA, ativar_2fa, conta_pronta
from meterwatt.seguranca import codigo_totp


def test_cabecalhos_novos(cliente):
    h = cliente.get("/").headers
    csp = h["Content-Security-Policy"]
    assert "require-trusted-types-for 'script'" in csp and "trusted-types meterwatt" in csp
    assert "report-uri /api/csp" in csp and "upgrade-insecure-requests" not in csp    # sem HTTPS na bancada
    assert h["Cross-Origin-Embedder-Policy"] == "require-corp"
    assert h["Origin-Agent-Cluster"] == "?1"
    assert h["X-Permitted-Cross-Domain-Policies"] == "none"
    assert h["Reporting-Endpoints"] == 'csp="/api/csp"'
    for caminho in ("/estatico/app.js", "/api/publico/info", "/sw.js", "/politica-de-privacidade"):
        assert "trusted-types" in cliente.get(caminho).headers["Content-Security-Policy"], caminho


def test_https_sobe_pedidos_inseguros(ambiente, relogio):
    from conftest import Cliente
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    from meterwatt.web import criar_app
    p = Plataforma(config.carregar({**ambiente, "MW_COOKIE_SEGURO": "1"}), MensageiroMemoria(), relogio=relogio)
    h = Cliente(criar_app(p)).get("/").headers
    assert h["Content-Security-Policy"].endswith("upgrade-insecure-requests") and "Strict-Transport-Security" in h
    p.fechar_conexao_da_thread()


def test_relatorio_da_csp_vai_para_o_registro(app, caplog):
    http = app.test_client()
    antigo = {"csp-report": {"violated-directive": "require-trusted-types-for", "blocked-uri": "trusted-types-sink",
                             "document-uri": "http://localhost:8000/?token=segredo#painel"}}
    novo = [{"type": "csp-violation", "body": {"effectiveDirective": "script-src-elem",
                                               "blockedURL": "https://mal.example/x.js?c=1", "documentURL": "http://localhost:8000/"}}]
    with caplog.at_level(logging.WARNING, logger="meterwatt.web"):
        r1 = http.post("/api/csp", data=json.dumps(antigo), content_type="application/csp-report")
        r2 = http.post("/api/csp", data=json.dumps(novo), content_type="application/reports+json")
    assert r1.status_code == r2.status_code == 204
    texto = caplog.text
    assert "require-trusted-types-for" in texto and "https://mal.example/x.js" in texto
    assert "segredo" not in texto and "c=1" not in texto          # o que vem depois do "?" não é registrado


def test_relatorio_da_csp_aguenta_lixo_e_enxurrada(app, caplog):
    http = app.test_client()
    for corpo in (b"", b"{", b"[1,2]", b'{"csp-report": 3}', b"\xff\xfe", json.dumps([{"body": "x"}]).encode()):
        assert http.post("/api/csp", data=corpo, content_type="application/csp-report").status_code == 204
    um = json.dumps({"csp-report": {"violated-directive": "script-src", "blocked-uri": "inline"}})
    with caplog.at_level(logging.WARNING, logger="meterwatt.web"):
        for _ in range(100):
            assert http.post("/api/csp", data=um, content_type="application/csp-report").status_code == 204
    assert 0 < caplog.text.count("CSP bloqueou") <= 20          # o resto é descartado sem registrar


def test_sair_e_excluir_limpam_o_navegador(cliente, plataforma):
    conta_pronta(cliente, plataforma)
    assert cliente.post("/api/conta/sair").headers["Clear-Site-Data"] == '"cache"'
    from conftest import entrar
    entrar(cliente)
    r = cliente.post("/api/privacidade/excluir-conta", {"senha": SENHA})
    assert r.status_code == 200 and r.headers["Clear-Site-Data"] == '"cache", "storage"'


def test_chave_de_integracao_pede_a_senha_e_avisa(cliente, plataforma, relogio):
    conta_pronta(cliente, plataforma)
    r = cliente.post("/api/integracao", {"nome": "HA"})
    assert r.status_code == 403 and r.get_json()["codigo"] == "senha_incorreta"
    assert cliente.get("/api/integracao").get_json()["chaves"] == []
    assert cliente.post("/api/integracao", {"nome": "HA", "senha": SENHA}).status_code == 201
    assert plataforma.mensageiro.ultimo_para("ana@exemplo.com.br")["assunto"] == "Chave de integração criada na sua conta"
    segredo, _ = ativar_2fa(cliente, relogio)
    assert cliente.post("/api/integracao", {"nome": "HA 2", "senha": SENHA}).status_code == 403     # falta o código
    relogio.avancar(31)
    assert cliente.post("/api/integracao", {"nome": "HA 2", "senha": SENHA, "codigo": codigo_totp(segredo, relogio())}).status_code == 201


def test_convite_da_casa_pede_a_senha_e_a_dona_sabe_quem_aceitou(cliente, novo_cliente, plataforma):
    from conftest import link_do_email
    conta_pronta(cliente, plataforma)
    r = cliente.post("/api/casa/convites", {"email": "bia@exemplo.com.br"})
    assert r.status_code == 403
    assert cliente.post("/api/casa/convites", {"email": "bia@exemplo.com.br", "senha": SENHA}).status_code == 201
    token = link_do_email(plataforma, "bia@exemplo.com.br", "compartilhar")
    bia = conta_pronta(novo_cliente(), plataforma, email="bia@exemplo.com.br")
    assert bia.post("/api/casa/aceitar", {"token": token}).status_code == 200
    aviso = plataforma.mensageiro.ultimo_para("ana@exemplo.com.br")
    assert aviso["assunto"] == "Alguém aceitou o convite para ver a sua casa" and "bia@exemplo.com.br" in aviso["texto"]


def test_limite_nos_links_com_token(novo_cliente):
    c = novo_cliente()
    for _ in range(30):
        assert c.post("/api/conta/confirmar", {"token": "x" * 43}).status_code == 400
    r = c.post("/api/conta/redefinir/conferir", {"token": "x" * 43})
    assert r.status_code == 429 and r.get_json()["codigo"] == "muitas_tentativas"
    assert c.post("/api/espera/sair", {"token": "x" * 43}).status_code == 429


def test_dns_rebinding_recusado(app, ambiente, relogio):
    http = app.test_client()
    for host in ("evil.example", "localhost.evil.example", "meterwatt.example.evil", "evil.example:8000", "", "[::1"):
        r = http.get("/api/publico/saude", headers={"Host": host})
        assert r.status_code in (400, 421), (host, r.status_code)
    for host in ("localhost", "localhost:8000", "LOCALHOST:8000", "127.0.0.1:8000", "192.168.0.10:8000", "[::1]:8000",
                 "localhost.", "app.localhost:8000"):
        assert http.get("/api/publico/saude", headers={"Host": host}).status_code == 200, host


def test_nome_do_site_e_extras(ambiente, relogio):
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    from meterwatt.web import criar_app
    p = Plataforma(config.carregar({**ambiente, "MW_URL_PUBLICA": "http://painel.exemplo.com.br",
                                    "MW_HOSTS_PERMITIDOS": "meupc.local, Outro.Exemplo"}), MensageiroMemoria(), relogio=relogio)
    http = criar_app(p).test_client()
    for host, status in (("painel.exemplo.com.br", 200), ("meupc.local:8000", 200), ("outro.exemplo", 200), ("exemplo.com.br", 421)):
        assert http.get("/api/publico/saude", headers={"Host": host}).status_code == status, host
    p.fechar_conexao_da_thread()


def test_ipv6_conta_por_rede_64(app):
    """Trocar de endereço dentro do mesmo /64 (o que cada casa recebe) não escapa do limite de entrada."""
    http = app.test_client()
    cab = {"Origin": "http://localhost:8000", "Sec-Fetch-Site": "same-origin"}
    status = [http.post("/api/conta/entrar", json={"email": f"p{i}@exemplo.com.br", "senha": "x" * 12}, headers=cab,
                        environ_base={"REMOTE_ADDR": f"2001:db8:1:2::{i + 1:x}"}).status_code for i in range(31)]
    assert status[:30] == [401] * 30 and status[30] == 429
    outra_rede = http.post("/api/conta/entrar", json={"email": "q@exemplo.com.br", "senha": "x" * 12}, headers=cab,
                           environ_base={"REMOTE_ADDR": "2001:db8:1:3::1"})
    assert outra_rede.status_code == 401


def test_nome_da_chave_de_acesso_sem_caracteres_de_controle(cliente, plataforma):
    from test_passkeys import Autenticador
    conta_pronta(cliente, plataforma)
    opcoes = cliente.post("/api/conta/passkeys/opcoes", {"senha": SENHA}).get_json()
    r = cliente.post("/api/conta/passkeys", {"credencial": Autenticador().criar(opcoes), "nome": "Cel‮ular\x00\x1b[31m"})
    nome = r.get_json()["passkeys"][0]["nome"]
    assert nome == "Celular[31m" and "‮" not in plataforma.mensageiro.ultimo_para("ana@exemplo.com.br")["texto"]


def test_redefinir_a_senha_lembra_o_que_continua_valendo(cliente, plataforma):
    from conftest import link_do_email
    from test_passkeys import criar_passkey
    conta_pronta(cliente, plataforma)
    criar_passkey(cliente)
    assert cliente.post("/api/integracao", {"nome": "HA", "senha": SENHA}).status_code == 201
    cliente.post("/api/conta/esqueci", {"email": "ana@exemplo.com.br"})
    token = link_do_email(plataforma, "ana@exemplo.com.br", "redefinir")
    assert cliente.post("/api/conta/redefinir", {"token": token, "senha": "Tomada-verde-2027"}).status_code == 200
    texto = plataforma.mensageiro.ultimo_para("ana@exemplo.com.br")["texto"]
    assert "1 chave(s) de acesso" in texto and "1 chave(s) do Home Assistant" in texto and "pessoa(s)" not in texto


def test_mesmo_codigo_de_duas_etapas_nao_vale_duas_vezes_em_paralelo(cliente, novo_cliente, plataforma, relogio):
    """Duas entradas com o mesmo código: a segunda só passa se o passo ainda não foi gasto (UPDATE condicional)."""
    from conftest import ativar_2fa, entrar
    conta_pronta(cliente, plataforma)
    segredo, _ = ativar_2fa(cliente, relogio)
    relogio.avancar(60)
    a, b = novo_cliente(), novo_cliente()
    entrar(a), entrar(b)
    codigo = codigo_totp(segredo, relogio())
    assert a.post("/api/conta/2fa", {"codigo": codigo}).status_code == 200
    assert b.post("/api/conta/2fa", {"codigo": codigo}).status_code == 400
