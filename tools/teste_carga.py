"""Teste de carga: quantos medidores e pessoas cabem num servidor de 1 vCPU.

Sobe o servidor de verdade e o Mosquitto presos a UM núcleo do processador (taskset, como uma máquina de 1 vCPU); o
gerador de carga fica nos outros núcleos. Para cada quantidade de medidores:

- cada medidor tem a própria conta (criadas antes, pelo mesmo código do site) e manda uma leitura do PZEM por
  segundo, espalhadas ao longo do segundo, pelo MQTT;
- uma parte das pessoas (--abertos, padrão 10%) fica com o painel aberto, pedindo o que o app pede: os medidores a
  cada 2 s e o "para onde vai agora" a cada 5 s.

Mede no servidor e no broker o processador (% de um núcleo) e a memória, quanto o "agora" de cada medidor está
atrasado (a leitura mais nova guardada contra o relógio) e quanto o painel demora para responder.

    python tools/teste_carga.py                          # 50, 100, 200 e 400 medidores, 60 s cada
    python tools/teste_carga.py --medidores 100,300 --segundos 30
    python tools/teste_carga.py --json carga.json

Só Linux (taskset e /proc). Precisa do Mosquitto instalado. O computador do teste não é o servidor alugado: use os
números para achar o limite e a folga, conferindo depois no servidor de verdade com poucos medidores.
"""
import argparse
import http.client
import json
import os
import random
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RAIZ, "src"))
SENHA = "Carga-de-teste-2026-tomada"
TICK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


def porta_livre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def esperar(url, segundos=40):
    fim = time.time() + segundos
    while time.time() < fim:
        try:
            urllib.request.urlopen(url, timeout=1)
            return True
        except OSError:
            time.sleep(0.3)
    return False


# ------------------------------------------------------------------ preparo: contas e medidores

def preparar(instancia, quantos):
    """Cria `quantos` contas confirmadas, cada uma com um medidor pareado. Devolve [(id do medidor, cookie)]."""
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    from meterwatt.web import criar_app
    cfg = config.carregar({"MW_PASTA_INSTANCIA": instancia, "MW_TARIFA_PADRAO": "0.95"})
    p = Plataforma(cfg, MensageiroMemoria())
    app = criar_app(p)
    contas = []
    inicio = time.time()
    for i in range(quantos):
        ip = f"10.{i // 250}.{i % 250}.7"                # cada casa na sua rede (os limites contam por rede)
        cliente = app.test_client()
        email = f"carga{i}@exemplo.com.br"
        def chamar(metodo, url, dados=None, csrf=None):
            cab = {"X-CSRF-Token": csrf} if csrf else {}
            return cliente.open(url, method=metodo, json=dados, headers=cab, environ_base={"REMOTE_ADDR": ip})
        r = chamar("POST", "/api/conta/cadastro", {"nome": f"Casa {i}", "email": email, "senha": SENHA,
                                                   "aceites": {"termos": True, "privacidade": True, "consumo": True}})
        assert r.status_code == 202, r.get_json()
        texto = p.mensageiro.ultimo_para(email)["texto"]
        token = texto.split("/#confirmar/", 1)[1].split()[0]
        assert chamar("POST", "/api/conta/confirmar", {"token": token}).status_code == 200
        r = chamar("POST", "/api/conta/entrar", {"email": email, "senha": SENHA})
        assert r.status_code == 200 and r.get_json()["etapa"] == "completa", r.get_json()
        csrf = chamar("GET", "/api/conta/eu").get_json()["csrf"]
        r = chamar("POST", "/api/medidores/codigo", {}, csrf=csrf)
        assert r.status_code == 201, r.get_json()
        codigo = r.get_json()["codigo"]
        mid = f"mw-carga{i:05d}"
        segredo = f"{random.getrandbits(128):032x}"
        resposta = p.medidores.processar_mqtt(f"meterwatt/{mid}/pareamento",
                                              json.dumps({"codigo": codigo, "segredo": segredo}).encode())
        assert resposta == "pareado", resposta
        cookie = cliente.get_cookie("mw_sessao").value
        contas.append((mid, cookie))
        if (i + 1) % 50 == 0:
            print(f"  {i + 1} contas prontas ({time.time() - inicio:.0f} s)", flush=True)
    p.fechar_conexao_da_thread()
    return contas


# ------------------------------------------------------------------ medição do processo

def tempo_cpu(pid):
    with open(f"/proc/{pid}/stat") as f:
        campos = f.read().rsplit(")", 1)[1].split()
    return (int(campos[11]) + int(campos[12])) / TICK          # utime + stime, em segundos


def memoria_mb(pid):
    with open(f"/proc/{pid}/status") as f:
        for linha in f:
            if linha.startswith("VmRSS:"):
                return int(linha.split()[1]) / 1024
    return 0.0


def percentil(valores, p):
    if not valores:
        return None
    v = sorted(valores)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]


# ------------------------------------------------------------------ carga

class Medidores(threading.Thread):
    """Os medidores mandando uma leitura por segundo cada, espalhadas ao longo do segundo (poucas conexões: para o
    servidor, o custo é o de processar cada mensagem)."""

    def __init__(self, ids, porta, usuario, senha, parar):
        super().__init__(daemon=True)
        import paho.mqtt.client as mqtt
        self.ids, self.parar, self.enviadas = ids, parar, 0
        self.cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"carga-{random.getrandbits(32):08x}")
        self.cliente.username_pw_set(usuario, senha)
        self.cliente.max_queued_messages_set(0)
        self.cliente.connect("127.0.0.1", porta)
        self.cliente.loop_start()
        self.energia = {m: random.uniform(1e5, 5e6) for m in ids}

    def run(self):
        passo = 1.0 / max(1, len(self.ids))
        proximo = time.time()
        while not self.parar.is_set():
            for mid in self.ids:
                w = random.uniform(80, 4500)
                self.energia[mid] += w / 3600
                carga = {"sensor": "pzem004t", "sensor_ok": True, "tensao_v": round(random.uniform(215, 225), 1),
                         "corrente_a": round(w / 220, 3), "potencia_w": round(w, 1), "energia_wh": round(self.energia[mid], 1),
                         "frequencia_hz": 60.0, "fp": 0.95, "rssi": -60, "fw": "3.8.0", "uptime_s": int(time.time()) % 100000}
                self.cliente.publish(f"meterwatt/{mid}/telemetria", json.dumps(carga), qos=0)
                self.enviadas += 1
                proximo += passo
                espera = proximo - time.time()
                if espera > 0:
                    time.sleep(espera)
                if self.parar.is_set():
                    break
        self.cliente.loop_stop()
        self.cliente.disconnect()


class Pessoa(threading.Thread):
    """Alguém com o painel aberto: GET /api/medidores a cada 2 s e /api/agora/partes a cada 5 s (como o app)."""

    def __init__(self, porta, cookie, parar, tempos, erros):
        super().__init__(daemon=True)
        self.porta, self.cookie, self.parar, self.tempos, self.erros = porta, cookie, parar, tempos, erros

    def pedir(self, conexao, caminho):
        t0 = time.perf_counter()
        try:
            conexao.request("GET", caminho, headers={"Cookie": f"mw_sessao={self.cookie}", "Accept": "application/json"})
            r = conexao.getresponse()
            r.read()
            if r.status != 200:
                self.erros.append(f"{caminho}: {r.status}")
        except (OSError, http.client.HTTPException) as erro:
            self.erros.append(f"{caminho}: {type(erro).__name__}")
            conexao.close()
        self.tempos.setdefault(caminho, []).append((time.perf_counter() - t0) * 1000)

    def run(self):
        conexao = http.client.HTTPConnection("127.0.0.1", self.porta, timeout=30)
        time.sleep(random.uniform(0, 2))
        volta = 0
        while not self.parar.wait(2):
            self.pedir(conexao, "/api/medidores")
            if volta % 5 == 2:                           # a cada ~5 s (a cada 2,5 voltas de 2 s)
                self.pedir(conexao, "/api/agora/partes")
            if volta % 5 == 4:
                self.pedir(conexao, "/api/agora/partes")
            volta += 1
        conexao.close()


def atraso_do_agora(banco, ids):
    """Para cada medidor, quantos segundos a leitura mais nova guardada está atrás do relógio."""
    conn = sqlite3.connect(f"file:{banco}?mode=ro", uri=True, timeout=5)
    try:
        marcas = ",".join("?" * len(ids))
        linhas = conn.execute(f"SELECT medidor_id, instante FROM leituras_atuais WHERE medidor_id IN ({marcas})", ids).fetchall()
    finally:
        conn.close()
    agora = time.time()
    vistos = {m: agora - t for m, t in linhas}
    return [vistos.get(m, 9999.0) for m in ids]


def rodada(contas, abertos, segundos, porta_http, porta_mqtt, segredo_mqtt, banco, pid_site, pid_broker, nucleos_carga):
    ids = [m for m, _ in contas]
    parar = threading.Event()
    grupos = [ids[i::max(1, min(8, len(ids) // 25 or 1))] for i in range(max(1, min(8, len(ids) // 25 or 1)))]
    medidores = [Medidores(g, porta_mqtt, "meterwatt", segredo_mqtt, parar) for g in grupos]
    tempos, erros = {}, []
    pessoas = [Pessoa(porta_http, cookie, parar, tempos, erros) for _, cookie in random.sample(contas, abertos)]
    for t in medidores + pessoas:
        t.start()
    time.sleep(min(15, segundos / 3))                     # aquecimento: fila do broker e cache do banco
    tempos.clear()
    erros.clear()
    enviadas0 = sum(m.enviadas for m in medidores)
    cpu0 = {n: tempo_cpu(pid) for n, pid in (("site", pid_site), ("broker", pid_broker))}
    t0 = time.time()
    atrasos, memorias = [], []
    while time.time() - t0 < segundos:
        time.sleep(5)
        atrasos.extend(atraso_do_agora(banco, ids))
        memorias.append(memoria_mb(pid_site))
    duracao = time.time() - t0
    cpu = {n: 100 * (tempo_cpu(pid) - cpu0[n]) / duracao for n, pid in (("site", pid_site), ("broker", pid_broker))}
    enviadas = sum(m.enviadas for m in medidores) - enviadas0
    parar.set()
    for t in medidores + pessoas:
        t.join(15)
    todos = [x for v in tempos.values() for x in v]
    return {
        "medidores": len(ids), "painel_aberto": abertos, "segundos": round(duracao),
        "mensagens_por_s": round(enviadas / duracao, 1),
        "cpu_site_pct": round(cpu["site"], 1), "cpu_broker_pct": round(cpu["broker"], 1),
        "memoria_site_mb": round(max(memorias), 1) if memorias else None,
        "atraso_agora_p50_s": round(percentil(atrasos, 50), 2), "atraso_agora_p95_s": round(percentil(atrasos, 95), 2),
        "atraso_agora_max_s": round(max(atrasos), 2),
        "painel_p50_ms": round(percentil(todos, 50) or 0), "painel_p95_ms": round(percentil(todos, 95) or 0),
        "painel_max_ms": round(max(todos) if todos else 0),
        "por_pedido_p95_ms": {k: round(percentil(v, 95)) for k, v in tempos.items()},
        "pedidos": len(todos), "erros": len(erros), "exemplos_de_erro": erros[:3],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--medidores", default="50,100,200,400", help="quantidades, separadas por vírgula")
    ap.add_argument("--segundos", type=int, default=60, help="medição de cada quantidade (padrão 60)")
    ap.add_argument("--abertos", type=float, default=0.10, help="fração com o painel aberto (padrão 0.10)")
    ap.add_argument("--json", help="grava os números num arquivo")
    args = ap.parse_args()
    if not sys.platform.startswith("linux") or not shutil.which("taskset"):
        raise SystemExit("Só no Linux, com taskset (pacote util-linux).")
    mosquitto, passwd = shutil.which("mosquitto") or "/usr/sbin/mosquitto", shutil.which("mosquitto_passwd")
    if not os.path.exists(mosquitto) or not passwd:
        raise SystemExit("Instale o Mosquitto (mosquitto e mosquitto_passwd).")
    nucleos = sorted(os.sched_getaffinity(0))
    if len(nucleos) < 2:
        raise SystemExit("Precisa de pelo menos 2 núcleos: um para o servidor, outro para a carga.")
    nucleo_servidor, nucleos_carga = nucleos[0], set(nucleos[1:])
    quantidades = sorted(int(x) for x in args.medidores.split(","))

    pasta = tempfile.mkdtemp(prefix="meterwatt-carga-")
    instancia = os.path.join(pasta, "instancia")
    print(f"Criando {quantidades[-1]} contas com um medidor cada (o mesmo código do site)...", flush=True)
    contas = preparar(instancia, quantidades[-1])
    os.sched_setaffinity(0, nucleos_carga)                 # daqui em diante, a carga fica longe do núcleo do servidor

    segredo_mqtt = f"{random.getrandbits(96):024x}"
    senhas = os.path.join(pasta, "senhas.txt")
    subprocess.run([passwd, "-c", "-b", senhas, "meterwatt", segredo_mqtt], check=True, capture_output=True)
    porta_mqtt, porta_http = porta_livre(), porta_livre()
    conf = os.path.join(pasta, "mosquitto.conf")
    with open(conf, "w") as f:
        f.write(f"listener {porta_mqtt} 127.0.0.1\nallow_anonymous false\npassword_file {senhas}\nmax_queued_messages 100000\n")
        if os.geteuid() == 0:
            f.write("user root\n")
    broker = subprocess.Popen(["taskset", "-c", str(nucleo_servidor), mosquitto, "-c", conf],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    env = dict(os.environ, MW_PASTA_INSTANCIA=instancia, MW_HTTP_PORTA=str(porta_http), MW_TARIFA_PADRAO="0.95",
               MQTT_HOST="127.0.0.1", MQTT_PORTA=str(porta_mqtt), MQTT_USUARIO="meterwatt", MQTT_SENHA=segredo_mqtt)
    env.pop("MW_MODO", None)
    registro = open(os.path.join(pasta, "servidor.log"), "w")
    site = subprocess.Popen(["taskset", "-c", str(nucleo_servidor), sys.executable, "-m", "meterwatt"],
                            cwd=os.path.join(RAIZ, "src"), env=env, stdout=registro, stderr=subprocess.STDOUT)
    resultados = []
    try:
        if not esperar(f"http://127.0.0.1:{porta_http}/api/publico/saude"):
            raise SystemExit(f"O servidor não subiu (veja {registro.name}).")
        time.sleep(2)
        for n in quantidades:
            abertos = max(3, round(n * args.abertos))
            print(f"\n{n} medidores, {abertos} pessoas com o painel aberto ({args.segundos} s)...", flush=True)
            r = rodada(contas[:n], abertos, args.segundos, porta_http, porta_mqtt, segredo_mqtt,
                       os.path.join(instancia, "meterwatt.sqlite3"), site.pid, broker.pid, nucleos_carga)
            resultados.append(r)
            print(f"  servidor {r['cpu_site_pct']}% de um núcleo ({r['memoria_site_mb']} MB), broker {r['cpu_broker_pct']}%; "
                  f"{r['mensagens_por_s']} leituras/s")
            print(f"  'agora' atrasado: mediana {r['atraso_agora_p50_s']} s, 95% até {r['atraso_agora_p95_s']} s, "
                  f"pior {r['atraso_agora_max_s']} s")
            print(f"  painel: mediana {r['painel_p50_ms']} ms, 95% até {r['painel_p95_ms']} ms, pior {r['painel_max_ms']} ms "
                  f"({r['pedidos']} pedidos, {r['erros']} erros)")
            if r["cpu_site_pct"] > 95 or r["atraso_agora_p95_s"] > 10:
                print("  Saturou: o servidor não dá conta. Parando aqui.")
                break
    finally:
        site.terminate()
        broker.terminate()
        for proc in (site, broker):
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        registro.close()
    erros_servidor = [l.strip() for l in open(registro.name, encoding="utf-8", errors="replace") if " ERROR " in l]
    if erros_servidor:
        print(f"\nO servidor registrou {len(erros_servidor)} erro(s); o primeiro: {erros_servidor[0][:200]}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"resultados": resultados, "erros_servidor": erros_servidor[:20]}, f, ensure_ascii=False, indent=1)
    print(f"\nRegistro do servidor: {registro.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
