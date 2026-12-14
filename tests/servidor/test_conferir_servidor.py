"""tools/conferir_servidor.py contra o aplicativo de verdade servido por HTTPS (autoridade criada no teste)."""
import datetime
import http.server
import os
import socket
import ssl
import sys
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import conferir_servidor  # noqa: E402


def _nome(texto):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, texto)])


@pytest.fixture(scope="module")
def certificados(tmp_path_factory):
    pasta = tmp_path_factory.mktemp("certs")
    agora = datetime.datetime.now(datetime.timezone.utc)
    ca_chave = ec.generate_private_key(ec.SECP256R1())
    ca = (x509.CertificateBuilder().subject_name(_nome("CA do teste")).issuer_name(_nome("CA do teste"))
          .public_key(ca_chave.public_key()).serial_number(1).not_valid_before(agora - datetime.timedelta(days=1))
          .not_valid_after(agora + datetime.timedelta(days=30))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_chave.public_key()), critical=False)
          .sign(ca_chave, hashes.SHA256()))
    chave = ec.generate_private_key(ec.SECP256R1())
    folha = (x509.CertificateBuilder().subject_name(_nome("localhost")).issuer_name(ca.subject)
             .public_key(chave.public_key()).serial_number(2).not_valid_before(agora - datetime.timedelta(days=1))
             .not_valid_after(agora + datetime.timedelta(days=60))
             .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
             .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_chave.public_key()), critical=False)
             .sign(ca_chave, hashes.SHA256()))
    caminhos = {n: str(pasta / f"{n}.pem") for n in ("ca", "cert", "chave")}
    open(caminhos["ca"], "wb").write(ca.public_bytes(serialization.Encoding.PEM))
    open(caminhos["cert"], "wb").write(folha.public_bytes(serialization.Encoding.PEM))
    open(caminhos["chave"], "wb").write(chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                              serialization.NoEncryption()))
    return caminhos


def _porta():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _ctx_servidor(certificados):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certificados["cert"], certificados["chave"])
    return ctx


@pytest.fixture
def no_ar(certificados, ambiente, relogio):
    """O aplicativo (com HTTPS e cookie seguro), um redirecionador na "porta 80" e um broker que recusa sem senha."""
    from werkzeug.serving import make_server
    from meterwatt import config
    from meterwatt.mensageiro import MensageiroMemoria
    from meterwatt.plataforma import Plataforma
    from meterwatt.web import criar_app
    portas = {"https": _porta(), "http": _porta(), "mqtt": _porta()}
    p = Plataforma(config.carregar({**ambiente, "MW_COOKIE_SEGURO": "1", "MW_EMAIL_SEGURANCA": "seg@exemplo.com.br",
                                    "MW_URL_PUBLICA": f"https://localhost:{portas['https']}"}), MensageiroMemoria(), relogio=relogio)
    site = make_server("127.0.0.1", portas["https"], criar_app(p), threaded=True, ssl_context=_ctx_servidor(certificados))

    class Redireciona(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(308)
            self.send_header("Location", f"https://localhost:{portas['https']}{self.path}")
            self.end_headers()

        def log_message(self, *a):
            pass
    redirecionador = http.server.ThreadingHTTPServer(("127.0.0.1", portas["http"]), Redireciona)
    broker = socket.socket()
    broker.bind(("127.0.0.1", portas["mqtt"]))
    broker.listen()
    ctx_broker = _ctx_servidor(certificados)

    def atender_broker():
        while True:
            try:
                bruto, _ = broker.accept()
            except OSError:
                return
            try:
                with ctx_broker.wrap_socket(bruto, server_side=True) as tls:
                    tls.recv(100)
                    tls.sendall(b"\x20\x02\x00\x05")        # CONNACK: não autorizado
            except OSError:
                pass
    for alvo in (site.serve_forever, redirecionador.serve_forever, atender_broker):
        threading.Thread(target=alvo, daemon=True).start()
    yield portas
    site.shutdown()
    redirecionador.shutdown()
    broker.close()
    p.fechar_conexao_da_thread()


def argumentos(portas, certificados, *extra):
    return ["localhost", "--porta-https", str(portas["https"]), "--porta-http", str(portas["http"]),
            "--porta-mqtt", str(portas["mqtt"]), "--ca", certificados["ca"], "--sem-portas", *extra]


def test_servidor_certo_passa(no_ar, certificados, capsys, monkeypatch):
    registros = {"exemplo.com.br": ["v=spf1 include:_spf.provedor.example ~all"],
                 "_dmarc.exemplo.com.br": ["v=DMARC1; p=quarantine; rua=mailto:dmarc@exemplo.com.br"],
                 "mw._domainkey.exemplo.com.br": ["v=DKIM1; k=rsa; p=MIIBIjAN"]}
    monkeypatch.setattr(conferir_servidor, "doh_txt", lambda nome, doh: registros.get(nome, []))
    codigo = conferir_servidor.main(argumentos(no_ar, certificados, "--remetente", "exemplo.com.br", "--dkim-seletor", "mw"))
    saida = capsys.readouterr().out
    assert codigo == 0, saida
    for linha in ("Certificado HTTPS válido", "CSP com Trusted Types", "HSTS de pelo menos 6 meses",
                  "Nome de site estranho recusado", "Broker recusa entrar sem senha", "DKIM (seletor mw)", "0 falha(s)"):
        assert linha in saida, linha
    # 1883 "fechada" vale porque nada escuta nela nesta máquina de teste
    assert "FALHA" not in saida


def test_autoridade_desconhecida_falha(no_ar, certificados, capsys):
    codigo = conferir_servidor.main(argumentos(no_ar, certificados)[:-3] + ["--sem-portas"])     # sem --ca
    saida = capsys.readouterr().out
    assert codigo == 1 and "FALHA  Certificado HTTPS válido para o domínio" in saida


def test_site_sem_cabecalhos_falha(certificados, capsys):
    portas = {"https": _porta(), "http": _porta(), "mqtt": _porta()}

    class Pelado(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Server", "Apache/2.4.1")
            self.end_headers()
            self.wfile.write(b"oi")

        def log_message(self, *a):
            pass
    servidor = http.server.ThreadingHTTPServer(("127.0.0.1", portas["https"]), Pelado)
    servidor.socket = _ctx_servidor(certificados).wrap_socket(servidor.socket, server_side=True)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    codigo = conferir_servidor.main(argumentos(portas, certificados))
    saida = capsys.readouterr().out
    servidor.shutdown()
    assert codigo == 1
    for linha in ("FALHA  HSTS", "FALHA  CSP com Trusted Types", "FALHA  Nome de site estranho recusado",
                  "AVISO  Servidor não conta a versão", "FALHA  Porta"):
        assert linha in saida, linha


def test_email_mal_configurado(monkeypatch):
    rel = conferir_servidor.Relatorio()
    registros = {"x.com.br": ["v=spf1 +all", "outra coisa"], "_dmarc.x.com.br": ["v=DMARC1; p=none"]}
    monkeypatch.setattr(conferir_servidor, "doh_txt", lambda nome, doh: registros.get(nome, []))
    conferir_servidor.conferir_email(rel, "x.com.br", "s1", "doh")
    resultado = {t: s for s, t, _ in rel.itens}
    assert resultado["SPF não aceita qualquer servidor (+all)"] == "falha"
    assert resultado["DMARC só observa (p=none)"] == "aviso"
    assert resultado["DKIM (seletor s1)"] == "falha"
