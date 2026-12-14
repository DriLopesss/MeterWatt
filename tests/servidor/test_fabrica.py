"""Cadastro de fábrica: o primeiro pareamento de cada id exige a chave gravada no medidor."""
import json

from conftest import conta_pronta


def novo_codigo(cliente):
    r = cliente.post("/api/medidores/codigo")
    assert r.status_code == 201, r.get_json()
    return r.get_json()["codigo"]


def pedir(plataforma, mid, codigo, **extra):
    corpo = {"codigo": codigo, "segredo": "0123456789abcdef0123456789abcdef", **extra}
    return plataforma.medidores.processar_mqtt(f"meterwatt/{mid}/pareamento", json.dumps(corpo).encode())


def test_com_exigencia_so_pareia_quem_tem_a_chave(ambiente, relogio):
    from conftest import Cliente
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    from meterwatt.web import criar_app
    p = Plataforma(config.carregar({**ambiente, "MW_PAREAMENTO_FABRICA": "1"}), MensageiroMemoria(), relogio=relogio)
    p.publicar = lambda *a: None
    ana = conta_pronta(Cliente(criar_app(p)), p)
    [(mid, chave)] = p.medidores.fabricar(["mw-a1b2c3d4e5f6"], lote="2027-01")
    codigo = novo_codigo(ana)
    assert pedir(p, "mw-ffffffffffff", codigo) == "recusado"                       # id inventado, sem cadastro
    assert pedir(p, mid, codigo) == "recusado"                                     # sem a chave
    assert pedir(p, mid, codigo, fabrica="0" * 32) == "recusado"                   # chave errada
    assert pedir(p, mid, codigo, fabrica=chave.upper()) == "recusado"              # formato errado
    assert pedir(p, mid, codigo, fabrica=chave) == "pareado"                       # o mesmo código ainda valia
    assert [m["pareado"] for m in p.medidores.lista_de_fabrica()] == [True]
    eventos = [r["detalhe"] for r in p.db().execute("SELECT detalhe FROM auditoria WHERE evento = 'pareamento_recusado'")]
    assert any("chave de fábrica" in (e or "") for e in eventos)
    p.fechar_conexao_da_thread()


def test_quem_tem_a_senha_de_provisao_nao_reserva_medidor_alheio(cliente, novo_cliente, plataforma):
    """Sem exigência geral, um id cadastrado na fábrica já exige a chave: o golpe de "reservar" não funciona."""
    [(mid, chave)] = plataforma.medidores.fabricar(["mw-0011223344aa"])
    golpista = conta_pronta(novo_cliente(), plataforma, email="golpe@exemplo.com.br")
    assert pedir(plataforma, mid, novo_codigo(golpista)) == "recusado"
    dona = conta_pronta(cliente, plataforma)
    assert pedir(plataforma, mid, novo_codigo(dona), fabrica=chave) == "pareado"


def test_depois_do_primeiro_pareamento_vale_o_segredo_do_aparelho(cliente, plataforma):
    [(mid, chave)] = plataforma.medidores.fabricar(["mw-0011223344bb"])
    conta_pronta(cliente, plataforma)
    assert pedir(plataforma, mid, novo_codigo(cliente), fabrica=chave) == "pareado"
    # Removido e pareado de novo (o mesmo aparelho, com o segredo dele): não precisa mais da chave de fábrica.
    assert cliente.delete(f"/api/medidores/{mid}").status_code == 200
    assert pedir(plataforma, mid, novo_codigo(cliente)) == "pareado"


def test_sem_cadastro_e_sem_exigencia_continua_como_antes(cliente, plataforma):
    conta_pronta(cliente, plataforma)
    assert pedir(plataforma, "mw-semcadastro", novo_codigo(cliente)) == "pareado"


def test_fabricar_valida_e_nao_guarda_a_chave(plataforma):
    import pytest
    with pytest.raises(ValueError, match="Id inválido"):
        plataforma.medidores.fabricar(["medidor-1"])
    [(mid, chave)] = plataforma.medidores.fabricar(["mw-0011223344cc"])
    with pytest.raises(ValueError, match="já está cadastrado"):
        plataforma.medidores.fabricar([mid])
    [(_, nova)] = plataforma.medidores.fabricar([mid], refazer=True)
    assert nova != chave
    despejo = "\n".join(str(tuple(r)) for r in plataforma.db().execute("SELECT * FROM medidores_fabrica"))
    assert chave not in despejo and nova not in despejo


def test_linha_de_comando(tmp_path, monkeypatch, capsys):
    from meterwatt.__main__ import main
    monkeypatch.setenv("MW_PASTA_INSTANCIA", str(tmp_path / "i"))
    assert main(["--fabricar", "mw-aaaaaaaaaaaa", "mw-bbbbbbbbbbbb", "--lote", "teste"]) == 0
    saida = capsys.readouterr().out
    assert saida.count('#define CHAVE_FABRICA "') == 2 and "MW_PAREAMENTO_FABRICA está desligado" in saida
    assert main(["--medidores-fabrica"]) == 0
    assert capsys.readouterr().out.count("lote teste") == 2
    assert main(["--fabricar", "x"]) == 2
