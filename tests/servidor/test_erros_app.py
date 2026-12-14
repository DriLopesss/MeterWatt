"""Erros do app no navegador (POST /api/erros-app): sem cookie, sem dado pessoal, agrupados e no painel de operação."""
import pytest

from meterwatt.erros_app import limpar_mensagem, resumir_navegador

IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
          "Version/17.2 Mobile/15E148 Safari/604.1")
ANDROID = "Mozilla/5.0 (Linux; Android 13; SM-A135M) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.6099.43 Mobile Safari/537.36"


def erro(app, ip="10.1.2.3", agente=IPHONE, **campos):
    dados = {"mensagem": "TypeError: undefined is not an object (evaluating 'r.dias.length')", "arquivo": "/estatico/app.js",
             "linha": 1234, "coluna": 17, "rota": "relatorio", "versao": "0.2.0", **campos}
    return app.test_client().post("/api/erros-app", json=dados, headers={"User-Agent": agente},
                                  environ_base={"REMOTE_ADDR": ip})


def linhas(plataforma):
    return [dict(r) for r in plataforma.db().execute("SELECT * FROM erros_app ORDER BY vezes DESC")]


def test_guarda_agrupa_e_resume_o_navegador(app, plataforma):
    assert erro(app).status_code == 204
    assert erro(app, agente=ANDROID).status_code == 204
    [r] = linhas(plataforma)
    assert r["vezes"] == 2 and r["arquivo"] == "/estatico/app.js" and r["linha"] == 1234 and r["rota"] == "relatorio"
    assert r["navegador"] == "Chrome 120 / Android"                 # o último; o User-Agent inteiro não fica
    assert resumir_navegador(IPHONE) == "Safari 17 / iOS"
    assert resumir_navegador("curl/8.0") == "outro navegador / outro sistema"


def test_sem_cookie_e_sem_conta(cliente, plataforma, app):
    from conftest import conta_pronta
    conta_pronta(cliente, plataforma)
    r = cliente.post("/api/erros-app", {"mensagem": "x", "arquivo": "/estatico/app.js", "linha": 1})
    assert r.status_code == 204
    colunas = [c[1] for c in plataforma.db().execute("PRAGMA table_info(erros_app)")]
    assert not any(c in colunas for c in ("usuario_id", "ip", "email", "agente"))


def test_tira_dado_pessoal_da_mensagem():
    m = limpar_mensagem("Falhou para ana.souza@exemplo.com.br com token eyJhbGciOiJIUzI1NiJ9abcdefghij e CPF 12345678901")
    assert "ana.souza" not in m and "eyJhbG" not in m and "12345678901" not in m
    assert "<e-mail>" in m and "<código>" in m and "<número>" in m
    assert len(limpar_mensagem("a" * 5000)) <= 300


@pytest.mark.parametrize("campos", [
    {"arquivo": "chrome-extension://abc/content.js"},          # extensão do navegador
    {"arquivo": "https://outro.site/x.js"},
    {"arquivo": "/estatico/../web.py"},
    {"mensagem": ""},
    {"mensagem": ["lista"]},
])
def test_recusa_o_que_nao_e_do_app(app, plataforma, campos):
    assert erro(app, **campos).status_code == 204                   # sempre 204: não ensina nada a quem testa
    assert linhas(plataforma) == []


def test_rota_e_versao_fora_do_formato_viram_vazio(app, plataforma):
    erro(app, rota="redefinir/abc123TOKEN", versao="<script>", linha=-5, coluna="x")
    [r] = linhas(plataforma)
    assert r["rota"] == "" and r["versao"] == "" and r["linha"] == 0 and r["coluna"] == 0


def test_limites_por_rede_e_geral(app, plataforma):
    for i in range(25):
        erro(app, mensagem=f"erro {i}")
    assert len(linhas(plataforma)) == 20                             # 20 por hora por rede
    for i in range(400):
        erro(app, ip=f"10.9.{i // 200}.{i % 200}", mensagem=f"outro {i}")
    assert len(linhas(plataforma)) == 300                            # 300 por hora no total


def test_corpo_grande_ignorado(app, plataforma):
    assert erro(app, mensagem="x" * 5000).status_code == 204
    assert linhas(plataforma) == []


def test_retencao_e_painel(app, plataforma, relogio):
    erro(app)
    lista = plataforma.erros_app.lista()
    assert lista["total"] == 1 and lista["erros"][0]["onde"] == "/estatico/app.js:1234:17"
    assert lista["erros"][0]["navegador"] == "Safari 17 / iOS"
    relogio.avancar(8 * 86400)
    assert plataforma.erros_app.lista()["erros"] == []               # o painel mostra 7 dias
    plataforma.privacidade.reter()
    assert len(linhas(plataforma)) == 1                              # guarda 30
    relogio.avancar(23 * 86400)
    plataforma.privacidade.reter()
    assert linhas(plataforma) == []


def test_vigia_avisa_num_pico(app, plataforma):
    for i in range(30):
        erro(app, ip=f"10.5.0.{i}", mensagem=f"quebrou {i}")
    tipos = [r["tipo"] for r in plataforma.db().execute("SELECT tipo FROM avisos_operacao")]
    assert tipos == ["erros_app"]                                   # vai para o painel (e por e-mail, com MW_EMAIL_SEGURANCA)
