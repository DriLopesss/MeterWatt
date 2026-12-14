"""Servidor web: a API JSON e a página do aplicativo.

Defesas de cada pedido:
- sessão num cookie HttpOnly + SameSite=Strict (prefixo __Host- quando há HTTPS);
- token CSRF obrigatório no cabeçalho X-CSRF-Token em tudo que altera dados;
- pedidos que alteram dados precisam ser JSON e vir da própria origem
  (cabeçalhos Origin e Sec-Fetch-Site);
- corpo de no máximo 64 KB;
- cabeçalhos de segurança (CSP sem nada de fora, HSTS, sem enquadramento, etc.);
- erros sempre em JSON, sem detalhes internos.
"""
import functools
import hmac
import ipaddress
import json
import logging
import mimetypes
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from flask import Flask, Response, g, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from . import VERSAO
from .documentos import Documentos
from .erros import ErroDeNegocio
from .instalavel import ServiceWorker, assetlinks
from .privacidade import FINALIDADES, VERSAO_PRIVACIDADE, VERSAO_TERMOS
from .seguranca import chave_de_rede

PASTA_ESTATICA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "estatico")
METODOS_QUE_ALTERAM = {"POST", "PUT", "PATCH", "DELETE"}
# O que quem recebeu acesso a uma casa pode ler dela (cabeçalho X-MW-Casa). Fora daqui, nada.
ROTAS_COMPARTILHADAS = (r"/api/medidores", r"/api/medidores/[A-Za-z0-9_-]+/historico", r"/api/meta", r"/api/fantasma",
                        r"/api/consumo/dias", r"/api/consumo/horas", r"/api/agora/partes", r"/api/relatorios",
                        r"/api/relatorios/\d{4}-\d{2}")
log = logging.getLogger("meterwatt.web")
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("image/webp", ".webp")

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
       "connect-src 'self'; worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'; "
       # Trusted Types: o navegador recusa texto solto em innerHTML, eval, src de <script> e afins. Só a política
       # "meterwatt" (app.js) cria endereços de script, e só os de uma lista fixa.
       "require-trusted-types-for 'script'; trusted-types meterwatt; "
       "report-uri /api/csp; report-to csp")
# Relatórios de violação da CSP: quantos registrar por minuto, por rede (o resto é descartado sem registrar).
RELATORIOS_CSP_POR_MINUTO = 20


def _limpo(texto, tamanho=200):
    texto = str(texto or "")
    return re.sub(r"[^\x20-\x7e]", "?", texto.split("?", 1)[0])[:tamanho]


def _ler_relatorios_csp(bruto):
    """Os dois formatos: report-uri ({"csp-report": {...}}) e Reporting API ([{"type": "csp-violation", "body": {...}}])."""
    try:
        dados = json.loads(bruto.decode("utf-8", "replace"))
    except ValueError:
        return []
    itens = []
    if isinstance(dados, dict) and isinstance(dados.get("csp-report"), dict):
        r = dados["csp-report"]
        itens.append((r.get("violated-directive") or r.get("effective-directive"), r.get("blocked-uri"), r.get("document-uri")))
    elif isinstance(dados, list):
        for item in dados[:10]:
            corpo = item.get("body") if isinstance(item, dict) else None
            if isinstance(corpo, dict):
                itens.append((corpo.get("effectiveDirective"), corpo.get("blockedURL"), corpo.get("documentURL")))
    return [f"diretiva={_limpo(d, 60)} bloqueado={_limpo(b)} pagina={_limpo(p)}" for d, b, p in itens]


def criar_app(plataforma):
    cfg = plataforma.cfg
    app = Flask(__name__, static_folder=PASTA_ESTATICA, static_url_path="/estatico")
    app.config.update(MAX_CONTENT_LENGTH=64 * 1024, JSON_SORT_KEYS=False)
    app.json.ensure_ascii = False
    app.plataforma = plataforma
    if cfg.confiar_proxy:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    nome_cookie = "__Host-mw_sessao" if cfg.cookie_seguro else "mw_sessao"
    # Marca deste navegador, para reconhecer uma entrada por um navegador novo (contas.reconhecer_aparelho).
    cookie_aparelho = "__Host-mw_aparelho" if cfg.cookie_seguro else "mw_aparelho"
    contas, medidores, privacidade = plataforma.contas, plataforma.medidores, plataforma.privacidade
    alertas, detetive, pagamentos, espera = plataforma.alertas, plataforma.detetive, plataforma.pagamentos, plataforma.espera
    notificacoes, graficos = plataforma.notificacoes, plataforma.graficos
    service_worker = ServiceWorker()
    documentos = Documentos()

    # ------------------------------------------------------------ apoio

    def ip():
        return request.remote_addr

    def agente():
        return request.headers.get("User-Agent", "")

    def corpo():
        dados = request.get_json(silent=True)
        return dados if isinstance(dados, dict) else {}

    def gravar_cookie(resposta, token, etapa):
        idade = 5 * 60 if etapa == "aguardando_2fa" else cfg.sessao_maxima_dias * 86400
        resposta.set_cookie(nome_cookie, token, max_age=idade, path="/", secure=cfg.cookie_seguro,
                            httponly=True, samesite="Strict")
        return resposta

    def gravar_aparelho(resposta, valor):
        if valor:
            resposta.set_cookie(cookie_aparelho, valor, max_age=400 * 86400, path="/", secure=cfg.cookie_seguro,
                                httponly=True, samesite="Strict")
        return resposta

    def apagar_cookie(resposta):
        resposta.delete_cookie(nome_cookie, path="/", secure=cfg.cookie_seguro, httponly=True, samesite="Strict")
        return resposta

    def ok(dados=None, status=200):
        return jsonify(dados if dados is not None else {"ok": True}), status

    def limite_de_formularios():
        agora = plataforma.agora()
        espera = plataforma.limite_formularios_ip.esgotado(chave_de_rede(ip()), agora)
        if espera:
            raise ErroDeNegocio("Muitos pedidos deste endereço. Tente de novo mais tarde.", 429, "muitas_tentativas")
        plataforma.limite_formularios_ip.registrar(chave_de_rede(ip()), agora)

    def limite_de_links():
        agora = plataforma.agora()
        if plataforma.limite_links_ip.esgotado(chave_de_rede(ip()), agora):
            raise ErroDeNegocio("Muitos links abertos a partir deste endereço. Tente de novo em alguns minutos.", 429,
                                "muitas_tentativas")
        plataforma.limite_links_ip.registrar(chave_de_rede(ip()), agora)

    def exige_sessao(etapa="completa", liberado_sem_2fa=False):
        """Protege a rota. `etapa` diz em que ponto da entrada a sessão precisa estar."""
        def decorador(funcao):
            @functools.wraps(funcao)
            def envolvida(*args, **kwargs):
                sessao = contas.sessao_atual(request.cookies.get(nome_cookie))
                if not sessao:
                    raise ErroDeNegocio("Entre na sua conta para continuar.", 401, "sem_sessao")
                if sessao["etapa"] != etapa:
                    # Não apaga o cookie: quem está no meio da entrada continua de onde parou.
                    raise ErroDeNegocio("Conclua a entrada na sua conta para continuar.", 401, "etapa_" + sessao["etapa"])
                if request.method in METODOS_QUE_ALTERAM:
                    enviado = request.headers.get("X-CSRF-Token", "")
                    if not enviado or not hmac.compare_digest(enviado.encode("utf-8", "replace"), sessao["csrf"].encode()):
                        raise ErroDeNegocio("A página ficou desatualizada. Recarregue e tente de novo.", 403, "csrf")
                if (cfg.exigir_2fa and etapa == "completa" and not liberado_sem_2fa and not sessao["totp_ativado_em"]
                        and sessao.get("metodo") != "passkey"):      # a chave de acesso já vale como duas etapas
                    raise ErroDeNegocio("Ative a verificação em duas etapas para usar o painel.", 403, "2fa_obrigatorio")
                casa = request.headers.get("X-MW-Casa")
                if casa:
                    # Vendo a casa que alguém compartilhou: só leitura e só o painel e o relatório.
                    if request.method != "GET" or not any(re.fullmatch(r, request.path) for r in ROTAS_COMPARTILHADAS):
                        raise ErroDeNegocio("Na casa compartilhada, dá só para ver o painel e o relatório.", 403, "so_leitura")
                    sessao = plataforma.compartilhar.sessao_da_casa(sessao, int(casa) if re.fullmatch(r"[0-9]{1,12}", casa) else None)
                g.sessao = sessao
                return funcao(*args, **kwargs)
            return envolvida
        return decorador

    # ------------------------------------------------------------ filtros de todo pedido

    # Contra DNS rebinding: um site de fora faz o próprio nome apontar para este servidor (o da bancada, na rede de
    # casa) e lê as respostas como se fosse daqui. O navegador manda o nome dele no Host: só aceitamos o nome do
    # MeterWatt, localhost e endereços IP (um IP não tem como ser "religado" para outro dono).
    nomes_aceitos = {urlparse(cfg.url_publica).hostname, "localhost", *cfg.hosts_permitidos}

    def host_aceito(host):
        nome = (host or "").strip().lower()
        if nome.startswith("["):
            nome = nome[1:nome.find("]")] if "]" in nome else ""
        elif nome.count(":") == 1:
            nome = nome.split(":", 1)[0]
        nome = nome.rstrip(".")
        if nome in nomes_aceitos or nome.endswith(".localhost"):
            return True
        try:
            ipaddress.ip_address(nome)
            return True
        except ValueError:
            return False

    @app.before_request
    def conferir_host():
        if not host_aceito(request.host):
            log.warning("Pedido recusado: Host desconhecido %r", (request.host or "")[:80])
            plataforma.vigia.notar("host")
            return Response("Endereço desconhecido para este servidor.", status=421, mimetype="text/plain")
        return None

    @app.before_request
    def conferir_origem():
        if request.method not in METODOS_QUE_ALTERAM:
            return None
        if request.path == "/api/csp":
            return None      # o próprio navegador manda, num formato que não é application/json
        site = request.headers.get("Sec-Fetch-Site")
        if site and site not in ("same-origin", "none"):
            raise ErroDeNegocio("Pedido de outro site recusado.", 403, "origem")
        origem = request.headers.get("Origin")
        permitidas = {cfg.origem_publica, request.host_url.rstrip("/")}
        if origem and origem not in permitidas:
            raise ErroDeNegocio("Pedido de outro site recusado.", 403, "origem")
        if request.path.startswith("/api/") and not request.is_json:
            raise ErroDeNegocio("Envie os dados em JSON.", 415, "formato")
        return None

    @app.after_request
    def cabecalhos(resposta):
        h = resposta.headers
        h["Content-Security-Policy"] = CSP
        h["X-Content-Type-Options"] = "nosniff"
        h["Referrer-Policy"] = "no-referrer"
        h["X-Frame-Options"] = "DENY"
        h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()"
        h["Cross-Origin-Opener-Policy"] = "same-origin"
        h["Cross-Origin-Resource-Policy"] = "same-origin"
        h["Cross-Origin-Embedder-Policy"] = "require-corp"
        h["Origin-Agent-Cluster"] = "?1"
        h["X-Permitted-Cross-Domain-Policies"] = "none"
        h["Reporting-Endpoints"] = 'csp="/api/csp"'
        if cfg.cookie_seguro:
            h["Content-Security-Policy"] = CSP + "; upgrade-insecure-requests"
            h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.path.startswith("/api/") or request.path == "/":
            h["Cache-Control"] = "no-store"
        return resposta

    @app.teardown_appcontext
    def fechar(_erro):
        plataforma.fechar_conexao_da_thread()

    @app.errorhandler(ErroDeNegocio)
    def erro_de_negocio(erro):
        resposta = jsonify({"erro": erro.mensagem, "codigo": erro.codigo})
        resposta.status_code = erro.status
        if erro.codigo == "sem_sessao":
            apagar_cookie(resposta)
        return resposta

    @app.errorhandler(HTTPException)
    def erro_http(erro):
        if request.path.startswith("/api/"):
            mensagens = {404: "Não encontrado.", 405: "Método não permitido.", 413: "Pedido grande demais."}
            return jsonify({"erro": mensagens.get(erro.code, "Pedido inválido."), "codigo": None}), erro.code
        if erro.code == 404:
            # A própria página mostra a tela de erro.
            return send_from_directory(PASTA_ESTATICA, "index.html"), 404
        return erro

    @app.errorhandler(Exception)
    def erro_inesperado(erro):
        log.exception("Erro inesperado em %s %s", request.method, request.path)
        return jsonify({"erro": "Algo deu errado do nosso lado. Tente de novo em instantes.", "codigo": "interno"}), 500

    # ------------------------------------------------------------ página

    @app.get("/")
    def pagina():
        return send_from_directory(PASTA_ESTATICA, "index.html")

    # ------------------------------------------------------------ app instalável (veja instalavel.py)

    @app.get("/sw.js")
    def sw():
        # Fica na raiz para cuidar do site inteiro. "no-cache": o navegador sempre confere se mudou.
        resposta = Response(service_worker.script(), mimetype="text/javascript")
        resposta.headers["Cache-Control"] = "no-cache"
        return resposta

    @app.get("/manifest.webmanifest")
    def manifesto():
        resposta = send_from_directory(PASTA_ESTATICA, "manifest.webmanifest", mimetype="application/manifest+json")
        resposta.headers["Cache-Control"] = "no-cache"
        return resposta

    # ------------------------------------------------------------ páginas soltas (a Play Store pede links que
    # abram sem o app e sem login: política de privacidade e como excluir a conta)

    @app.get("/politica-de-privacidade")
    @app.get("/termos-de-uso")
    @app.get("/excluir-conta")
    def documento_solto():
        valores = {**privacidade.regras_de_retencao(), **privacidade.contato(),
                   "termos_versao": VERSAO_TERMOS, "privacidade_versao": VERSAO_PRIVACIDADE}
        resposta = Response(documentos.pagina(request.path.strip("/"), valores), mimetype="text/html")
        resposta.headers["Cache-Control"] = "no-cache"
        return resposta

    @app.get("/.well-known/assetlinks.json")
    def assetlinks_android():
        if not cfg.android_pacote:
            return Response("Sem app Android configurado (MW_ANDROID_PACOTE).", status=404, mimetype="text/plain")
        return jsonify(assetlinks(cfg.android_pacote, cfg.android_sha256))

    @app.get("/.well-known/security.txt")
    def security_txt():
        """RFC 9116: onde avisar de uma falha de segurança. Sem e-mail configurado, não existe."""
        if not cfg.email_seguranca:
            return Response("Sem contato de segurança configurado (MW_EMAIL_SEGURANCA).", status=404, mimetype="text/plain")
        expira = datetime.fromtimestamp(plataforma.agora() + 180 * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        texto = (f"Contact: mailto:{cfg.email_seguranca}\n"
                 f"Expires: {expira}\n"
                 "Preferred-Languages: pt, en\n"
                 f"Canonical: {cfg.url_publica}/.well-known/security.txt\n"
                 "Policy: https://github.com/DriLopesss/MeterWatt/blob/main/SECURITY.md\n")
        return Response(texto, mimetype="text/plain")

    # ------------------------------------------------------------ firmware pela internet (firmware.py)
    # Só para medidores pareados, com o id e a senha própria (HTTP Basic). Nada de sessão nem de cookie.

    def medidor_autenticado():
        mid = plataforma.firmware.autenticar(request.headers.get("Authorization"), ip())
        if not mid:
            return None, Response("Entre com o id e a senha própria do medidor.", status=401, mimetype="text/plain",
                                  headers={"WWW-Authenticate": 'Basic realm="medidor"'})
        return mid, None

    @app.get("/api/firmware/novidade")
    def firmware_novidade():
        mid, recusa = medidor_autenticado()
        if recusa:
            return recusa
        texto = plataforma.firmware.novidade(mid, request.args.get("fw", "")[:16])
        if not texto:
            return Response(status=204)
        return Response(texto, mimetype="text/plain")

    @app.get("/api/firmware/arquivo/<versao>")
    def firmware_arquivo(versao):
        mid, recusa = medidor_autenticado()
        if recusa:
            return recusa
        caminho = plataforma.firmware.arquivo(mid, versao)
        if not caminho:
            return Response("Versão não disponível para este medidor.", status=404, mimetype="text/plain")
        log.info("Firmware %s entregue para %s", versao, mid)
        return send_file(caminho, mimetype="application/octet-stream", conditional=False, max_age=0)

    # ------------------------------------------------------------ relatórios de violação da CSP

    relatorios_csp = {}

    @app.post("/api/erros-app")
    def erros_do_app():
        """Erros de JavaScript do app (erros_app.py). Sem sessão de propósito: o app manda sem cookie."""
        dados = request.get_json(silent=True) if (request.content_length or 0) <= 4096 else None
        plataforma.erros_app.registrar(dados, chave_de_rede(ip()), request.headers.get("User-Agent"))
        return Response(status=204)

    @app.post("/api/csp")
    def relatorio_csp():
        """Onde o navegador avisa que a CSP bloqueou algo (um script injetado, por exemplo). Só vai para o registro
        do servidor, resumido: diretiva, o que foi bloqueado (sem a parte depois do "?") e a página. Nada da conta."""
        minuto = int(plataforma.agora() // 60)
        chave = (chave_de_rede(ip()), minuto)
        if len(relatorios_csp) > 5000:
            relatorios_csp.clear()
        relatorios_csp[chave] = relatorios_csp.get(chave, 0) + 1
        if relatorios_csp[chave] <= RELATORIOS_CSP_POR_MINUTO:
            for r in _ler_relatorios_csp(request.get_data(cache=False)[:16 * 1024]):
                log.warning("CSP bloqueou: %s", r)
                plataforma.vigia.notar("csp")
        return Response(status=204)

    # ------------------------------------------------------------ público

    @app.get("/api/publico/info")
    def info():
        return ok({
            "versao": VERSAO, "modo": cfg.modo, "exigir_2fa": cfg.exigir_2fa,
            "termos_versao": VERSAO_TERMOS, "privacidade_versao": VERSAO_PRIVACIDADE,
            "finalidades": {f: {k: v for k, v in i.items()} for f, i in FINALIDADES.items()},
            "retencao": privacidade.regras_de_retencao(), "contato": privacidade.contato(),
            "email_de_teste": cfg.email_modo == "arquivo",
            "plano": {"disponivel": pagamentos.provedor is not None, "preco_mensal": cfg.plano_preco,
                      "limite_gratis": cfg.limite_medidores_gratis, "limite_pago": cfg.limite_medidores_pago},
            "na_lista_de_espera": espera.total(),
        })

    @app.get("/api/publico/saude")
    def saude():
        plataforma.db().execute("SELECT 1").fetchone()
        return ok({"ok": True, "versao": VERSAO})

    # ------------------------------------------------------------ lista de espera (página inicial)

    @app.post("/api/espera")
    def espera_entrar():
        limite_de_formularios()
        d = corpo()
        espera.entrar(d.get("email"), d.get("aceite"), d.get("convite"), d.get("origem"))
        return ok({"mensagem": "Quase lá: enviamos um link para o seu e-mail. Abra para confirmar o seu lugar na fila."}, 202)

    @app.post("/api/espera/confirmar")
    def espera_confirmar():
        limite_de_links()
        return ok(espera.confirmar(corpo().get("token")))

    @app.post("/api/espera/sair")
    def espera_sair():
        limite_de_links()
        espera.sair(corpo().get("token"))
        return ok({"mensagem": "Pronto: o seu e-mail foi apagado da lista."})

    # ------------------------------------------------------------ conta

    @app.post("/api/conta/cadastro")
    def cadastro():
        limite_de_formularios()
        d = corpo()
        contas.cadastrar(d.get("nome"), d.get("email"), d.get("senha"), d.get("aceites"), ip())
        return ok({"mensagem": "Se o e-mail puder ser usado, você vai receber um link de confirmação em instantes."}, 202)

    @app.post("/api/conta/confirmar")
    def confirmar():
        limite_de_links()
        r = contas.confirmar_email(corpo().get("token"), ip())
        if r == "ja_confirmado":
            return ok({"mensagem": "Este e-mail já estava confirmado. É só entrar.", "situacao": r})
        return ok({"mensagem": "E-mail confirmado. Agora é só entrar.", "situacao": r})

    @app.post("/api/conta/reenviar")
    def reenviar():
        limite_de_formularios()
        contas.reenviar_confirmacao(corpo().get("email"), ip())
        return ok({"mensagem": "Se houver uma conta esperando confirmação, enviamos um link novo."}, 202)

    @app.post("/api/conta/entrar")
    def entrar():
        d = corpo()
        r = contas.entrar(d.get("email"), d.get("senha"), ip(), agente(), request.cookies.get(cookie_aparelho))
        resposta, _ = ok({"etapa": r["etapa"], "csrf": r["csrf"]})
        return gravar_aparelho(gravar_cookie(resposta, r["token"], r["etapa"]), r.get("aparelho"))

    @app.post("/api/conta/2fa")
    @exige_sessao(etapa="aguardando_2fa")
    def segunda_etapa():
        r = contas.verificar_2fa(g.sessao, corpo().get("codigo"), ip(), agente(), request.cookies.get(cookie_aparelho))
        resposta, _ = ok({"etapa": r["etapa"], "csrf": r["csrf"]})
        return gravar_aparelho(gravar_cookie(resposta, r["token"], r["etapa"]), r.get("aparelho"))

    @app.get("/api/conta/2fa/etapa")
    @exige_sessao(etapa="aguardando_2fa")
    def etapa_2fa():
        return ok({"etapa": "aguardando_2fa", "csrf": g.sessao["csrf"]})

    @app.post("/api/conta/sair")
    def sair():
        sessao = contas.sessao_atual(request.cookies.get(nome_cookie))
        if sessao:
            if not hmac.compare_digest(request.headers.get("X-CSRF-Token", "").encode("utf-8", "replace"), sessao["csrf"].encode()):
                raise ErroDeNegocio("A página ficou desatualizada. Recarregue e tente de novo.", 403, "csrf")
            contas.sair(sessao, ip())
        resposta, _ = ok()
        resposta.headers["Clear-Site-Data"] = '"cache"'      # nada da conta fica no cache deste navegador
        return apagar_cookie(resposta)

    @app.get("/api/conta/eu")
    @exige_sessao(liberado_sem_2fa=True)
    def eu():
        return ok(contas.eu(g.sessao))

    @app.post("/api/conta/esqueci")
    def esqueci():
        limite_de_formularios()
        contas.pedir_redefinicao(corpo().get("email"), ip())
        return ok({"mensagem": "Se houver uma conta com esse e-mail, enviamos um link para criar uma senha nova."}, 202)

    @app.post("/api/conta/redefinir/conferir")
    def redefinir_conferir():
        limite_de_links()
        contas.conferir_link_redefinicao(corpo().get("token"))
        return ok({"vale": True})

    @app.post("/api/conta/redefinir")
    def redefinir():
        limite_de_links()
        d = corpo()
        contas.redefinir_senha(d.get("token"), d.get("senha"), ip())
        resposta, _ = ok({"mensagem": "Senha nova criada. Entre com ela."})
        return apagar_cookie(resposta)

    @app.post("/api/conta/senha")
    @exige_sessao(liberado_sem_2fa=True)
    def trocar_senha():
        d = corpo()
        contas.trocar_senha(g.sessao, d.get("atual"), d.get("nova"), ip())
        return ok({"mensagem": "Senha trocada. As outras sessões foram encerradas."})

    @app.post("/api/conta/2fa/iniciar")
    @exige_sessao(liberado_sem_2fa=True)
    def iniciar_2fa():
        return ok(contas.iniciar_2fa(g.sessao))

    @app.post("/api/conta/2fa/ativar")
    @exige_sessao(liberado_sem_2fa=True)
    def ativar_2fa():
        return ok(contas.ativar_2fa(g.sessao, corpo().get("codigo"), ip()))

    @app.post("/api/conta/2fa/desativar")
    @exige_sessao()
    def desativar_2fa():
        d = corpo()
        contas.desativar_2fa(g.sessao, d.get("senha"), d.get("codigo"), ip())
        return ok({"mensagem": "Verificação em duas etapas desativada."})

    @app.post("/api/conta/2fa/codigos")
    @exige_sessao()
    def codigos_backup():
        d = corpo()
        return ok(contas.novos_codigos_backup(g.sessao, d.get("senha"), d.get("codigo"), ip()))

    # ------------------------------------------------------------ chaves de acesso (passkeys, passkeys.py)

    def origem_do_pedido():
        return request.host_url.rstrip("/")

    @app.post("/api/conta/passkey/opcoes")
    def passkey_opcoes_entrada():
        return ok(plataforma.passkeys.opcoes_de_entrada(origem_do_pedido(), ip()))

    @app.post("/api/conta/passkey/entrar")
    def passkey_entrar():
        r = contas.entrar_com_passkey(corpo(), origem_do_pedido(), ip(), agente(), request.cookies.get(cookie_aparelho))
        resposta, _ = ok({"etapa": r["etapa"], "csrf": r["csrf"]})
        return gravar_aparelho(gravar_cookie(resposta, r["token"], r["etapa"]), r.get("aparelho"))

    @app.get("/api/conta/passkeys")
    @exige_sessao(liberado_sem_2fa=True)
    def passkeys_lista():
        return ok(plataforma.passkeys.listar(g.sessao))

    @app.post("/api/conta/passkeys/opcoes")
    @exige_sessao(liberado_sem_2fa=True)
    def passkeys_opcoes():
        return ok(plataforma.passkeys.opcoes_de_cadastro(g.sessao, corpo(), origem_do_pedido(), ip()))

    @app.post("/api/conta/passkeys")
    @exige_sessao(liberado_sem_2fa=True)
    def passkeys_criar():
        return ok(plataforma.passkeys.cadastrar(g.sessao, corpo(), origem_do_pedido(), agente(), ip()), 201)

    @app.delete("/api/conta/passkeys/<int:pid>")
    @exige_sessao(liberado_sem_2fa=True)
    def passkeys_apagar(pid):
        return ok(plataforma.passkeys.apagar(g.sessao, pid, corpo(), ip()))

    @app.get("/api/conta/sessoes")
    @exige_sessao(liberado_sem_2fa=True)
    def sessoes():
        return ok({"sessoes": contas.listar_sessoes(g.sessao)})

    @app.delete("/api/conta/sessoes/<int:sessao_id>")
    @exige_sessao(liberado_sem_2fa=True)
    def encerrar_sessao(sessao_id):
        contas.encerrar_sessao(g.sessao, sessao_id, ip())
        return ok()

    @app.post("/api/conta/sessoes/encerrar-outras")
    @exige_sessao(liberado_sem_2fa=True)
    def encerrar_outras():
        return ok({"encerradas": contas.encerrar_outras(g.sessao, ip())})

    @app.put("/api/conta/preferencias")
    @exige_sessao()
    def preferencias():
        contas.preferencias(g.sessao, corpo(), ip())
        return ok()

    # ------------------------------------------------------------ medidores

    @app.get("/api/medidores")
    @exige_sessao()
    def lista_medidores():
        return ok(medidores.listar(g.sessao))

    @app.post("/api/medidores/codigo")
    @exige_sessao()
    def codigo_pareamento():
        return ok(medidores.gerar_codigo(g.sessao, ip()), 201)

    @app.post("/api/medidores/codigo/situacao")
    @exige_sessao()
    def situacao_do_codigo():
        return ok(medidores.situacao_do_codigo(g.sessao, corpo().get("codigo")))

    @app.patch("/api/medidores/<mid>")
    @exige_sessao()
    def alterar_medidor(mid):
        medidores.alterar(g.sessao, mid, corpo(), ip())
        return ok()

    @app.delete("/api/medidores/<mid>")
    @exige_sessao()
    def remover(mid):
        medidores.remover(g.sessao, mid, ip())
        return ok()

    @app.get("/api/medidores/<mid>/historico")
    @exige_sessao()
    def historico(mid):
        return ok(medidores.historico(g.sessao, mid, request.args.get("periodo", "2h")))

    @app.get("/api/consumo/dias")
    @exige_sessao()
    def consumo_dias():
        try:
            dias = int(request.args.get("dias", "30"))
        except ValueError:
            dias = 30
        return ok(medidores.consumo_por_dia(g.sessao, dias))

    @app.get("/api/consumo/horas")
    @exige_sessao()
    def consumo_horas():
        try:
            dias = int(request.args.get("dias", "14"))
        except ValueError:
            dias = 14
        return ok(graficos.horas(g.sessao, dias))

    @app.get("/api/agora/partes")
    @exige_sessao()
    def agora_partes():
        return ok(graficos.partes_agora(g.sessao))

    @app.get("/api/fantasma")
    @exige_sessao()
    def fantasma():
        return ok(medidores.fantasma(g.sessao))

    @app.get("/api/meta")
    @exige_sessao()
    def meta():
        return ok(medidores.meta(g.sessao))

    # ------------------------------------------------------------ avisos

    @app.get("/api/avisos")
    @exige_sessao()
    def avisos():
        return ok(alertas.listar(g.sessao))

    @app.post("/api/avisos/lidos")
    @exige_sessao()
    def avisos_lidos():
        alertas.marcar_lidos(g.sessao)
        return ok()

    @app.put("/api/avisos/config/<tipo>")
    @exige_sessao()
    def avisos_config(tipo):
        alertas.configurar(g.sessao, tipo, corpo())
        return ok(alertas.listar(g.sessao))

    # ------------------------------------------------------------ notificações no celular (Web Push)

    @app.get("/api/notificacoes")
    @exige_sessao()
    def notificacoes_estado():
        return ok(notificacoes.estado(g.sessao))

    @app.put("/api/notificacoes/inscricao")
    @exige_sessao()
    def notificacoes_inscrever():
        return ok(notificacoes.inscrever(g.sessao, corpo(), agente(), ip()))

    @app.post("/api/notificacoes/conferir")
    @exige_sessao()
    def notificacoes_conferir():
        return ok(notificacoes.conferir(g.sessao, corpo(), agente()))

    @app.post("/api/notificacoes/desligar")
    @exige_sessao(liberado_sem_2fa=True)
    def notificacoes_desligar():
        return ok(notificacoes.desligar(g.sessao, corpo().get("endpoint"), ip()))

    @app.delete("/api/notificacoes/aparelhos/<int:inscricao_id>")
    @exige_sessao()
    def notificacoes_remover(inscricao_id):
        return ok(notificacoes.remover(g.sessao, inscricao_id, ip()))

    @app.post("/api/notificacoes/teste")
    @exige_sessao()
    def notificacoes_teste():
        return ok(notificacoes.testar(g.sessao, corpo().get("endpoint")))

    # ------------------------------------------------------------ Detetive de aparelhos

    @app.get("/api/aparelhos")
    @exige_sessao()
    def aparelhos():
        return ok(detetive.listar(g.sessao))

    @app.patch("/api/aparelhos/<int:aparelho_id>")
    @exige_sessao()
    def aparelho_alterar(aparelho_id):
        detetive.alterar(g.sessao, aparelho_id, corpo())
        return ok(detetive.listar(g.sessao))

    # ------------------------------------------------------------ E se eu…? (simulador e plano de economia)

    @app.get("/api/economia")
    @exige_sessao()
    def economia():
        return ok(plataforma.economia.estado(g.sessao))

    @app.get("/api/operacao")
    @exige_sessao()
    def operacao():
        resposta, status = ok(plataforma.operacao.resumo(g.sessao))
        resposta.headers["Cache-Control"] = "no-store"
        return resposta, status

    @app.get("/api/integracao")
    @exige_sessao()
    def integracao_lista():
        return ok(plataforma.integracao.listar(g.sessao))

    @app.post("/api/integracao")
    @exige_sessao()
    def integracao_criar():
        return ok(plataforma.integracao.criar(g.sessao, corpo(), ip()), 201)

    @app.delete("/api/integracao/<int:cid>")
    @exige_sessao()
    def integracao_cancelar(cid):
        return ok(plataforma.integracao.cancelar(g.sessao, cid, ip()))

    @app.get("/api/integracao/estado")
    def integracao_estado():
        # Sem cookie nem CSRF: quem chama é o Home Assistant, com a chave no cabeçalho. Só leitura.
        resposta, status = ok(plataforma.integracao.estado(request.headers.get("Authorization")))
        resposta.headers["Cache-Control"] = "no-store"
        return resposta, status

    @app.get("/api/casa")
    @exige_sessao()
    def casa_estado():
        return ok(plataforma.compartilhar.estado(g.sessao))

    @app.post("/api/casa/convites")
    @exige_sessao()
    def casa_convidar():
        return ok(plataforma.compartilhar.convidar(g.sessao, corpo(), ip()), 201)

    @app.delete("/api/casa/convites/<int:cid>")
    @exige_sessao()
    def casa_cancelar_convite(cid):
        return ok(plataforma.compartilhar.cancelar_convite(g.sessao, cid, ip()))

    @app.delete("/api/casa/pessoas/<int:pid>")
    @exige_sessao()
    def casa_tirar_acesso(pid):
        return ok(plataforma.compartilhar.tirar_acesso(g.sessao, pid, ip()))

    @app.post("/api/casa/aceitar")
    @exige_sessao()
    def casa_aceitar():
        limite_de_links()
        return ok(plataforma.compartilhar.aceitar(g.sessao, corpo(), ip()))

    @app.delete("/api/casa/casas/<int:dono>")
    @exige_sessao()
    def casa_sair(dono):
        return ok(plataforma.compartilhar.sair(g.sessao, dono, ip()))

    @app.get("/api/qualidade")
    @exige_sessao()
    def qualidade():
        dias = request.args.get("dias", "30")
        return ok(plataforma.qualidade.resumo(g.sessao, int(dias) if re.fullmatch(r"[0-9]{1,4}", dias) else 30))

    @app.get("/api/relatorios")
    @exige_sessao()
    def relatorios():
        return ok(plataforma.relatorios.disponiveis(g.sessao))

    @app.get("/api/relatorios/<mes>")
    @exige_sessao()
    def relatorio(mes):
        return ok(plataforma.relatorios.mes(g.sessao, mes))

    @app.get("/api/contas-de-luz")
    @exige_sessao()
    def contas_de_luz():
        return ok(plataforma.contas_luz.listar(g.sessao))

    @app.post("/api/contas-de-luz")
    @exige_sessao()
    def contas_de_luz_adicionar():
        return ok(plataforma.contas_luz.adicionar(g.sessao, corpo(), ip()), 201)

    @app.delete("/api/contas-de-luz/<int:cid>")
    @exige_sessao()
    def contas_de_luz_apagar(cid):
        plataforma.contas_luz.apagar(g.sessao, cid, ip())
        return ok()

    @app.post("/api/contas-de-luz/<int:cid>/usar-tarifa")
    @exige_sessao()
    def contas_de_luz_tarifa(cid):
        return ok(plataforma.contas_luz.usar_tarifa(g.sessao, cid, ip()))

    @app.get("/api/economia/tarifa-branca")
    @exige_sessao()
    def tarifa_branca():
        return ok(plataforma.tarifas.tarifa_branca(g.sessao))

    @app.put("/api/conta/tarifa-branca")
    @exige_sessao()
    def tarifa_branca_salvar():
        return ok(plataforma.tarifas.salvar(g.sessao, corpo(), ip()))

    @app.get("/api/economia/resumo")
    @exige_sessao()
    def economia_resumo():
        return ok(plataforma.economia.resumo(g.sessao))

    @app.post("/api/economia/plano")
    @exige_sessao()
    def economia_salvar():
        return ok(plataforma.economia.salvar(g.sessao, corpo(), ip()))

    @app.delete("/api/economia/plano/<int:acao_id>")
    @exige_sessao()
    def economia_remover(acao_id):
        return ok(plataforma.economia.remover(g.sessao, acao_id, ip()))

    # ------------------------------------------------------------ plano e cobrança (cancelar é sempre possível)

    @app.get("/api/plano")
    @exige_sessao(liberado_sem_2fa=True)
    def plano():
        return ok(pagamentos.estado(g.sessao))

    @app.post("/api/plano/assinar")
    @exige_sessao(liberado_sem_2fa=True)
    def plano_assinar():
        return ok(pagamentos.assinar(g.sessao, ip()))

    @app.post("/api/plano/atualizar")
    @exige_sessao(liberado_sem_2fa=True)
    def plano_atualizar():
        return ok(pagamentos.atualizar(g.sessao))

    @app.post("/api/plano/cancelar")
    @exige_sessao(liberado_sem_2fa=True)
    def plano_cancelar():
        return ok(pagamentos.cancelar(g.sessao, ip()))

    @app.post("/api/plano/pagamento-teste")
    @exige_sessao(liberado_sem_2fa=True)
    def plano_pagamento_teste():
        d = corpo()
        return ok(pagamentos.decidir_simulado(g.sessao, d.get("referencia"), d.get("aprovado") is True))

    @app.post("/api/pagamentos/webhook/mercadopago")
    def webhook_mercadopago():
        # Sem sessão nem CSRF: quem chama é o Mercado Pago. A confiança vem da assinatura do cabeçalho.
        status = pagamentos.webhook_mercadopago({k.lower(): v for k, v in request.headers.items()}, request.args, corpo())
        return jsonify({"ok": status == 200}), status

    # ------------------------------------------------------------ privacidade (sempre liberado:
    # os direitos do titular não dependem da verificação em duas etapas)

    @app.get("/api/privacidade")
    @exige_sessao(liberado_sem_2fa=True)
    def privacidade_estado():
        return ok(privacidade.estado(g.sessao))

    @app.put("/api/privacidade/<finalidade>")
    @exige_sessao(liberado_sem_2fa=True)
    def privacidade_alterar(finalidade):
        aceito = corpo().get("aceito")
        if not isinstance(aceito, bool):
            raise ErroDeNegocio("Informe se autoriza (true) ou não (false).", 400)
        privacidade.alterar(g.sessao, finalidade, aceito, ip())
        return ok(privacidade.estado(g.sessao))

    @app.post("/api/privacidade/exportar")
    @exige_sessao(liberado_sem_2fa=True)
    def exportar():
        dados = privacidade.exportar(g.sessao, ip())
        texto = json.dumps(dados, ensure_ascii=False, indent=2)
        nome = f"meterwatt-meus-dados-{plataforma.dia_local(plataforma.agora())}.json"
        return Response(texto, mimetype="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{nome}"'})

    @app.get("/api/privacidade/atividade")
    @exige_sessao(liberado_sem_2fa=True)
    def atividade():
        return ok({"atividade": privacidade.atividade(g.sessao)})

    @app.post("/api/privacidade/apagar-consumo")
    @exige_sessao(liberado_sem_2fa=True)
    def apagar_consumo():
        d = corpo()
        privacidade.apagar_consumo(g.sessao, d.get("senha"), d.get("codigo"), ip())
        return ok({"mensagem": "Os dados de consumo foram apagados. Os medidores continuam pareados."})

    @app.post("/api/privacidade/excluir-conta")
    @exige_sessao(liberado_sem_2fa=True)
    def excluir_conta():
        d = corpo()
        privacidade.excluir_conta(g.sessao, d.get("senha"), d.get("codigo"), ip())
        resposta, _ = ok({"mensagem": "Conta excluída."})
        resposta.headers["Clear-Site-Data"] = '"cache", "storage"'
        return apagar_cookie(resposta)

    return app
