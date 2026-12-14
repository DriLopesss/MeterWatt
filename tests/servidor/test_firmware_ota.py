"""Firmware pela internet: publicar uma versão assinada e o medidor perguntar e baixar (firmware.py)."""
import base64
import hashlib
import json
import os
import sys

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from conftest import Cliente, conta_pronta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import assinar_firmware  # noqa: E402

SEGREDO = "abcdef0123456789abcdef0123456789"


@pytest.fixture(scope="module")
def chave():
    return ec.generate_private_key(ec.SECP256R1())


def publica_b64(chave):
    return base64.b64encode(chave.public_key().public_bytes(serialization.Encoding.DER,
                                                            serialization.PublicFormat.SubjectPublicKeyInfo)).decode()


@pytest.fixture
def mundo(ambiente, relogio, chave, tmp_path):
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    from meterwatt.web import criar_app
    p = Plataforma(config.carregar({**ambiente, "MW_FIRMWARE_CHAVE_PUBLICA": publica_b64(chave)}), MensageiroMemoria(),
                   relogio=relogio)
    p.publicar = lambda *a: None
    app = criar_app(p)
    ana = conta_pronta(Cliente(app), p)
    codigo = ana.post("/api/medidores/codigo").get_json()["codigo"]
    assert p.medidores.processar_mqtt("meterwatt/mw-a1b2c3d4e5f6/pareamento",
                                      json.dumps({"codigo": codigo, "segredo": SEGREDO}).encode()) == "pareado"
    yield p, app, tmp_path
    p.fechar_conexao_da_thread()


def versao(tmp_path, chave, numero, tamanho=5000):
    dados = b"\xe9" + os.urandom(tamanho - 1)
    binario = tmp_path / f"fw-{numero}.bin"
    binario.write_bytes(dados)
    manifesto = tmp_path / f"fw-{numero}.bin.manifesto"
    manifesto.write_text(assinar_firmware.assinar_bytes(dados, numero, chave))
    return str(binario), str(manifesto), dados


def pedir(app, caminho, segredo=SEGREDO, mid="mw-a1b2c3d4e5f6", ip="10.0.0.5"):
    autorizacao = "Basic " + base64.b64encode(f"{mid}:{segredo}".encode()).decode()
    return app.test_client().get(caminho, headers={"Authorization": autorizacao}, environ_base={"REMOTE_ADDR": ip})


def confere_como_o_medidor(chave, texto):
    """O que atualizacao.h faz: lê o manifesto e confere a assinatura do texto com a chave pública."""
    campos = dict(l.split("=", 1) for l in texto.strip().splitlines())
    assinado = f"meterwatt-firmware\n{campos['versao']}\n{campos['tamanho']}\n{campos['sha256']}\n".encode()
    chave.public_key().verify(bytes.fromhex(campos["assinatura"]), assinado, ec.ECDSA(hashes.SHA256()))
    return campos


def test_medidor_pergunta_confere_e_baixa(mundo, chave):
    p, app, pasta = mundo
    b, m, dados = versao(pasta, chave, "3.8.1")
    assert p.firmware.publicar(b, m, percentual=100) == "3.8.1"
    r = pedir(app, "/api/firmware/novidade?fw=3.8.0")
    assert r.status_code == 200 and r.mimetype == "text/plain"
    campos = confere_como_o_medidor(chave, r.get_data(as_text=True))
    assert campos["caminho"] == "/api/firmware/arquivo/3.8.1"
    arquivo = pedir(app, campos["caminho"])
    assert arquivo.status_code == 200 and arquivo.data == dados
    assert int(arquivo.headers["Content-Length"]) == len(dados) == int(campos["tamanho"])
    assert hashlib.sha256(arquivo.data).hexdigest() == campos["sha256"]
    assert pedir(app, "/api/firmware/novidade?fw=3.8.1").status_code == 204          # já está nela
    assert pedir(app, "/api/firmware/novidade?fw=3.10.0").status_code == 204         # mais nova que a publicada


def test_oferece_a_mais_nova_e_nunca_volta(mundo, chave):
    p, app, pasta = mundo
    for n in ("3.8.1", "3.8.2", "3.9.0"):
        p.firmware.publicar(*versao(pasta, chave, n)[:2], percentual=100)
    assert "versao=3.9.0" in pedir(app, "/api/firmware/novidade?fw=3.7.0").get_data(as_text=True)
    p.firmware.retirar("3.9.0")
    assert "versao=3.8.2" in pedir(app, "/api/firmware/novidade?fw=3.7.0").get_data(as_text=True)
    assert pedir(app, "/api/firmware/arquivo/3.9.0").status_code == 404
    assert pedir(app, "/api/firmware/novidade?fw=3.8.2").status_code == 204


def test_so_medidor_pareado_com_a_senha_propria(mundo, chave):
    p, app, pasta = mundo
    p.firmware.publicar(*versao(pasta, chave, "3.8.1")[:2], percentual=100)
    assert pedir(app, "/api/firmware/novidade?fw=3.0", segredo="errado" * 5).status_code == 401
    assert pedir(app, "/api/firmware/novidade?fw=3.0", mid="mw-ffffffffffff").status_code == 401
    assert pedir(app, "/api/firmware/arquivo/3.8.1", segredo="x").status_code == 401
    assert app.test_client().get("/api/firmware/arquivo/3.8.1").status_code == 401             # sem nada
    r = app.test_client().get("/api/firmware/novidade", headers={"Authorization": "Basic %%%"})
    assert r.status_code == 401


def test_muitas_senhas_erradas_bloqueiam_a_rede(mundo, chave):
    p, app, pasta = mundo
    p.firmware.publicar(*versao(pasta, chave, "3.8.1")[:2], percentual=100)
    for _ in range(30):
        assert pedir(app, "/api/firmware/novidade?fw=3.0", segredo="chute", ip="10.9.9.9").status_code == 401
    assert pedir(app, "/api/firmware/novidade?fw=3.0", ip="10.9.9.9").status_code == 401         # até a certa, desta rede
    assert pedir(app, "/api/firmware/novidade?fw=3.0", ip="10.0.0.7").status_code == 200         # outra rede segue


def test_envio_escalonado(mundo, chave):
    p, app, pasta = mundo
    p.firmware.publicar(*versao(pasta, chave, "3.8.1")[:2], percentual=0)
    assert pedir(app, "/api/firmware/novidade?fw=3.0").status_code == 204
    assert pedir(app, "/api/firmware/arquivo/3.8.1").status_code == 404
    escolhidos = sum(p.firmware._no_grupo(f"mw-{i:012x}", "3.8.1", 25) for i in range(4000))
    assert 850 < escolhidos < 1150                                                           # uns 25%
    p.firmware.mudar_percentual("3.8.1", 100)
    assert pedir(app, "/api/firmware/novidade?fw=3.0").status_code == 200


def test_publicar_confere_tudo(mundo, chave, tmp_path):
    p, app, pasta = mundo
    b, m, dados = versao(pasta, chave, "3.8.1")
    outra = ec.generate_private_key(ec.SECP256R1())
    b2, m2, _ = versao(pasta, outra, "3.8.2")
    with pytest.raises(ValueError, match="assinatura não confere"):
        p.firmware.publicar(b2, m2)
    with open(b, "ab") as f:
        f.write(b"x")                                    # binário mexido depois de assinado
    with pytest.raises(ValueError, match="não é o do manifesto"):
        p.firmware.publicar(b, m)
    b3, m3, _ = versao(pasta, chave, "3.8.3")
    p.firmware.publicar(b3, m3)
    with pytest.raises(ValueError, match="já foi publicada"):
        p.firmware.publicar(b3, m3)
    with pytest.raises(ValueError, match="de 0 a 100"):
        p.firmware.mudar_percentual("3.8.3", 101)
    assert [f["versao"] for f in p.firmware.listar()] == ["3.8.3"]
    assert oct(os.stat(os.path.join(p.firmware.pasta, "3.8.3.bin")).st_mode & 0o777) == "0o600" or os.name == "nt"


def test_sem_chave_publica_nao_publica(ambiente, relogio, chave, tmp_path):
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    p = Plataforma(config.carregar(ambiente), MensageiroMemoria(), relogio=relogio)
    with pytest.raises(ValueError, match="MW_FIRMWARE_CHAVE_PUBLICA"):
        p.firmware.publicar(*versao(tmp_path, chave, "3.8.1")[:2])
    p.fechar_conexao_da_thread()


def test_ferramenta_gera_chave_e_assina(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(assinar_firmware, "CABECALHO", str(tmp_path / "chave_firmware.h"))
    assinar_firmware.main(["gerar-chave", str(tmp_path / "chaves")])
    saida = capsys.readouterr().out
    privada = tmp_path / "chaves" / "firmware-privada.pem"
    assert privada.exists() and (os.name == "nt" or oct(privada.stat().st_mode & 0o777) == "0o600")
    cabecalho = (tmp_path / "chave_firmware.h").read_text()
    assert "TEM_CHAVE_FIRMWARE = true" in cabecalho and "PRIVATE" not in cabecalho
    numeros = cabecalho.split("CHAVE_FIRMWARE[65] = {")[1].split("}")[0].replace("\n", "").split(",")
    assert len(numeros) == 65 and numeros[0].strip() == "0x04"          # o ponto público cru: 0x04 || X || Y
    assert "MW_FIRMWARE_CHAVE_PUBLICA=" in saida
    with pytest.raises(SystemExit):
        assinar_firmware.main(["gerar-chave", str(tmp_path / "chaves")])          # não sobrescreve sem --forcar
    binario = tmp_path / "x.bin"
    binario.write_bytes(b"\xe9" + b"\x00" * 99)               # sem a versão dentro: o medidor baixaria para sempre
    assert assinar_firmware.main(["assinar", str(binario), "--versao", "3.8.1", "--chave", str(privada)]) == 2
    assert "VERSAO_FW" in capsys.readouterr().err
    binario.write_bytes(b"\xe9" + b"\x00" * 40 + b"3.8.1\x00" + b"\x00" * 53)
    assert assinar_firmware.main(["assinar", str(binario), "--versao", "3.8.1", "--chave", str(privada)]) == 0
    assert "versao=3.8.1" in (tmp_path / "x.bin.manifesto").read_text()
    binario.write_bytes(b"MZ nao e firmware")
    assert assinar_firmware.main(["assinar", str(binario), "--versao", "3.8.1", "--chave", str(privada)]) == 2
    assert assinar_firmware.main(["assinar", str(binario), "--versao", "3.8.x", "--chave", str(privada)]) == 2


def test_linha_de_comando(tmp_path, monkeypatch, capsys, chave):
    from meterwatt.__main__ import main
    monkeypatch.setenv("MW_PASTA_INSTANCIA", str(tmp_path / "i"))
    monkeypatch.setenv("MW_FIRMWARE_CHAVE_PUBLICA", publica_b64(chave))
    b, m, _ = versao(tmp_path, chave, "3.8.1")
    assert main(["--publicar-firmware", b, m, "--percentual", "20"]) == 0
    assert "para 20%" in capsys.readouterr().out
    assert main(["--percentual-firmware", "3.8.1", "50"]) == 0
    assert main(["--firmwares"]) == 0
    assert "3.8.1" in capsys.readouterr().out and True
    assert main(["--retirar-firmware", "3.8.1"]) == 0
    assert main(["--retirar-firmware", "3.8.1"]) == 2


def test_bancada_e_producao_nao_se_misturam(ambiente, relogio, chave, tmp_path):
    """A versão assinada na bancada (outro texto) não serve em produção, e vice-versa, mesmo com a mesma chave."""
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    dados = b"\xe9" + os.urandom(999)
    for nome, bancada in (("producao", False), ("bancada", True)):
        (tmp_path / f"{nome}.bin").write_bytes(dados)
        (tmp_path / f"{nome}.manifesto").write_text(assinar_firmware.assinar_bytes(dados, "3.8.1", chave, bancada=bancada))
    for modo_bancada in (False, True):
        cfg = config.carregar({**ambiente, "MW_PASTA_INSTANCIA": str(tmp_path / f"i{modo_bancada}"),
                               "MW_FIRMWARE_CHAVE_PUBLICA": publica_b64(chave), "MW_FIRMWARE_BANCADA": "1" if modo_bancada else "0"})
        p = Plataforma(cfg, MensageiroMemoria(), relogio=relogio)
        certo, errado = ("bancada", "producao") if modo_bancada else ("producao", "bancada")
        with pytest.raises(ValueError, match="não confere"):
            p.firmware.publicar(str(tmp_path / f"{errado}.bin"), str(tmp_path / f"{errado}.manifesto"))
        assert p.firmware.publicar(str(tmp_path / f"{certo}.bin"), str(tmp_path / f"{certo}.manifesto")) == "3.8.1"
        p.fechar_conexao_da_thread()


def test_producao_recusa_modo_bancada():
    from meterwatt import config
    base = {"MW_MODO": "producao", "MW_URL_PUBLICA": "https://painel.exemplo.com.br", "MW_CHAVE_CRIPTO": config.gerar_chave(),
            "MW_SMTP_HOST": "smtp.exemplo.com.br"}
    with pytest.raises(config.ConfiguracaoInvalida, match="MW_FIRMWARE_BANCADA"):
        config.carregar({**base, "MW_FIRMWARE_BANCADA": "1"})
