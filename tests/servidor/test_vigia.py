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


def test_conferencia_do_banco_saudavel(plataforma):
    achados = plataforma.vigia.conferir_banco()
    assert achados["integro"] and achados["tamanho_mb"] >= 0
    assert avisos(plataforma) == []


def test_banco_grande_e_copia_atrasada(ambiente, relogio, tmp_path):
    from meterwatt import config, copia
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    cfg = config.carregar({**ambiente, "MW_BANCO_ALERTA_MB": "1", "MW_BACKUP_AUTOMATICO": "1",
                           "MW_CHAVE_CRIPTO": config.gerar_chave()})
    p = Plataforma(cfg, MensageiroMemoria(), relogio=relogio)
    with p.db() as conn:                        # passa de 1 MB
        conn.execute("CREATE TABLE enchimento (x BLOB)")
        conn.executemany("INSERT INTO enchimento VALUES (?)", [(b"\0" * 100_000,)] * 15)
    p.vigia.conferir_banco()
    assert sorted(m["assunto"] for m in avisos(p)) == ["[MeterWatt] A cópia de segurança está atrasada",
                                                       "[MeterWatt] O banco de dados está ficando grande"]
    import os
    arquivo = copia.fazer(cfg, relogio())
    os.utime(arquivo, (relogio(), relogio()))     # o relógio dos testes não é o do arquivo
    p.mensageiro.enviados.clear()
    relogio.avancar(25 * 3600)
    p.vigia.conferir_banco()                     # cópia com 25 h: não atrasada; banco grande avisa de novo (24 h)
    assert [m["assunto"] for m in avisos(p)] == ["[MeterWatt] O banco de dados está ficando grande"]
    relogio.avancar(48 * 3600)                   # agora a cópia tem 73 h (o limite é 3 vezes MW_BACKUP_HORAS, 24 h)
    p.vigia.conferir_banco()
    assert "[MeterWatt] A cópia de segurança está atrasada" in [m["assunto"] for m in avisos(p)]
    p.fechar_conexao_da_thread()


def test_banco_com_defeito_avisa(plataforma, monkeypatch):
    class Falso:
        def __init__(self, real):
            self.real = real

        def execute(self, sql, *a):
            if "quick_check" in sql:
                return type("R", (), {"fetchone": lambda self: ("*** in database main *** Page 7: btreeInitPage() returns error code 11",)})()
            return self.real.execute(sql, *a)
    real = plataforma.db()
    monkeypatch.setattr(plataforma, "db", lambda: Falso(real))
    assert plataforma.vigia.conferir_banco()["integro"] is False
    assert [m["assunto"] for m in avisos(plataforma)] == ["[MeterWatt] O banco de dados tem um defeito"]
