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
    assert "troque-esta-senha" not in texto
    # O resto do arquivo fica igual (endereços do PZEM, pinos, comentários).
    assert re.search(r"#define PZEM_ENDERECOS \{0xF8\}", texto)
    assert texto.count("#define") == exemplo.count("#define")


def test_senhas_sem_simbolos():
    for _ in range(50):
        s = bancada.senha_nova()
        assert len(s) == 16 and s.isalnum()
