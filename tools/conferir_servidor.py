"""Confere, de fora, um servidor do MeterWatt que acabou de subir (ou a qualquer momento).

Rode de qualquer computador (não precisa ser o servidor):

    python tools/conferir_servidor.py painel.meterwatt.com.br
    python tools/conferir_servidor.py painel.meterwatt.com.br --remetente meterwatt.com.br --dkim-seletor brevo

O que confere:
- DNS do domínio; HTTP (porta 80) mandando para HTTPS.
- HTTPS: certificado válido para o domínio, dias até vencer, TLS 1.2 ou mais novo.
- Cabeçalhos de segurança (HSTS, CSP com Trusted Types, X-Frame-Options, nosniff, Referrer-Policy, COOP/COEP/CORP).
- O site responde (/api/publico/saude), o security.txt existe e um nome de site estranho é recusado (DNS rebinding).
- Medidores: a 1883 (sem criptografia) fechada; a 8883 com TLS e certificado válido; o broker recusa entrar sem senha.
- Portas que não deviam estar abertas (banco, painéis, a 8000 do aplicativo direto).
- E-mail do remetente: SPF, DMARC e (com --dkim-seletor) DKIM, por DNS sobre HTTPS (sem instalar nada).

Só usa a biblioteca padrão. Não manda senha nenhuma e não cria conta. Termina com código 1 se algo FALHOU.
"""
import argparse
import datetime
import http.client
import json
import socket
import ssl
import sys
import urllib.parse
import urllib.request

PORTAS_QUE_DEVIAM_ESTAR_FECHADAS = {1883: "MQTT sem criptografia", 8000: "aplicativo direto, sem o Caddy",
                                    3306: "MySQL", 5432: "PostgreSQL", 6379: "Redis", 9000: "painel/armazenamento",
                                    2375: "Docker sem TLS", 9001: "painel do broker"}


class Relatorio:
    def __init__(self):
        self.itens = []

    def anotar(self, situacao, titulo, detalhe=""):
        self.itens.append((situacao, titulo, detalhe))
        marca = {"ok": "ok   ", "aviso": "AVISO", "falha": "FALHA"}[situacao]
        print(f"{marca}  {titulo}" + (f"  ({detalhe})" if detalhe else ""), flush=True)

    def ok(self, t, d=""):
        self.anotar("ok", t, d)

    def aviso(self, t, d=""):
        self.anotar("aviso", t, d)

    def falha(self, t, d=""):
        self.anotar("falha", t, d)

    def conferir(self, condicao, titulo, detalhe="", grave=True):
        (self.ok if condicao else self.falha if grave else self.aviso)(titulo, detalhe)
        return condicao


def contexto_tls(ca=None):
    ctx = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def pedir_https(host, porta, caminho, ctx, cabecalho_host=None, metodo="GET", tempo=15):
    conexao = http.client.HTTPSConnection(host, porta, context=ctx, timeout=tempo)
    try:
        conexao.request(metodo, caminho, headers={"Host": cabecalho_host or (host if porta == 443 else f"{host}:{porta}"),
                                                  "User-Agent": "conferir-servidor-meterwatt"})
        r = conexao.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read(200_000)
    finally:
        conexao.close()


def porta_aberta(host, porta, tempo=3):
    try:
        socket.create_connection((host, porta), timeout=tempo).close()
        return True
    except OSError:
        return False


def doh_txt(nome, servidor):
    url = f"{servidor}?{urllib.parse.urlencode({'name': nome, 'type': 'TXT'})}"
    pedido = urllib.request.Request(url, headers={"Accept": "application/dns-json"})
    with urllib.request.urlopen(pedido, timeout=10) as r:
        dados = json.loads(r.read())
    return ["".join(parte.strip('"') for parte in a["data"].split('" "')) for a in dados.get("Answer", []) if a.get("type") == 16]


def conferir_dns(rel, dominio):
    try:
        enderecos = sorted({i[4][0] for i in socket.getaddrinfo(dominio, 443, proto=socket.IPPROTO_TCP)})
        rel.ok("DNS do domínio", ", ".join(enderecos))
        return True
    except socket.gaierror as e:
        rel.falha("DNS do domínio", f"não resolve: {e}")
        return False


def conferir_http(rel, dominio, porta_http):
    try:
        conexao = http.client.HTTPConnection(dominio, porta_http, timeout=10)
        conexao.request("GET", "/", headers={"Host": dominio})
        r = conexao.getresponse()
        destino = r.getheader("Location") or ""
        rel.conferir(r.status in (301, 302, 307, 308) and destino.startswith("https://"),
                     "HTTP (porta 80) manda para HTTPS", f"{r.status} -> {destino[:60]}")
    except OSError as e:
        rel.aviso("HTTP (porta 80) manda para HTTPS", f"não respondeu: {e}. O Caddy precisa da 80 para renovar o certificado")


def conferir_https(rel, dominio, porta, ctx, dias_minimos):
    try:
        with socket.create_connection((dominio, porta), timeout=10) as bruto, ctx.wrap_socket(bruto, server_hostname=dominio) as tls:
            cert, versao = tls.getpeercert(), tls.version()
    except ssl.SSLCertVerificationError as e:
        rel.falha("Certificado HTTPS válido para o domínio", e.verify_message or str(e))
        return False
    except OSError as e:
        rel.falha("HTTPS responde", str(e))
        return False
    vence = datetime.datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=datetime.timezone.utc)
    dias = (vence - datetime.datetime.now(datetime.timezone.utc)).days
    emissor = dict(x[0] for x in cert.get("issuer", ())).get("organizationName", "?")
    rel.ok("Certificado HTTPS válido para o domínio", f"emitido por {emissor}")
    rel.conferir(dias >= dias_minimos, "Certificado longe de vencer", f"vence em {dias} dias", grave=dias < 3)
    rel.conferir(versao in ("TLSv1.2", "TLSv1.3"), "TLS 1.2 ou mais novo", versao)
    return True


def conferir_cabecalhos(rel, dominio, porta, ctx):
    status, h, corpo = pedir_https(dominio, porta, "/", ctx)
    rel.conferir(status == 200, "Página inicial abre", str(status))
    hsts = h.get("strict-transport-security", "")
    rel.conferir("max-age=" in hsts and int(hsts.split("max-age=")[1].split(";")[0] or 0) >= 15552000,
                 "HSTS de pelo menos 6 meses", hsts or "ausente")
    csp = h.get("content-security-policy", "")
    rel.conferir("script-src 'self'" in csp and "unsafe-inline" not in csp.split("script-src")[1].split(";")[0],
                 "CSP sem script de fora nem inline", csp[:70] or "ausente")
    rel.conferir("require-trusted-types-for 'script'" in csp, "CSP com Trusted Types")
    rel.conferir("frame-ancestors 'none'" in csp or h.get("x-frame-options", "").upper() == "DENY", "Não abre dentro de outro site")
    esperados = {"x-content-type-options": "nosniff", "referrer-policy": "no-referrer", "cross-origin-opener-policy": "same-origin",
                 "cross-origin-embedder-policy": "require-corp", "cross-origin-resource-policy": "same-origin"}
    faltando = [f"{k}: {h.get(k, 'ausente')}" for k, v in esperados.items() if h.get(k, "").lower() != v]
    rel.conferir(not faltando, "Demais cabeçalhos de segurança", "; ".join(faltando))
    rel.conferir("server" not in h or not any(ch.isdigit() for ch in h["server"]), "Servidor não conta a versão", h.get("server", ""),
                 grave=False)
    status, _, corpo = pedir_https(dominio, porta, "/api/publico/saude", ctx)
    rel.conferir(status == 200, "Aplicativo responde (/api/publico/saude)", f"{status} {corpo[:60].decode('utf-8', 'replace')}")
    status, _, corpo = pedir_https(dominio, porta, "/.well-known/security.txt", ctx)
    rel.conferir(status == 200 and b"Contact:" in corpo, "security.txt publicado", str(status), grave=False)
    try:
        status, _, _ = pedir_https(dominio, porta, "/api/publico/saude", ctx, cabecalho_host="site-estranho.example")
        rel.conferir(status in (400, 404, 421), "Nome de site estranho recusado (DNS rebinding)", str(status))
    except OSError as e:
        rel.ok("Nome de site estranho recusado (DNS rebinding)", f"conexão recusada: {e}")


def conferir_mqtt(rel, dominio, porta_tls, ctx):
    rel.conferir(not porta_aberta(dominio, 1883), "Porta 1883 (MQTT sem criptografia) fechada")
    try:
        with socket.create_connection((dominio, porta_tls), timeout=10) as bruto, ctx.wrap_socket(bruto, server_hostname=dominio) as tls:
            rel.ok(f"Porta {porta_tls} (medidores) com TLS e certificado válido", tls.version())
            # CONNECT do MQTT 3.1.1 sem usuário nem senha: o broker tem que recusar (CONNACK com código 4 ou 5).
            cliente = b"conferir-servidor"
            variavel = b"\x00\x04MQTT\x04\x02\x00\x1e" + len(cliente).to_bytes(2, "big") + cliente
            tls.sendall(b"\x10" + bytes([len(variavel)]) + variavel)
            tls.settimeout(10)
            resposta = tls.recv(4)
        if len(resposta) >= 4 and resposta[0] == 0x20:
            rel.conferir(resposta[3] in (4, 5), "Broker recusa entrar sem senha", f"CONNACK {resposta[3]}")
        else:
            rel.ok("Broker recusa entrar sem senha", "fechou a conexão")
    except ssl.SSLCertVerificationError as e:
        rel.falha(f"Porta {porta_tls} (medidores) com TLS e certificado válido", e.verify_message or str(e))
    except OSError as e:
        rel.falha(f"Porta {porta_tls} (medidores) responde", str(e))


def conferir_portas(rel, dominio):
    abertas = [f"{p} ({nome})" for p, nome in PORTAS_QUE_DEVIAM_ESTAR_FECHADAS.items() if p != 1883 and porta_aberta(dominio, p, 2)]
    rel.conferir(not abertas, "Nenhuma porta interna aberta para fora", ", ".join(abertas))


def conferir_email(rel, remetente, seletor, doh):
    try:
        spf = [t for t in doh_txt(remetente, doh) if t.lower().startswith("v=spf1")]
        rel.conferir(len(spf) == 1, "SPF do domínio do remetente", spf[0][:70] if len(spf) == 1 else f"{len(spf)} registros v=spf1")
        if spf:
            rel.conferir(not spf[0].rstrip().endswith("+all"), "SPF não aceita qualquer servidor (+all)", spf[0][-12:])
        dmarc = [t for t in doh_txt(f"_dmarc.{remetente}", doh) if t.lower().startswith("v=dmarc1")]
        rel.conferir(bool(dmarc), "DMARC publicado", dmarc[0][:70] if dmarc else "ausente")
        if dmarc and "p=none" in dmarc[0].replace(" ", "").lower():
            rel.aviso("DMARC só observa (p=none)", "depois de umas semanas sem problema, passe para p=quarantine")
        if seletor:
            dkim = [t for t in doh_txt(f"{seletor}._domainkey.{remetente}", doh) if "p=" in t]
            rel.conferir(bool(dkim), f"DKIM (seletor {seletor})", "publicado" if dkim else "ausente")
        else:
            rel.aviso("DKIM não conferido", "passe --dkim-seletor (o provedor de e-mail diz qual é)")
    except (OSError, ValueError) as e:
        rel.aviso("Registros de e-mail", f"não deu para consultar o DNS sobre HTTPS: {e}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Confere de fora um servidor do MeterWatt no ar.")
    ap.add_argument("dominio", help="o domínio do site, como painel.meterwatt.com.br")
    ap.add_argument("--remetente", help="domínio do e-mail remetente (MW_REMETENTE), para SPF/DMARC/DKIM")
    ap.add_argument("--dkim-seletor", help="seletor DKIM do provedor de e-mail")
    ap.add_argument("--porta-https", type=int, default=443)
    ap.add_argument("--porta-http", type=int, default=80)
    ap.add_argument("--porta-mqtt", type=int, default=8883)
    ap.add_argument("--ca", help="autoridade certificadora extra (só para testes)")
    ap.add_argument("--dias-certificado", type=int, default=20, help="avisa se o certificado vence antes disso")
    ap.add_argument("--doh", default="https://cloudflare-dns.com/dns-query", help="servidor de DNS sobre HTTPS")
    ap.add_argument("--sem-portas", action="store_true", help="não procura portas internas abertas")
    args = ap.parse_args(argv)
    dominio = args.dominio.removeprefix("https://").removeprefix("http://").split("/")[0].split(":")[0]
    rel = Relatorio()
    ctx = contexto_tls(args.ca)
    print(f"Conferindo {dominio}\n")
    if conferir_dns(rel, dominio):
        conferir_http(rel, dominio, args.porta_http)
        if conferir_https(rel, dominio, args.porta_https, ctx, args.dias_certificado):
            try:
                conferir_cabecalhos(rel, dominio, args.porta_https, ctx)
            except OSError as e:
                rel.falha("Site responde pelo HTTPS", str(e))
        conferir_mqtt(rel, dominio, args.porta_mqtt, ctx)
        if not args.sem_portas:
            conferir_portas(rel, dominio)
    if args.remetente:
        conferir_email(rel, args.remetente, args.dkim_seletor, args.doh)
    else:
        rel.aviso("E-mail não conferido", "passe --remetente com o domínio do e-mail que o site manda")
    falhas = sum(1 for s, _, _ in rel.itens if s == "falha")
    avisos = sum(1 for s, _, _ in rel.itens if s == "aviso")
    print(f"\n{len(rel.itens) - falhas - avisos} ok, {avisos} aviso(s), {falhas} falha(s).")
    if falhas == 0:
        print("Lembrete: a cópia de segurança fora do servidor se confere NO servidor: "
              "docker compose exec app python -m meterwatt --conferir-externo")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
