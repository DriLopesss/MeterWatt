"""Painel de operação: só administrador, só entrando com chave de acesso, sem dado pessoal de ninguém."""
import pytest

from conftest import conta_pronta, entrar, leitura_pzem, parear
from meterwatt.__main__ import main
from test_passkeys import criar_passkey, entrar_com


@pytest.fixture
def admin(cliente, novo_cliente, plataforma):
    """A Ana é administradora e entrou com a chave de acesso. Devolve o cliente dessa sessão."""
    conta_pronta(cliente, plataforma)
    celular = criar_passkey(cliente)
    plataforma.operacao.marcar_admin("ana@exemplo.com.br")
    c, r = entrar_com(novo_cliente, celular)
    assert r.status_code == 200, r.get_json()
    c.celular = celular
    return c


def test_quem_nao_e_admin_ve_rota_inexistente(cliente, plataforma):
    conta_pronta(cliente, plataforma)
    r = cliente.get("/api/operacao")
    inexistente = cliente.get("/api/nao-existe")
    assert r.status_code == inexistente.status_code == 404
    assert r.get_json() == inexistente.get_json()
    assert cliente.get("/api/conta/eu").get_json()["admin"] is False


def test_sem_sessao_401(novo_cliente):
    assert novo_cliente().get("/api/operacao").status_code == 401


def test_admin_com_senha_nao_abre(cliente, novo_cliente, plataforma, admin):
    c = novo_cliente()
    entrar(c)                                   # a mesma conta, mas com senha
    r = c.get("/api/operacao")
    assert r.status_code == 403 and r.get_json()["codigo"] == "precisa_passkey"
    assert c.get("/api/conta/eu").get_json()["admin"] is True     # o app mostra o caminho e explica


def test_sessao_de_passkey_velha_nao_abre(admin, relogio):
    assert admin.get("/api/operacao").status_code == 200
    relogio.avancar(11 * 3600)
    assert admin.get("/api/operacao").status_code == 200
    relogio.avancar(2 * 3600)
    r = admin.get("/api/operacao")
    assert r.status_code == 403 and r.get_json()["codigo"] == "precisa_passkey"


def test_casa_compartilhada_nao_abre(admin):
    assert admin.get("/api/operacao", headers={"X-MW-Casa": "1"}).status_code == 403


def test_tirar_admin(admin, plataforma):
    plataforma.operacao.marcar_admin("ana@exemplo.com.br", ligar=False)
    assert admin.get("/api/operacao").status_code == 404


def test_resumo(admin, novo_cliente, plataforma, relogio):
    parear(admin, plataforma, "mw-aaa111")
    bia = novo_cliente()
    conta_pronta(bia, plataforma, email="bia@exemplo.com.br")
    parear(bia, plataforma, "mw-bbb222")
    plataforma.medidores.processar_mqtt("meterwatt/mw-aaa111/telemetria", leitura_pzem(300, 1000, fw="3.8.0"))
    plataforma.medidores.processar_mqtt("meterwatt/mw-bbb222/telemetria", leitura_pzem(100, 500, fw="3.7.0"))
    relogio.avancar(5)
    plataforma.medidores.processar_mqtt("meterwatt/mw-aaa111/telemetria", leitura_pzem(300, 1001, fw="3.8.0"))
    relogio.avancar(30)                          # o bbb222 parou de mandar
    plataforma.medidores.processar_mqtt("meterwatt/mw-aaa111/telemetria", leitura_pzem(300, 1002, fw="3.8.0"))
    plataforma.vigia.notar("passkey_suspeita")
    plataforma.vigia.conferir_banco()

    r = admin.get("/api/operacao")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    d = r.get_json()
    m = d["medidores"]
    assert (m["total"], m["online"], m["offline"]) == (2, 1, 1)
    assert m["offline_lista"] == [{"id": "mw-bbb222", "fw": "3.7.0", "sem_contato_s": 35}]
    assert d["firmware"]["versoes"] == [{"versao": "3.7.0", "medidores": 1}, {"versao": "3.8.0", "medidores": 1}]
    assert d["firmware"]["mais_nova"] is None and d["firmware"]["publicadas"] == []
    assert [a["tipo"] for a in d["avisos"]] == ["passkey_suspeita"]
    assert d["avisos"][0]["assunto"] == "Chave de acesso possivelmente copiada"
    assert d["banco"]["conferencia"]["integro"] is True and d["banco"]["conferido_ha_h"] == 0
    assert d["contas"] == {"total": 2, "com_medidor": 2}
    assert d["servidor"]["mqtt"] == "desligado" and d["servidor"]["ligado_ha_s"] >= 35
    assert d["copias"]["automaticas"] is False and d["copias"]["externa"] is None
    texto = r.get_data(as_text=True)
    assert "ana@" not in texto and "bia@" not in texto and "Ana" not in texto     # nada pessoal


def test_firmware_atualizados(admin, plataforma, monkeypatch):
    parear(admin, plataforma, "mw-aaa111")
    plataforma.medidores.processar_mqtt("meterwatt/mw-aaa111/telemetria", leitura_pzem(300, 1000, fw="3.9.0"))
    monkeypatch.setattr(plataforma.firmware, "listar", lambda: [
        {"versao": "3.9.0", "tamanho": 1, "percentual": 50, "publicado_em": "x", "retirado": False, "medidores_com_ela": 1},
        {"versao": "4.0.0", "tamanho": 1, "percentual": 0, "publicado_em": "x", "retirado": True, "medidores_com_ela": 0}])
    f = admin.get("/api/operacao").get_json()["firmware"]
    assert f["mais_nova"] == "3.9.0" and f["atualizados"] == 1          # a retirada não conta


def test_avisos_antigos_saem(admin, plataforma, relogio):
    plataforma.vigia.notar("passkey_suspeita")
    relogio.avancar(31 * 86400)
    plataforma.privacidade.reter()
    assert plataforma.db().execute("SELECT COUNT(*) FROM avisos_operacao").fetchone()[0] == 1   # guarda 90 dias
    relogio.avancar(60 * 86400)
    plataforma.privacidade.reter()
    assert plataforma.db().execute("SELECT COUNT(*) FROM avisos_operacao").fetchone()[0] == 0


def test_mudar_admin_fica_na_auditoria(cliente, plataforma):
    conta_pronta(cliente, plataforma)
    plataforma.operacao.marcar_admin("ANA@exemplo.com.br ")
    eventos = [r["evento"] for r in plataforma.db().execute("SELECT evento FROM auditoria")]
    assert "admin_ligado" in eventos
    with pytest.raises(ValueError):
        plataforma.operacao.marcar_admin("ninguem@exemplo.com.br")


def test_linha_de_comando(ambiente, capsys, monkeypatch):
    for chave, valor in ambiente.items():
        monkeypatch.setenv(chave, valor)
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    from meterwatt.web import criar_app
    from conftest import Cliente
    p = Plataforma(config.carregar(ambiente), MensageiroMemoria())
    conta_pronta(Cliente(criar_app(p)), p, email="bia@exemplo.com.br")
    p.fechar_conexao_da_thread()
    assert main(["--admin", "bia@exemplo.com.br"]) == 0
    assert main(["--admins"]) == 0
    saida = capsys.readouterr().out
    assert "bia@exemplo.com.br  0 chave(s) de acesso  (sem chave: o painel não abre)" in saida
    assert main(["--tirar-admin", "bia@exemplo.com.br"]) == 0
    assert main(["--admin", "ninguem@exemplo.com.br"]) == 2
