"""tools/bancada.py: o config.h do firmware gerado com o IP e as senhas da bancada."""
import importlib.util
import os
import re

RAIZ = os.path.join(os.path.dirname(__file__), "..", "..")
spec = importlib.util.spec_from_file_location("bancada", os.path.join(RAIZ, "tools", "bancada.py"))
bancada = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bancada)


def test_config_h_com_ip_e_senhas():
    exemplo = open(os.path.join(RAIZ, "firmware", "mwatt_pzem", "config.example.h"), encoding="utf-8").read()
    texto = bancada.montar_config(exemplo, "192.168.0.42", "Abc123senhaMqtt0", "Portal12senha")
    assert bancada.valor_no_config(texto, "MQTT_HOST") == "192.168.0.42"
    assert bancada.valor_no_config(texto, "MQTT_SENHA") == "Abc123senhaMqtt0"
    assert bancada.valor_no_config(texto, "SENHA_PORTAL") == "Portal12senha"
    assert bancada.valor_no_config(texto, "MQTT_PORTA") == "1883"
    assert bancada.valor_no_config(texto, "INTERVALO_ENVIO_MS") == "1000"
    assert bancada.valor_no_config(texto, "ATUALIZACAO_BANCADA") == "1"           # só o firmware da bancada
    assert bancada.valor_no_config(texto, "PORTA_ATUALIZACAO_BANCADA") == "8000"
    assert bancada.valor_no_config(exemplo, "ATUALIZACAO_BANCADA") == "0"         # o exemplo (produção) fica desligado
    assert "troque-esta-senha" not in texto
    # O resto do arquivo fica igual (endereços do PZEM, pinos, comentários).
    assert re.search(r"#define PZEM_ENDERECOS \{0xF8\}", texto)
    assert texto.count("#define") == exemplo.count("#define")


def test_senhas_sem_simbolos():
    for _ in range(50):
        s = bancada.senha_nova()
        assert len(s) == 16 and s.isalnum()


def test_versao_de_teste_publicada_na_bancada(tmp_path, monkeypatch, capsys):
    """Chave de teste criada só para o dono, cabeçalho C com o ponto público, e a versão publicada no site da bancada."""
    monkeypatch.setattr(bancada, "PASTA", str(tmp_path / "bancada"))
    monkeypatch.setattr(bancada, "SEGREDOS", str(tmp_path / "bancada" / "segredos.json"))
    monkeypatch.setattr(bancada, "CHAVE_TESTE", str(tmp_path / "bancada" / "firmware-teste-privada.pem"))
    monkeypatch.setenv("MW_PASTA_INSTANCIA", str(tmp_path / "instancia"))
    chave = bancada.chave_teste()
    assert os.name == "nt" or oct(os.stat(bancada.CHAVE_TESTE).st_mode & 0o777) == "0o600"
    assert bancada.chave_teste().private_numbers() == chave.private_numbers()        # a mesma nas próximas vezes
    cabecalho = bancada.cabecalho_teste(chave)
    numeros = cabecalho.split("CHAVE_FIRMWARE_BANCADA[65] = {")[1].split("}")[0].replace("\n", "").split(",")
    assert len(numeros) == 65 and numeros[0].strip() == "0x04" and "PRIVATE" not in cabecalho
    binario = tmp_path / "fw.bin"
    binario.write_bytes(b"\xe9" + b"\x00" * 30 + b"3.9.0\x00" + b"\x00" * 60)
    import pytest
    with pytest.raises(SystemExit):
        bancada.publicar_teste(str(binario), "3.9.1", 100)           # versão que não está no binário
    bancada.publicar_teste(str(binario), "3.9.0", 100)
    assert "meterwatt-firmware" not in open(str(binario) + ".manifesto-bancada").read()   # só os campos
    assert "Versão de teste 3.9.0 publicada" in capsys.readouterr().out
