"""Bancada do MeterWatt: liga tudo para o medidor de verdade com um comando só.

    python tools/bancada.py                # prepara o que faltar e liga o Mosquitto e o site
    python tools/bancada.py --so-config    # só gera o firmware/mwatt_pzem/config.h e mostra os dados
    python tools/bancada.py --refazer-config   # gera o config.h de novo (por exemplo, se o IP mudou)

O que ele faz, na primeira vez:
- sorteia a senha do MQTT e a da rede de configuração do medidor (ficam em bancada/segredos.json, fora do Git);
- cria o arquivo de senhas e a configuração do Mosquitto em bancada/;
- descobre o IP do computador na rede da casa e escreve firmware/mwatt_pzem/config.h com o IP e as
  senhas (o config.h também fica fora do Git), pronto para gravar na Arduino IDE.

Toda vez: liga o Mosquitto (porta 1883, com usuário e senha) e o site (porta 8000, aberto para a rede da
casa, para o celular), mostra quando o medidor conecta e desliga os dois com Ctrl+C.

O ESP32 e o computador precisam estar no mesmo Wi-Fi. No Windows, libere as portas 1883 e 8000 no
firewall uma vez (o programa mostra o comando).
"""
import argparse
import json
import os
import re
import secrets
import shutil
import socket
import string
import subprocess
import sys
import threading
import time
import urllib.request

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASTA = os.path.join(RAIZ, "bancada")
SEGREDOS = os.path.join(PASTA, "segredos.json")
FIRMWARE = os.path.join(RAIZ, "firmware", "mwatt_pzem")
USUARIO_MQTT = "meterwatt"
PORTA_MQTT = 1883
PORTA_SITE = 8000
LETRAS = string.ascii_letters + string.digits      # sem símbolos: nada de aspas para escapar no PowerShell ou no C


def senha_nova(tamanho=16):
    return "".join(secrets.choice(LETRAS) for _ in range(tamanho))


def ler_segredos():
    if os.path.exists(SEGREDOS):
        with open(SEGREDOS, encoding="utf-8") as f:
            return json.load(f)
    os.makedirs(PASTA, exist_ok=True)
    s = {"mqtt_senha": senha_nova(), "portal_senha": senha_nova(12)}
    with open(SEGREDOS, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)
    return s


def ip_da_rede():
    """O IP do computador na rede da casa. Um socket UDP "conectado" não manda nada: só pergunta ao sistema
    por qual placa de rede ele sairia."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        except OSError:
            ip = "127.0.0.1"
    return ip


def montar_config(exemplo, ip, mqtt_senha, portal_senha):
    """O config.h a partir do config.example.h: só troca as linhas que mudam de uma bancada para outra."""
    trocas = {
        "SENHA_PORTAL": f'"{portal_senha}"',
        "MQTT_HOST": f'"{ip}"',
        "MQTT_PORTA": str(PORTA_MQTT),
        "MQTT_USUARIO": f'"{USUARIO_MQTT}"',
        "MQTT_SENHA": f'"{mqtt_senha}"',
        "INTERVALO_ENVIO_MS": "1000",
    }
    texto = exemplo
    for nome, valor in trocas.items():
        texto, n = re.subn(rf"^(#define\s+{nome}\s+)(\S+)(.*)$", lambda m: f"{m.group(1)}{valor}{m.group(3)}", texto, count=1, flags=re.M)
        if n != 1:
            raise SystemExit(f"Não achei a linha #define {nome} no config.example.h.")
    cabeca = "// Gerado por tools/bancada.py. Fica fora do Git: tem as senhas desta bancada.\n"
    return cabeca + texto


def valor_no_config(texto, nome):
    m = re.search(rf'^#define\s+{nome}\s+"?([^"\s]*)"?', texto, flags=re.M)
    return m.group(1) if m else None


def achar(programa):
    caminho = shutil.which(programa)
    if caminho:
        return caminho
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
            candidato = os.path.join(base, "mosquitto", programa + ".exe")
            if os.path.exists(candidato):
                return candidato
    return None


def porta_ocupada(porta):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", porta)) == 0


def preparar_config(segredos, ip, refazer):
    destino = os.path.join(FIRMWARE, "config.h")
    if os.path.exists(destino) and not refazer:
        atual = open(destino, encoding="utf-8").read()
        host = valor_no_config(atual, "MQTT_HOST")
        if host != ip:
            print(f"! O config.h aponta para {host}, mas o IP deste computador agora é {ip}.")
            print("  Rode de novo com --refazer-config e grave o ESP32, ou troque o servidor na página MeterWatt-XXXX.")
        return destino, False
    exemplo = open(os.path.join(FIRMWARE, "config.example.h"), encoding="utf-8").read()
    with open(destino, "w", encoding="utf-8") as f:
        f.write(montar_config(exemplo, ip, segredos["mqtt_senha"], segredos["portal_senha"]))
    return destino, True


def preparar_mosquitto(segredos):
    exe, passwd = achar("mosquitto"), achar("mosquitto_passwd")
    if not exe or not passwd:
        raise SystemExit("Não achei o Mosquitto. Instale pelo https://mosquitto.org/download/ e rode de novo.")
    senhas = os.path.join(PASTA, "senhas.txt")
    subprocess.run([passwd, "-c", "-b", senhas, USUARIO_MQTT, segredos["mqtt_senha"]], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    conf = os.path.join(PASTA, "mosquitto.conf")
    with open(conf, "w", encoding="ascii") as f:
        f.write(f"listener {PORTA_MQTT}\nallow_anonymous false\npassword_file {senhas}\n")
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            f.write("user root\n")     # Linux como root: senão o Mosquitto troca de usuário e não lê as senhas
    if " " in senhas:
        print(f"! O caminho {senhas} tem espaço; se o Mosquitto não achar o arquivo de senhas, mova a pasta MeterWatt.")
    return exe, conf


def acompanhar_broker(processo, parar):
    """Do registro do Mosquitto, só o que interessa na bancada: medidor entrou, saiu ou foi recusado."""
    padroes = [
        (re.compile(r"Client (\S+) disconnected, not authori[sz]ed"),
         lambda m: f"[broker] RECUSOU {m.group(1)}: usuário ou senha do MQTT errados (confira na página MeterWatt-XXXX)"),
        (re.compile(r"Client <unknown>"), None),                      # conferência de porta, sem importância
        (re.compile(r"New client connected from (\S+) as (\S+)"), lambda m: f"[broker] conectou: {m.group(2)} ({m.group(1).rsplit(':', 1)[0]})"),
        (re.compile(r"Client (\S+) (?:closed its connection|disconnected)"), lambda m: f"[broker] saiu: {m.group(1)}"),
        (re.compile(r"Client (\S+) has exceeded timeout"), lambda m: f"[broker] parou de responder: {m.group(1)}"),
        (re.compile(r"Error|Address already in use|Only one usage", re.I), lambda m: f"[broker] erro: {m.string.strip()}"),
    ]
    for linha in iter(processo.stdout.readline, ""):
        if parar.is_set():
            break
        for padrao, texto in padroes:
            m = padrao.search(linha)
            if m:
                if texto:
                    print(texto(m), flush=True)
                break


def esperar(url, segundos=30):
    fim = time.time() + segundos
    while time.time() < fim:
        try:
            urllib.request.urlopen(url, timeout=1)
            return True
        except OSError:
            time.sleep(0.4)
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--so-config", action="store_true", help="só gera o config.h do firmware e mostra os dados")
    ap.add_argument("--refazer-config", action="store_true", help="gera o config.h de novo (IP novo, por exemplo)")
    ap.add_argument("--ip", help="IP deste computador na rede da casa (se o automático errar)")
    ap.add_argument("--tarifa", default=os.environ.get("MW_TARIFA_PADRAO", "0.95"), help="R$ por kWh (padrão 0.95)")
    args = ap.parse_args()

    segredos = ler_segredos()
    ip = args.ip or ip_da_rede()
    config_h, novo = preparar_config(segredos, ip, args.refazer_config)

    linha = "-" * 68
    print(linha)
    print(f"  IP deste computador ............ {ip}")
    print(f"  firmware/mwatt_pzem/config.h ... {'gerado agora' if novo else 'já existia (mantido)'}")
    print(f"  Rede de configuração do medidor  MeterWatt-XXXX, senha {segredos['portal_senha']}")
    print(f"  MQTT ........................... {ip}:{PORTA_MQTT}, usuário {USUARIO_MQTT} (a senha já está no config.h)")
    print(linha)
    if ip.startswith("127."):
        print("! Não achei a rede da casa. Confira o Wi-Fi do computador ou informe o IP com --ip.")
    if args.so_config:
        return

    if os.name == "nt" and not segredos.get("aviso_firewall"):
        print("Primeira vez neste computador: libere as portas no firewall, num PowerShell como administrador:")
        print(f'  New-NetFirewallRule -DisplayName "MeterWatt MQTT" -Direction Inbound -Protocol TCP -LocalPort {PORTA_MQTT} -Action Allow -Profile Private')
        print(f'  New-NetFirewallRule -DisplayName "MeterWatt site" -Direction Inbound -Protocol TCP -LocalPort {PORTA_SITE} -Action Allow -Profile Private')
        print("  (e deixe o Wi-Fi da casa como Rede privada nas configurações do Windows)")
        print(linha)
        segredos["aviso_firewall"] = True
        with open(SEGREDOS, "w", encoding="utf-8") as f:
            json.dump(segredos, f, indent=2)

    for porta, nome, dica in ((PORTA_MQTT, "1883 (MQTT)", "Já tem um Mosquitto rodando (talvez como serviço do Windows: "
                               "num PowerShell como administrador, rode net stop mosquitto)."),
                              (PORTA_SITE, "8000 (site)", "O site já está aberto em outra janela: feche-a antes.")):
        if porta_ocupada(porta):
            raise SystemExit(f"A porta {nome} já está em uso. {dica}")

    exe, conf = preparar_mosquitto(segredos)
    parar = threading.Event()
    broker = subprocess.Popen([exe, "-c", conf, "-v"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              encoding="utf-8", errors="replace")
    threading.Thread(target=acompanhar_broker, args=(broker, parar), daemon=True).start()
    fim = time.time() + 10
    while not porta_ocupada(PORTA_MQTT) and time.time() < fim and broker.poll() is None:
        time.sleep(0.2)
    if broker.poll() is not None or not porta_ocupada(PORTA_MQTT):
        raise SystemExit("O Mosquitto não subiu. Rode à mão para ver o erro: " + f'"{exe}" -c "{conf}" -v')

    env = dict(os.environ, MQTT_HOST="localhost", MQTT_PORTA=str(PORTA_MQTT), MQTT_USUARIO=USUARIO_MQTT,
               MQTT_SENHA=segredos["mqtt_senha"], MW_HTTP_HOST="0.0.0.0", MW_HTTP_PORTA=str(PORTA_SITE),
               MW_TARIFA_PADRAO=args.tarifa)
    site = subprocess.Popen([sys.executable, "-m", "meterwatt"], cwd=os.path.join(RAIZ, "src"), env=env)
    try:
        if not esperar(f"http://localhost:{PORTA_SITE}/api/publico/saude"):
            raise SystemExit("O site não subiu: veja as mensagens acima.")
        print(linha)
        print(f"  Pronto. No computador: http://localhost:{PORTA_SITE}   No celular (mesmo Wi-Fi): http://{ip}:{PORTA_SITE}")
        print("  Próximo passo: gravar o ESP32 na Arduino IDE (o config.h já está pronto) e parear pelo")
        print("  código de Medidores > Adicionar medidor. Ctrl+C desliga tudo.")
        print(linha, flush=True)
        while site.poll() is None and broker.poll() is None:
            time.sleep(0.5)
        if broker.poll() is not None:
            print("O Mosquitto parou. Desligando o site.")
    except KeyboardInterrupt:
        print("\nDesligando...")
    finally:
        parar.set()
        for p in (site, broker):
            if p.poll() is None:
                p.terminate()
        for p in (site, broker):
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    main()
