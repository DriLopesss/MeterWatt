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

Atualização pela internet, na bancada (firmware 3.8 em diante):
- na primeira vez, sorteia uma chave SÓ DE TESTE (bancada/firmware-teste-privada.pem, fora do Git) e grava a
  pública em firmware/mwatt_pzem/chave_firmware_bancada.h; o config.h sai com ATUALIZACAO_BANCADA 1;
- grave essa versão na placa pelo USB; depois, para testar uma versão nova, mude VERSAO_FW, exporte o binário
  (Sketch > Export Compiled Binary) e, com a bancada ligada, noutro terminal:
      python tools/bancada.py --publicar-teste caminho/mwatt_pzem.ino.bin
      python tools/bancada.py --verificar-agora mw-XXXXXXXXXXXX      (ou reinicie a placa e espere 2 minutos)
- a assinatura de teste usa outro texto ("meterwatt-firmware-bancada"): nunca vale num medidor de produção, e o
  servidor em produção se recusa a ligar com MW_FIRMWARE_BANCADA.

O ESP32 e o computador precisam estar no mesmo Wi-Fi. No Windows, libere as portas 1883 e 8000 no
firewall uma vez (o programa mostra o comando).
"""
import argparse
import base64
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
CHAVE_TESTE = os.path.join(PASTA, "firmware-teste-privada.pem")
FIRMWARE = os.path.join(RAIZ, "firmware", "mwatt_pzem")
CABECALHO_TESTE = os.path.join(FIRMWARE, "chave_firmware_bancada.h")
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
        "ATUALIZACAO_BANCADA": "1",
        "PORTA_ATUALIZACAO_BANCADA": str(PORTA_SITE),
    }
    texto = exemplo
    for nome, valor in trocas.items():
        texto, n = re.subn(rf"^(#define\s+{nome}\s+)(\S+)(.*)$", lambda m: f"{m.group(1)}{valor}{m.group(3)}", texto, count=1, flags=re.M)
        if n != 1:
            raise SystemExit(f"Não achei a linha #define {nome} no config.example.h.")
    cabeca = "// Gerado por tools/bancada.py. Fica fora do Git: tem as senhas desta bancada.\n"
    return cabeca + texto


# ------------------------------------------------------------ chave SÓ DE TESTE da atualização pela internet

def _ec():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    return serialization, ec


def chave_teste(criar=True):
    """A chave privada de teste desta bancada (criada na primeira vez, só para o dono ler)."""
    serialization, ec = _ec()
    if os.path.exists(CHAVE_TESTE):
        with open(CHAVE_TESTE, "rb") as f:
            return serialization.load_pem_private_key(f.read(), password=None)
    if not criar:
        return None
    os.makedirs(PASTA, exist_ok=True)
    chave = ec.generate_private_key(ec.SECP256R1())
    descritor = os.open(CHAVE_TESTE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descritor, "wb") as f:
        f.write(chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return chave


def cabecalho_teste(chave):
    serialization, _ = _ec()
    ponto = chave.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    corpo = ",\n    ".join(", ".join(f"0x{b:02x}" for b in ponto[i:i + 13]) for i in range(0, 65, 13))
    return ("/*\n * Chave pública SÓ DE TESTE da atualização pela internet na bancada (tools/bancada.py). Só desta máquina\n"
            " * (fora do Git). Usada só com ATUALIZACAO_BANCADA 1 e o broker sem TLS do computador.\n */\n"
            "#pragma once\n#include <stdint.h>\n\n"
            f"static const uint8_t CHAVE_FIRMWARE_BANCADA[65] = {{\n    {corpo}}};\n")


def chave_publica_teste_env(chave):
    serialization, _ = _ec()
    return base64.b64encode(chave.public_key().public_bytes(serialization.Encoding.DER,
                                                             serialization.PublicFormat.SubjectPublicKeyInfo)).decode()


def versao_do_ino():
    texto = open(os.path.join(FIRMWARE, "mwatt_pzem.ino"), encoding="utf-8").read()
    m = re.search(r'^#define\s+VERSAO_FW\s+"([^"]+)"', texto, flags=re.M)
    return m.group(1) if m else None


def env_do_site(segredos, chave, tarifa="0.95"):
    return dict(os.environ, MQTT_HOST="localhost", MQTT_PORTA=str(PORTA_MQTT), MQTT_USUARIO=USUARIO_MQTT,
                MQTT_SENHA=segredos["mqtt_senha"], MW_HTTP_HOST="0.0.0.0", MW_HTTP_PORTA=str(PORTA_SITE),
                MW_TARIFA_PADRAO=tarifa, MW_FIRMWARE_CHAVE_PUBLICA=chave_publica_teste_env(chave), MW_FIRMWARE_BANCADA="1")


def publicar_teste(binario, versao, percentual):
    sys.path.insert(0, os.path.join(RAIZ, "tools"))
    from assinar_firmware import assinar_bytes, versao_no_binario
    versao = versao or versao_do_ino()
    with open(binario, "rb") as f:
        dados = f.read()
    if not dados or dados[0] != 0xE9:
        raise SystemExit("Isso não parece um firmware de ESP32 (o .bin exportado pela Arduino IDE começa com o byte 0xE9).")
    if not versao or not versao_no_binario(dados, versao):
        raise SystemExit(f"O binário não tem a versão {versao}: mude VERSAO_FW no mwatt_pzem.ino, exporte de novo e "
                         "rode outra vez (ou informe a versão com --versao).")
    chave = chave_teste(criar=False)
    if not chave:
        raise SystemExit("Ainda não há chave de teste: rode python tools/bancada.py --refazer-config e grave a placa antes.")
    manifesto = binario + ".manifesto-bancada"
    with open(manifesto, "w", encoding="ascii") as f:
        f.write(assinar_bytes(dados, versao, chave, bancada=True))
    r = subprocess.run([sys.executable, "-m", "meterwatt", "--publicar-firmware", os.path.abspath(binario),
                        os.path.abspath(manifesto), "--percentual", str(percentual)],
                       cwd=os.path.join(RAIZ, "src"), env=env_do_site(ler_segredos(), chave))
    if r.returncode:
        raise SystemExit(r.returncode)
    print(f"Versão de teste {versao} publicada na bancada. A placa pergunta 2 minutos depois de ligar, a cada 6 horas, ou já:")
    print("    python tools/bancada.py --verificar-agora mw-XXXXXXXXXXXX   (o id aparece em Medidores)")


def verificar_agora(mid):
    if not re.fullmatch(r"mw-[A-Za-z0-9_-]{1,37}", mid):
        raise SystemExit("O id do medidor começa com mw- (veja em Medidores, no site da bancada).")
    import paho.mqtt.publish as publicar
    segredos = ler_segredos()
    publicar.single(f"meterwatt/{mid}/comando", "verificar_atualizacao", qos=1, hostname="localhost", port=PORTA_MQTT,
                    auth={"username": USUARIO_MQTT, "password": segredos["mqtt_senha"]})
    print(f"Pedido enviado para {mid}. No Monitor Serial aparece \"Atualizacao: ...\" em seguida.")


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
    chave = chave_teste()
    if not os.path.exists(CABECALHO_TESTE) or refazer:
        with open(CABECALHO_TESTE, "w", encoding="utf-8") as f:
            f.write(cabecalho_teste(chave))
    if os.path.exists(destino) and not refazer:
        atual = open(destino, encoding="utf-8").read()
        host = valor_no_config(atual, "MQTT_HOST")
        if host != ip:
            print(f"! O config.h aponta para {host}, mas o IP deste computador agora é {ip}.")
            print("  Rode de novo com --refazer-config e grave o ESP32, ou troque o servidor na página MeterWatt-XXXX.")
        if valor_no_config(atual, "ATUALIZACAO_BANCADA") != "1":
            print("! O config.h é de antes da atualização na bancada: para testar, rode com --refazer-config e grave o ESP32.")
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
    ap.add_argument("--publicar-teste", metavar="BIN", help="assina com a chave de teste e publica uma versão na bancada")
    ap.add_argument("--versao", help="com --publicar-teste: a versão (padrão: VERSAO_FW do mwatt_pzem.ino)")
    ap.add_argument("--percentual", type=int, default=100, help="com --publicar-teste (padrão 100)")
    ap.add_argument("--verificar-agora", metavar="ID", help="pede para o medidor procurar versão nova já")
    ap.add_argument("--cabecalho-teste", metavar="ARQUIVO", help=argparse.SUPPRESS)   # testes: cabeçalho com chave descartável
    args = ap.parse_args()
    if args.cabecalho_teste:
        _, ec = _ec()
        with open(args.cabecalho_teste, "w", encoding="utf-8") as f:
            f.write(cabecalho_teste(ec.generate_private_key(ec.SECP256R1())))
        return
    if args.publicar_teste:
        publicar_teste(args.publicar_teste, args.versao, args.percentual)
        return
    if args.verificar_agora:
        verificar_agora(args.verificar_agora)
        return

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

    env = env_do_site(segredos, chave_teste(), args.tarifa)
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
