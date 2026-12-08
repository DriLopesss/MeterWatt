"""Vigia: avisos para quem opera o servidor, somando todas as contas."""
import pytest

from conftest import conta_pronta, entrar

SEGURANCA = "seguranca@meterwatt.example"


@pytest.fixture
def ambiente(tmp_path):
    return {"MW_PASTA_INSTANCIA": str(tmp_path / "instancia"), "MW_TARIFA_PADRAO": "1.00", "MW_EMAIL_SEGURANCA": SEGURANCA}


def avisos(plataforma):
    plataforma.vigia.esperar_envios()
    return [m for m in plataforma.mensageiro.enviados if m["para"] == SEGURANCA]


def test_robo_testando_senhas_em_muitas_contas(app, plataforma, cliente):
    http = app.test_client()
    cab = {"Origin": "http://localhost:8000", "Sec-Fetch-Site": "same-origin"}
    # Cada conta erra pouco (nenhuma chega ao limite dela), mas a soma passa de 100 em 15 minutos.
    for i in range(100):
        r = http.post("/api/conta/entrar", json={"email": f"pessoa{i}@exemplo.com.br", "senha": "senha-vazada-123"},
                      headers=cab, environ_base={"REMOTE_ADDR": f"10.0.{i // 20}.{i % 250}"})
        assert r.status_code == 401
    lista = avisos(plataforma)
    assert len(lista) == 1 and lista[0]["assunto"] == "[MeterWatt] Muitas senhas erradas em pouco tempo"
    assert "pessoa" not in lista[0]["texto"] and "10.0." not in lista[0]["texto"]        # nada de quem nem de onde


def test_um_aviso_a_cada_6_horas_por_tipo(plataforma, relogio):
    for _ in range(3):
        plataforma.vigia.notar("login_2fa_bloqueado")
    for _ in range(5):
        plataforma.vigia.notar("login_2fa_bloqueado")
    assert len(avisos(plataforma)) == 1
    relogio.avancar(6 * 3600 + 1)
    for _ in range(3):
        plataforma.vigia.notar("login_2fa_bloqueado")
    assert len(avisos(plataforma)) == 2


def test_abaixo_do_normal_nao_avisa(plataforma):
    for _ in range(99):
        plataforma.vigia.notar("login_falhou")
    for _ in range(2):
        plataforma.vigia.notar("login_2fa_bloqueado")
    plataforma.vigia.notar("tipo_que_nao_existe")
    assert avisos(plataforma) == []


def test_chave_copiada_avisa_na_hora(cliente, novo_cliente, plataforma):
    from test_passkeys import criar_passkey, entrar_com
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    assert entrar_com(novo_cliente, celular)[1].status_code == 200
    celular.contador -= 1
    assert entrar_com(novo_cliente, celular)[1].status_code == 401
    assert [m["assunto"] for m in avisos(plataforma)] == ["[MeterWatt] Chave de acesso possivelmente copiada"]


def test_host_desconhecido_e_csp_contam(app, plataforma):
    http = app.test_client()
    for _ in range(200):
        assert http.get("/", headers={"Host": "evil.example"}).status_code == 421
    assert [m["assunto"] for m in avisos(plataforma)] == ["[MeterWatt] Muitos pedidos com endereço desconhecido"]


def test_sem_contato_de_seguranca_so_registra(tmp_path, relogio, caplog):
    import logging
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    p = Plataforma(config.carregar({"MW_PASTA_INSTANCIA": str(tmp_path / "i")}), MensageiroMemoria(), relogio=relogio)
    with caplog.at_level(logging.WARNING, logger="meterwatt.vigia"):
        for _ in range(3):
            p.vigia.notar("login_2fa_bloqueado")
    p.vigia.esperar_envios()
    assert p.mensageiro.enviados == [] and "Vigia: Contas com a verificação" in caplog.text
    p.fechar_conexao_da_thread()


def test_entrada_normal_nao_conta(cliente, plataforma):
    conta_pronta(cliente, plataforma)
    for _ in range(3):
        assert entrar(cliente).status_code == 200
    assert avisos(plataforma) == []
