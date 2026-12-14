"""Banco enxuto: leituras detalhadas como a média de cada 10 s; o "agora" do painel continua a cada segundo."""
import json
import sqlite3

from conftest import conta_pronta, leitura_pzem, parear
from meterwatt import banco


def mandar(plataforma, relogio, mid, potencia, contador, **extra):
    relogio.avancar(1)
    return plataforma.medidores.processar_mqtt(f"meterwatt/{mid}/telemetria", leitura_pzem(potencia, contador, **extra))


def linhas(plataforma, mid):
    return plataforma.db().execute("SELECT * FROM leituras WHERE medidor_id = ? ORDER BY instante", (mid,)).fetchall()


def test_uma_linha_a_cada_10_s_com_a_media(cliente, plataforma, relogio):
    conta_pronta(cliente, plataforma)
    mid = parear(cliente, plataforma)
    for i in range(25):
        assert mandar(plataforma, relogio, mid, 100 if i % 2 else 300, 1000 + i) == "gravada"
        agora = cliente.get("/api/medidores").get_json()["medidores"][0]
        assert agora["potencia"] == (100 if i % 2 else 300)          # o painel vê cada leitura, ao vivo
    gravadas = linhas(plataforma, mid)
    assert len(gravadas) == 3                                        # t=1 (a primeira), t=11 e t=21
    assert gravadas[0]["potencia_w"] == 300
    assert 180 <= gravadas[1]["potencia_w"] <= 220 and 180 <= gravadas[2]["potencia_w"] <= 220
    assert all(l["sensor_ok"] == 1 for l in gravadas)


def test_periodo_so_com_erro_vira_linha_de_erro(cliente, plataforma, relogio):
    conta_pronta(cliente, plataforma)
    mid = parear(cliente, plataforma)
    mandar(plataforma, relogio, mid, 200, 1000)
    for _ in range(10):
        relogio.avancar(1)
        plataforma.medidores.processar_mqtt(f"meterwatt/{mid}/telemetria", json.dumps({"sensor_ok": False, "erro_sensor": "sem_resposta"}).encode())
    gravadas = linhas(plataforma, mid)
    assert [l["sensor_ok"] for l in gravadas] == [1, 0] and gravadas[1]["erro_sensor"] == "sem_resposta"
    m = cliente.get("/api/medidores").get_json()["medidores"][0]
    assert m["sensor_ok"] is False and m["erro_sensor"] == "sem_resposta"


def test_periodo_misto_guarda_a_media_das_boas(cliente, plataforma, relogio):
    conta_pronta(cliente, plataforma)
    mid = parear(cliente, plataforma)
    mandar(plataforma, relogio, mid, 200, 1000)
    for i in range(10):
        if i % 3 == 0:
            relogio.avancar(1)
            plataforma.medidores.processar_mqtt(f"meterwatt/{mid}/telemetria", json.dumps({"sensor_ok": False, "erro_sensor": "crc_invalido"}).encode())
        else:
            mandar(plataforma, relogio, mid, 400, 1001 + i)
    gravadas = linhas(plataforma, mid)
    assert len(gravadas) == 2 and gravadas[1]["sensor_ok"] == 1 and gravadas[1]["potencia_w"] == 400


def test_intervalo_configuravel(ambiente, relogio):
    from conftest import Cliente
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    from meterwatt.web import criar_app
    p = Plataforma(config.carregar({**ambiente, "MW_LEITURAS_INTERVALO_S": "1"}), MensageiroMemoria(), relogio=relogio)
    p.publicar = lambda *a: None
    c = conta_pronta(Cliente(criar_app(p)), p)
    mid = parear(c, p)
    for i in range(8):
        mandar(p, relogio, mid, 150, 1000 + i)
    assert len(linhas(p, mid)) == 8
    for valor, esperado in (("0", 1.0), ("500", 60.0), ("abc", None)):
        try:
            assert config.carregar({**ambiente, "MW_LEITURAS_INTERVALO_S": valor}).leituras_intervalo_s == esperado
        except ValueError:
            assert esperado is None
    p.fechar_conexao_da_thread()


def test_apagar_consumo_limpa_a_leitura_atual(cliente, plataforma, relogio):
    from conftest import SENHA
    conta_pronta(cliente, plataforma)
    mid = parear(cliente, plataforma)
    for i in range(3):
        mandar(plataforma, relogio, mid, 250, 1000 + i)
    assert cliente.post("/api/privacidade/apagar-consumo", {"senha": SENHA}).status_code == 200
    conn = plataforma.db()
    assert conn.execute("SELECT COUNT(*) FROM leituras_atuais").fetchone()[0] == 0
    assert cliente.get("/api/medidores").get_json()["medidores"][0]["potencia"] is None
    mandar(plataforma, relogio, mid, 250, 1003)
    assert len(linhas(plataforma, mid)) == 1                  # o período recomeça do zero


def test_exportar_traz_a_ultima_leitura(cliente, plataforma, relogio):
    conta_pronta(cliente, plataforma)
    mid = parear(cliente, plataforma)
    for i in range(5):
        mandar(plataforma, relogio, mid, 100 + i, 1000 + i)
    dados = json.loads(cliente.post("/api/privacidade/exportar").data)
    recentes = dados["medidores"][0]["leituras_recentes"]
    assert recentes[-1]["potencia_w"] == 104 and len(recentes) == 2


def test_migracao_22_copia_a_ultima_leitura(tmp_path):
    caminho = str(tmp_path / "antigo.db")
    conn = sqlite3.connect(caminho)
    for numero, sql in enumerate(banco.MIGRACOES[:21]):
        conn.executescript("BEGIN;" + sql + f"; PRAGMA user_version = {numero + 1}; COMMIT;")
    def inserir(tabela, **valores):
        for col in conn.execute(f"PRAGMA table_info({tabela})"):          # preenche as colunas obrigatórias sem padrão
            if col[3] and col[4] is None and not col[5] and col[1] not in valores:
                valores[col[1]] = 0 if col[2] in ("REAL", "INTEGER") else "x"
        conn.execute(f"INSERT INTO {tabela} ({', '.join(valores)}) VALUES ({', '.join('?' * len(valores))})", tuple(valores.values()))
    inserir("usuarios", id=1, email="a@b.c")
    inserir("medidores", id="mw-1", usuario_id=1)
    for t, w in ((10, 100), (11, 120), (12, 140)):
        conn.execute("INSERT INTO leituras (medidor_id, instante, sensor_ok, potencia_w) VALUES ('mw-1', ?, 1, ?)", (t, w))
    conn.commit()
    conn.close()
    novo = banco.abrir(caminho)
    banco.migrar(novo)
    linha = novo.execute("SELECT instante, potencia_w FROM leituras_atuais").fetchall()
    assert [tuple(r) for r in linha] == [(12.0, 140.0)]
    assert novo.execute("PRAGMA user_version").fetchone()[0] == len(banco.MIGRACOES)
