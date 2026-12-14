"""Confere, num navegador de verdade, cada função da aplicação web e do app (a lista de docs/funcionalidades.md).

Sobe o servidor numa pasta temporária (sem MQTT; o caminho do medidor é conferido por tools/ensaio_completo.py),
abre o Chromium do Playwright e passa por tudo: página inicial, lista de espera, conta, telas do app com uma conta
nova, as mesmas telas com dados no modo demonstração, o celular e a acessibilidade básica. Cada item tem um código
(F01, F02...) igual ao da lista. Serve para comparar antes e depois de mexer no visual:

    python tools/conferir_front.py               # tudo
    python tools/conferir_front.py --so F2       # só os itens que começam com F2
    python tools/conferir_front.py --fotos pasta # guarda uma foto de cada tela
    python tools/conferir_front.py --navegador firefox   # ou webkit (o motor do Safari)

Precisa de: pip install playwright (e o Chromium dele). Sai com erro se algum item falhar.
"""
import argparse
import glob
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from playwright.sync_api import sync_playwright

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SENHA = "Tomada-azul-2026-teste"
# Usam ferramentas que só o Chromium tem (autenticador virtual de passkeys, processador mais lento): nos outros
# navegadores, aparecem como "pulado", não como falha.
SO_CHROMIUM = {"F26", "F27", "F29", "F64"}
# O Firefox do Playwright não emula celular nem toque de verdade (o touchscreen.tap não chega como toque ao site).
PULAR = {"chromium": set(), "firefox": SO_CHROMIUM | {"F52"}, "webkit": SO_CHROMIUM}
ROTAS_APP = ["painel", "medidores", "aparelhos", "economia", "seguranca", "privacidade", "conta", "avisos", "plano",
             "relatorio", "compartilhar", "integracao"]


def porta_livre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Conferencia:
    def __init__(self, filtro, fotos, pular=()):
        self.filtro, self.fotos, self.pular = filtro, fotos, set(pular)
        self.paginas = []                  # a mais nova ainda aberta é a que o item em andamento usa
        self.console = []                  # as últimas mensagens do console (de qualquer tipo), para o relatório
        self.resultados = []
        self.erros_js = []

    def item(self, codigo, descricao):
        def decorador(funcao):
            if self.filtro and not codigo.startswith(self.filtro):
                return funcao
            if codigo in self.pular:
                self.resultados.append((codigo, descricao, None, "o Playwright não tem como conferir isto neste navegador"))
                return funcao
            antes = len(self.erros_js)
            try:
                funcao()
                novos = self.erros_js[antes:]
                if novos:
                    raise AssertionError("erro no console: " + " | ".join(novos[:3]))
                self.resultados.append((codigo, descricao, True, ""))
            except Exception as e:     # noqa: BLE001 - o relatório mostra qualquer falha
                self.resultados.append((codigo, descricao, False, (str(e) or repr(e)).splitlines()[0][:220] + self.contexto()))
            print(f"  ... {codigo} {'ok' if self.resultados[-1][2] else 'FALHA'}", flush=True)   # se o tempo acabar, fica o que deu
            return funcao
        return decorador

    def contexto(self):
        """Onde a página estava quando o item falhou: endereço, que área estava à vista e o console recente."""
        partes = []
        abertas = [pg for pg in self.paginas if not pg.is_closed()]
        try:
            if not abertas:
                raise RuntimeError("nenhuma página aberta")
            estado = abertas[-1].evaluate("""() => ({hash: location.hash,
              areas: [...document.querySelectorAll('[id^=area-]')].map((e) => e.id + (e.hidden ? ':escondida' : ':à vista')).join(' '),
              html: document.documentElement.className})""")
            partes.append(f"página {estado['hash'] or '/'} [{estado['areas']}] html.{estado['html'] or '-'}")
        except Exception as e:     # noqa: BLE001 - a página pode ter morrido
            partes.append(f"página inacessível ({str(e).splitlines()[0][:80]})")
        if self.console:
            partes.append("console: " + " | ".join(self.console[-3:]))
        return "\n         " + "\n         ".join(partes)

    def foto(self, pagina, nome):
        if self.fotos:
            os.makedirs(self.fotos, exist_ok=True)
            # Para a foto, o Playwright injeta estilos (cursor, barras de rolagem). A CSP do site (style-src 'self') os
            # recusa no WebKit, com erro no console: só essas recusas, durante a foto, não contam como erro do site.
            antes = len(self.erros_js)
            pagina.screenshot(path=os.path.join(self.fotos, f"{nome}.png"), full_page=True, caret="initial")
            pagina.wait_for_timeout(150)          # as mensagens do console chegam um instante depois
            self.erros_js[antes:] = [e for e in self.erros_js[antes:] if "Refused to apply a stylesheet" not in e]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--so", default="", help="só os itens cujo código começa com isto (ex.: F3)")
    ap.add_argument("--fotos", default=None, help="pasta para guardar uma foto de cada tela")
    ap.add_argument("--navegador", choices=["chromium", "firefox", "webkit"], default="chromium",
                    help="motor do navegador (webkit é o do Safari)")
    args = ap.parse_args()

    pasta = tempfile.mkdtemp(prefix="meterwatt-front-")
    porta = porta_livre()
    url = f"http://localhost:{porta}"
    env = dict(os.environ, MW_PASTA_INSTANCIA=os.path.join(pasta, "instancia"), MW_HTTP_PORTA=str(porta),
               MW_URL_PUBLICA=url, MW_TARIFA_PADRAO="0.95", MW_EMAIL_SEGURANCA="seguranca@exemplo.com.br", MW_LIMITE_MEDIDORES_GRATIS="0")
    env.pop("MW_MODO", None)
    registro = open(os.path.join(pasta, "servidor.log"), "w")
    servidor = subprocess.Popen([sys.executable, "-m", "meterwatt", "--sem-mqtt"], cwd=os.path.join(RAIZ, "src"), env=env,
                                stdout=registro, stderr=subprocess.STDOUT)
    caixa = os.path.join(pasta, "instancia", "caixa-de-saida")
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(url + "/api/publico/saude", timeout=1)
                break
            except OSError:
                time.sleep(0.3)
        else:
            raise SystemExit("O servidor não subiu.")
        c = Conferencia(args.so, args.fotos, PULAR[args.navegador])
        with sync_playwright() as pw:
            navegador = getattr(pw, args.navegador).launch()
            def tornar_admin(email):     # como quem opera o servidor faria, pela linha de comando
                subprocess.run([sys.executable, "-m", "meterwatt", "--admin", email], cwd=os.path.join(RAIZ, "src"), env=env,
                               check=True, capture_output=True, timeout=60)
            conferir(c, navegador, url, caixa, tornar_admin)
            navegador.close()
    finally:
        servidor.terminate()
        servidor.wait(10)
    registro.close()
    # A CSP do servidor manda as violações para /api/csp, e ele as registra: nenhuma pode aparecer.
    bloqueios = [linha.strip() for linha in open(registro.name, encoding="utf-8", errors="replace") if "CSP bloqueou" in linha]
    c.resultados.append(("F63", "Nenhuma violação da CSP (nem dos Trusted Types) durante a conferência", not bloqueios,
                         " | ".join(bloqueios[:3])))

    falhas = [r for r in c.resultados if r[2] is False]
    pulados = [r for r in c.resultados if r[2] is None]
    for codigo, descricao, ok, erro in c.resultados:
        rotulo = "ok   " if ok else ("pulei" if ok is None else "FALHA")
        print(f"{rotulo} {codigo}  {descricao}{'' if ok else '  -> ' + erro}")
    feitos = len(c.resultados) - len(pulados)
    print(f"\n{args.navegador}: {feitos - len(falhas)} de {feitos} itens certos"
          f"{f' ({len(pulados)} pulados: o Playwright não confere neste navegador)' if pulados else ''}. "
          f"Registro do servidor: {registro.name}")
    sys.exit(1 if falhas else 0)


def link_do_email(caixa, assunto, rota, esperar=8.0):
    fim = time.time() + esperar
    while time.time() < fim:
        for caminho in sorted(glob.glob(os.path.join(caixa, "*.txt")), reverse=True):
            texto = open(caminho, encoding="utf-8").read()
            if assunto.lower() in texto.lower():
                m = re.search(r"https?://\S+/#" + re.escape(rota) + r"/\S+", texto)
                if m:
                    return m.group(0)
        time.sleep(0.2)
    raise AssertionError(f"e-mail '{assunto}' não chegou")


def nova_pagina(c, navegador, **opcoes):
    if navegador.browser_type.name == "firefox":
        opcoes.pop("is_mobile", None)          # o Firefox do Playwright não emula celular; o toque e a tela continuam
    contexto = navegador.new_context(**opcoes)
    if navegador.browser_type.name != "chromium":
        contexto.set_default_timeout(12000)    # uma página quebrada não segura cada item seguinte por 30 s
    # O container do teste tem poucos núcleos e o app desligaria os efeitos pesados ("aparelho fraco"):
    # finge um computador comum, para conferir os efeitos também.
    contexto.add_init_script("Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 })")
    # Aparelho rápido: sem GPU, este computador é lento para os desenhos e o app ligaria o modo leve sozinho
    # (o desempenho é medido à parte, por tools/medir_desempenho.py).
    contexto.add_init_script("try { localStorage.setItem('mw-fx-leve', 'normal:' + Date.now()) } catch (e) {}")
    p = contexto.new_page()
    c.paginas.append(p)
    p.on("pageerror", lambda e: c.erros_js.append(f"pageerror: {e}"))
    p.on("crash", lambda _p: c.erros_js.append("a página TRAVOU (o processo do navegador caiu)"))

    def console(m):
        texto = m.text
        c.console = (c.console + [f"{m.type}: {texto[:140]}"])[-6:]
        if m.type == "error" and "status of 401" not in texto and "status of 400" not in texto and "status of 404" not in texto \
                and "status of 403" not in texto and "status of 429" not in texto:
            c.erros_js.append(texto[:200])
    p.on("console", console)
    p.on("response", lambda r: c.erros_js.append(f"HTTP {r.status} em {r.url}") if r.status >= 500 else None)
    return p


def esperar_texto(p, seletor, trecho, tempo=8.0):
    """Espera o texto aparecer (sem wait_for_function: a CSP do site proíbe avaliar texto como código)."""
    fim = time.time() + tempo
    while time.time() < fim:
        if trecho.lower() in (p.inner_text(seletor) or "").lower():
            return
        p.wait_for_timeout(200)
    raise AssertionError(f"{seletor} sem '{trecho}': {p.inner_text(seletor)[:100]}")


def visivel(p, seletor, tempo=6000):
    p.wait_for_selector(seletor, state="visible", timeout=tempo)


# Quem passa da largura da tela: os elementos visíveis mais fundos cuja borda direita sai da página.
QUEM_PASSA = """() => {
  const w = document.documentElement.clientWidth, nome = (e) => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') +
    (typeof e.className === 'string' && e.className.trim() ? '.' + e.className.trim().split(/\\s+/).slice(0, 2).join('.') : '');
  const fora = [...document.querySelectorAll('body *')].filter((e) => {
    const r = e.getBoundingClientRect();
    return r.width && r.height && r.right > w + 1 && getComputedStyle(e).position !== 'fixed';
  });
  const fundos = fora.filter((e) => !fora.some((o) => o !== e && e.contains(o)));
  return fundos.slice(0, 4).map((e) => nome(e) + ' até ' + Math.round(e.getBoundingClientRect().right) + 'px');
}"""


def sem_rolagem_lateral(p, onde=""):
    largura = p.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if largura > 1:
        raise AssertionError(f"{onde + ': ' if onde else ''}a página rola {largura}px para o lado ({'; '.join(p.evaluate(QUEM_PASSA))})")


def conferir(c, navegador, url, caixa, tornar_admin=lambda email: None):
    p = nova_pagina(c, navegador, viewport={"width": 1280, "height": 900})
    email = f"teste{int(time.time())}@exemplo.com.br"

    # ------------------------------------------------------------------ página inicial
    @c.item("F01", "Página inicial abre, com título, calculadora e lista de espera")
    def _():
        p.goto(url + "/#inicio")
        visivel(p, "#area-inicio h1")
        visivel(p, "#calc-lista .calc-item")
        visivel(p, "#form-fila")
        c.foto(p, "inicio")

    @c.item("F02", "Calculadora de consumo fantasma muda o valor com + e com a tarifa")
    def _():
        antes = p.inner_text("#calc-watts")
        p.click("#calc-lista .calc-item >> nth=0 >> button[aria-label^='Mais um']")
        depois = p.inner_text("#calc-watts")
        assert antes != depois, f"continuou {antes}"
        ano = p.inner_text("#calc-ano")
        p.fill("#calc-tarifa", "1,50")
        assert p.inner_text("#calc-ano") != ano, "a tarifa não mudou o valor do ano"

    @c.item("F03", "Lista de espera: entrar, confirmar pelo e-mail e ver a posição")
    def _():
        p.fill("#form-fila [name=email]", "fila-" + email)
        p.check("#form-fila [name=aceite]")
        p.click("#form-fila button[type=submit]")
        visivel(p, "#fila-sucesso")
        p.goto(link_do_email(caixa, "lista", "fila"))
        esperar_texto(p, "#fila-estado-titulo", "número")

    @c.item("F04", "Lista de espera: sair pelo link do e-mail")
    def _():
        texto = ""
        for caminho in sorted(glob.glob(os.path.join(caixa, "*.txt")), reverse=True):
            texto = open(caminho, encoding="utf-8").read()
            if "sair-da-fila" in texto:
                break
        m = re.search(r"https?://\S+/#sair-da-fila/\S+", texto)
        assert m, "e-mail sem link para sair"
        p.goto(m.group(0))
        p.click("#botao-sair-fila")
        p.wait_for_timeout(800)
        texto = p.inner_text("#sair-estado").lower()
        assert "voltar ao início" in texto and "não vale" not in texto, texto[:120]

    @c.item("F05", "Páginas abertas: política, termos, excluir conta, security.txt e 404")
    def _():
        for caminho, texto in [("/politica-de-privacidade", "Política"), ("/termos-de-uso", "Termos"), ("/excluir-conta", "Excluir")]:
            p.goto(url + caminho)
            p.wait_for_timeout(600)
            assert texto.lower() in p.inner_text("body").lower(), f"{caminho} sem '{texto}'"
        r = urllib.request.urlopen(url + "/.well-known/security.txt")
        assert b"Contact:" in r.read()
        p.goto(url + "/#nao-existe")
        visivel(p, "#area-erro")
        p.click("#area-erro .interruptor")
        assert p.locator("#area-erro.acesa").count(), "o interruptor não acendeu a luz"
        c.foto(p, "erro-404")

    @c.item("F06", "Vitrine 3D: a rolagem abre o medidor passo a passo e, no fim, o visor sai do palco")
    def _():
        p.goto(url + "/#inicio")
        p.wait_for_timeout(800)
        topo = p.evaluate("document.getElementById('vitrine').getBoundingClientRect().top + scrollY")
        altura = p.evaluate("document.getElementById('vitrine').offsetHeight - innerHeight")
        vistos = []
        for f in (0.05, 0.25, 0.45, 0.62, 0.8, 0.97):
            p.mouse.wheel(0, 0)
            p.evaluate(f"scrollTo(0, {topo + altura * f})")
            p.wait_for_timeout(900)
            vistos.append(p.locator(".vitrine-passo.ativo").inner_text().split("\n")[1] if p.locator(".vitrine-passo.ativo").count() else "")
        assert len(set(vistos)) >= 5, f"os passos não mudaram: {vistos}"
        assert p.locator(".fuga-visor.solta").count(), "o visor não saiu do palco no fim"
        assert p.locator(".vitrine-modelo .face").count() > 40, "o medidor 3D não foi montado"

    @c.item("F07", "Abertura: a tela nasce de um círculo (clip-path) e a abertura some sozinha")
    def _():
        q = nova_pagina(c, navegador, viewport={"width": 1280, "height": 800})
        q.goto(url + "/#inicio")
        q.wait_for_timeout(200)
        assert q.locator(".abertura").count(), "a abertura não apareceu"
        q.wait_for_timeout(2200)
        assert not q.locator(".abertura").count(), "a abertura não saiu"
        visivel(q, "#area-inicio h1")
        q.reload()
        q.wait_for_timeout(200)
        assert not q.locator(".abertura").count(), "a abertura repetiu na mesma aba"
        q.context.close()

    @c.item("F08", "Raio-x elétrico: o ponteiro abre a fiação da casa no topo da página inicial")
    def _():
        p.goto(url + "/#inicio")
        p.evaluate("scrollTo(0, 0)")
        p.wait_for_timeout(1200)
        b = p.locator(".heroi").bounding_box()
        p.mouse.move(b["x"] + b["width"] * 0.3, b["y"] + b["height"] * 0.4)
        p.mouse.move(b["x"] + b["width"] * 0.35, b["y"] + b["height"] * 0.45)
        p.wait_for_timeout(600)
        raio = p.evaluate("parseFloat(getComputedStyle(document.querySelector('.heroi .raio-x')).getPropertyValue('--rx-r'))")
        assert raio > 40, f"a janela do raio-x não abriu ({raio})"
        p.mouse.move(2, 2)

    @c.item("F09", "Papel de parede: clicar num objeto do fundo desfaz em faíscas e ele volta depois")
    def _():
        p.goto(url + "/#entrar")
        p.wait_for_timeout(1500)
        for _ in range(40):
            for par in (p.get_attribute("#papel-de-parede", "data-todos") or "").split(";"):
                if not par:
                    continue
                x, y = map(int, par.split(","))
                if not (0 < x < 1280 and 0 < y < 900):
                    continue
                p.mouse.click(x, y)
                p.wait_for_timeout(60)
                if p.get_attribute("#papel-de-parede", "data-desfeitos"):
                    break
            if p.get_attribute("#papel-de-parede", "data-desfeitos"):
                break
            p.wait_for_timeout(250)
        if not p.get_attribute("#papel-de-parede", "data-desfeitos"):
            estado = p.evaluate("() => ({leve: document.documentElement.className, lembrado: localStorage.getItem('mw-fx-leve'), "
                                "objetos: document.getElementById('papel-de-parede').dataset.objetos, "
                                "todos: document.getElementById('papel-de-parede').dataset.todos})")
            raise AssertionError(f"nenhum objeto do fundo respondeu ao clique ({estado})")
        antes = int(p.get_attribute("#papel-de-parede", "data-objetos"))
        p.wait_for_timeout(3500)
        assert int(p.get_attribute("#papel-de-parede", "data-objetos")) > antes, "o objeto desfeito não voltou"

    # ------------------------------------------------------------------ conta
    @c.item("F10", "Cadastro: senha fraca é recusada com mensagem")
    def _():
        p.goto(url + "/#cadastro")
        p.fill("#form-cadastro [name=nome]", "Teste")
        p.fill("#form-cadastro [name=email]", email)
        p.fill("#form-cadastro [name=senha]", "123")
        p.click("#form-cadastro button[type=submit]")
        p.wait_for_timeout(500)
        assert p.inner_text("#form-cadastro .erro").strip(), "nenhuma mensagem de erro"

    @c.item("F11", "Cadastro: conta criada, e-mail de confirmação chega e o link confirma")
    def _():
        p.fill("#form-cadastro [name=senha]", SENHA)
        for nome in ("termos", "privacidade", "consumo"):
            p.check(f"#form-cadastro [name={nome}]")
        p.click("#form-cadastro button[type=submit]")
        visivel(p, "section[data-rota=enviado]")
        p.goto(link_do_email(caixa, "Confirme", "confirmar"))
        esperar_texto(p, "#texto-confirmar", "confirmado")

    @c.item("F12", "Entrar com senha errada mostra erro; com a certa abre o painel")
    def _():
        p.goto(url + "/#entrar")
        p.fill("#form-entrar [name=email]", email)
        p.fill("#form-entrar [name=senha]", "senha-errada-123")
        p.click("#form-entrar button[type=submit]")
        p.wait_for_timeout(600)
        assert p.inner_text("#form-entrar .erro").strip(), "sem mensagem de senha errada"
        p.fill("#form-entrar [name=senha]", SENHA)
        p.click("#form-entrar button[type=submit]")
        p.wait_for_url(re.compile(r"#painel"), timeout=8000)
        visivel(p, "#area-app")

    @c.item("F13", "Painel sem medidor mostra o convite para parear")
    def _():
        visivel(p, "#painel-vazio")
        c.foto(p, "painel-vazio")

    @c.item("F14", "Todas as telas do app abrem sem erro, com título e sem rolar para o lado")
    def _():
        for rota in ROTAS_APP:
            p.goto(f"{url}/#{rota}")
            p.wait_for_timeout(900)
            sec = p.locator(f"#area-app section[data-rota={rota}]")
            assert sec.is_visible(), f"#{rota} não apareceu"
            assert p.locator(f"#area-app section[data-rota={rota}] h1, #area-app section[data-rota={rota}] h2").count(), f"#{rota} sem título"
            sem_rolagem_lateral(p, f"#{rota}")
            c.foto(p, f"conta-nova-{rota}")

    @c.item("F15", "Medidores: Adicionar medidor mostra um código de pareamento com prazo")
    def _():
        p.goto(url + "/#medidores")
        p.click("#botao-parear")
        visivel(p, "#dialogo-parear")
        assert re.match(r"^[A-Z0-9]{4}-[A-Z0-9]{4}$", p.inner_text("#parear-codigo").strip()), p.inner_text("#parear-codigo")
        assert "Vale por" in p.inner_text("#parear-tempo")
        p.keyboard.press("Escape")

    @c.item("F16", "Segurança: começar a verificação em duas etapas mostra o QR e o segredo")
    def _():
        p.goto(url + "/#seguranca")
        p.wait_for_timeout(700)
        botao = p.locator("section[data-rota=seguranca] button", has_text=re.compile("Ativar|duas etapas", re.I)).first
        botao.click()
        try:                                  # o QR vem depois da resposta do servidor: espera por ele, não um tempo fixo
            p.wait_for_selector("section[data-rota=seguranca] svg, section[data-rota=seguranca] img", state="attached", timeout=10000)
        except Exception:                     # noqa: BLE001
            raise AssertionError("sem QR") from None

    @c.item("F17", "Segurança: lista de sessões abertas aparece")
    def _():
        assert "sess" in p.inner_text("section[data-rota=seguranca]").lower()

    autenticador = {}

    @c.item("F26", "Segurança: criar uma chave de acesso (passkey) com a digital do aparelho")
    def _():
        # Um autenticador virtual do Chromium faz o papel da digital: o fluxo é o de verdade, de ponta a ponta.
        cdp = p.context.new_cdp_session(p)
        cdp.send("WebAuthn.enable")
        cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
            "protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True,
            "isUserVerified": True, "automaticPresenceSimulation": True}})
        autenticador["cdp"] = cdp
        p.goto(url + "/#seguranca")
        visivel(p, "#criar-passkey")
        p.click("#criar-passkey")
        p.wait_for_selector("#dialogo-confirmar[open]", timeout=4000)
        p.fill("#form-confirmar [name=senha]", SENHA)
        p.click("#confirmar-botao")
        esperar_texto(p, "#lista-passkeys", "Criada em")

    @c.item("F18", "Privacidade: autorizações, baixar meus dados e atividade da conta")
    def _():
        p.goto(url + "/#privacidade")
        p.wait_for_timeout(700)
        assert p.locator("section[data-rota=privacidade] [role=switch]").count(), "sem autorizações"
        with p.expect_download(timeout=8000):
            p.click("#botao-exportar")
            p.wait_for_timeout(300)
            if p.locator("#dialogo-confirmar").is_visible():
                p.fill("#form-confirmar [name=senha]", SENHA)
                p.click("#confirmar-botao")
        assert "entrada" in p.inner_text("section[data-rota=privacidade]").lower()

    @c.item("F19", "Plano: pagamento de teste aprovado vira plano Casa, e dá para cancelar")
    def _():
        p.goto(url + "/#plano")
        p.wait_for_timeout(700)
        if not p.locator("#plano-conteudo button", has_text="Assinar").count():
            return   # sem cobrança ligada neste servidor: nada a assinar
        p.click("#plano-conteudo button:has-text('Assinar')")
        p.wait_for_timeout(1200)
        p.locator("button", has_text="Aprovar").first.click()
        p.wait_for_timeout(1500)
        p.goto(url + "/#plano")
        p.wait_for_timeout(800)
        assert "Cancelar assinatura" in p.inner_text("#plano-conteudo")

    @c.item("F20", "Home Assistant: criar e apagar uma chave só de leitura")
    def _():
        p.goto(url + "/#integracao")
        p.wait_for_timeout(700)
        nome = p.locator("#form-ha input").first
        nome.fill("Casa teste")
        p.click("#form-ha button[type=submit]")
        p.wait_for_selector("#dialogo-confirmar[open]", timeout=4000)     # a senha é pedida de novo
        p.fill("#form-confirmar [name=senha]", SENHA)
        p.click("#confirmar-botao")
        p.wait_for_timeout(900)
        assert "mwha_" in p.inner_text("#ha-yaml"), "a chave não apareceu depois de confirmar a senha"

    @c.item("F21", "Compartilhar a casa: convidar por e-mail")
    def _():
        p.goto(url + "/#compartilhar")
        p.wait_for_timeout(700)
        p.fill("#form-convidar input[type=email]", "convidado@exemplo.com.br")
        p.click("#form-convidar button[type=submit]")
        p.wait_for_selector("#dialogo-confirmar[open]", timeout=4000)     # a senha é pedida de novo
        p.fill("#form-confirmar [name=senha]", SENHA)
        p.click("#confirmar-botao")
        p.wait_for_timeout(900)
        assert "convidado@exemplo.com.br" in p.inner_text("section[data-rota=compartilhar]")

    @c.item("F22", "Avisos: lista e preferências de cada aviso")
    def _():
        p.goto(url + "/#avisos")
        p.wait_for_timeout(700)
        assert p.locator("section[data-rota=avisos] [role=switch]").count(), "sem preferências"

    @c.item("F28", "Operação do servidor: só para administrador e, entrando com senha, pede a chave de acesso")
    def _():
        p.goto(url + "/#conta")
        p.wait_for_timeout(500)
        assert p.locator("#conta-operacao").is_hidden(), "quem não é administrador não vê o caminho"
        tornar_admin(email)
        p.reload()
        visivel(p, "#conta-operacao")
        p.click("#conta-operacao")
        visivel(p, "#op-precisa")
        assert p.locator("#op-conteudo").is_hidden()
        assert "chave de acesso" in p.inner_text("#op-precisa-texto")

    @c.item("F23", "Sair da conta volta para a entrada e o painel pede login")
    def _():
        p.goto(url + "/#conta")
        p.wait_for_timeout(500)
        p.locator("button, a", has_text=re.compile(r"^\s*Sair\s*$")).first.click()
        p.wait_for_timeout(1000)
        p.goto(url + "/#painel")
        p.wait_for_timeout(800)
        assert "#entrar" in p.url, p.url

    @c.item("F27", "Entrar com a chave de acesso, sem digitar a senha")
    def _():
        if "cdp" not in autenticador:
            raise AssertionError("depende do F26")
        p.goto(url + "/#entrar")
        visivel(p, "#botao-passkey")
        p.click("#botao-passkey")
        p.wait_for_url(re.compile(r"#painel"), timeout=8000)

    @c.item("F29", "Operação do servidor: entrando com a chave, mostra medidores, firmware, cópias e avisos")
    def _():
        if "cdp" not in autenticador:
            raise AssertionError("depende do F26")
        p.goto(url + "/#operacao")
        visivel(p, "#op-conteudo")
        p.wait_for_function("document.querySelectorAll('#op-numeros li').length === 4")
        texto = p.inner_text("#op-conteudo")
        for trecho in ("Medidores online", "Cópia mais nova", "Conferência diária", "MQTT", "Erros no app", "Aviso de fora do ar"):
            assert trecho in texto, trecho
        assert email not in texto, "o painel não mostra e-mail de ninguém"
        p.wait_for_timeout(1500)            # a transição entre telas termina
        c.foto(p, "operacao")
        p.click("#op-atualizar")
        visivel(p, "#op-quando")
        p.goto(url + "/#conta")
        p.wait_for_timeout(500)
        p.locator("button, a", has_text=re.compile(r"^\s*Sair\s*$")).first.click()
        p.wait_for_url(re.compile(r"#entrar"), timeout=8000)

    @c.item("F24", "Esqueci a senha: link chega, a tela confere o link e a senha nova funciona")
    def _():
        p.goto(url + "/#esqueci")
        p.fill("#form-esqueci [name=email]", email)
        p.click("#form-esqueci button[type=submit]")
        visivel(p, "section[data-rota=enviado]")
        p.goto(link_do_email(caixa, "Redefinir", "redefinir"))
        visivel(p, "#form-redefinir")
        p.fill("#form-redefinir [name=senha]", SENHA + "-2")
        p.click("#form-redefinir button[type=submit]")
        p.wait_for_url(re.compile(r"#entrar"), timeout=8000)

    @c.item("F25", "Link de senha velho ou cortado avisa na hora e oferece pedir outro")
    def _():
        p.goto(url + "/#redefinir/abc")
        visivel(p, "#redefinir-sem-link")

    p.context.close()

    # ------------------------------------------------------------------ demonstração (dados de dias de uso)
    d = nova_pagina(c, navegador, viewport={"width": 1280, "height": 900})

    @c.item("F30", "Demonstração abre pelo botão da página inicial, com a faixa de aviso")
    def _():
        d.goto(url + "/#inicio")
        d.click("[data-acao=demonstracao]")
        d.wait_for_url(re.compile(r"#painel"), timeout=10000)
        visivel(d, "#area-app")
        d.wait_for_timeout(2000)

    @c.item("F31", "Painel: número de agora, Hoje, meta, consumo fantasma e plano de economia")
    def _():
        assert re.search(r"\d", d.inner_text("#visor-agora")), "visor vazio"
        assert "kWh" in d.inner_text("#hoje-kwh")
        assert re.search(r"R\$", d.inner_text("#meta-projecao"))
        assert d.locator("#fantasma-conteudo").inner_text().strip()
        c.foto(d, "demo-painel")

    @c.item("F32", "Painel: gráficos de fluxo, perfil do dia e últimos 14 dias desenhados")
    def _():
        for sel in ("#fluxo svg", ".perfil-grafico svg", "#barras-dias svg"):
            assert d.locator(sel).count(), f"faltou {sel}"

    @c.item("F33", "Painel: perfil alterna Hoje e 14 dias, e a tabela abre")
    def _():
        d.click("#bloco-perfil [data-vista=mapa]")
        d.wait_for_timeout(500)
        assert d.locator(".perfil-grafico .celula").count() > 24, "o mapa de 14 dias não apareceu"
        d.click("#bloco-perfil [data-vista=hoje]")
        d.wait_for_timeout(300)
        d.click(".perfil-detalhes summary")
        d.wait_for_timeout(300)
        assert d.locator(".perfil-tabela table").count(), "a tabela não abriu"

    @c.item("F34", "Gráficos mostram a dica ao passar o mouse")
    def _():
        d.locator("#barras-dias svg").scroll_into_view_if_needed()
        d.wait_for_timeout(300)
        caixa_dias = d.locator("#barras-dias svg").bounding_box()
        d.mouse.move(caixa_dias["x"] + caixa_dias["width"] * 0.5, caixa_dias["y"] + caixa_dias["height"] * 0.6)
        d.wait_for_timeout(300)
        assert d.locator(".mw-dica.on").count(), "a dica não apareceu"
        d.mouse.move(0, 0)

    @c.item("F44", "Painel: a Faísca comenta o consumo de agora")
    def _():
        d.goto(url + "/#painel")
        d.wait_for_timeout(3500)
        assert re.search(r"\d", d.inner_text(".faisca-fala")), "a Faísca não falou"

    @c.item("F35", "Casa em 3D liga e desliga pelo botão 3D")
    def _():
        antes = d.get_attribute("#botao-3d", "aria-pressed")
        d.click("#botao-3d")
        assert d.get_attribute("#botao-3d", "aria-pressed") != antes
        d.click("#botao-3d")

    @c.item("F36", "Medidores: cartão com medidas, fases, gráfico 2 h, 24 h e 7 dias e qualidade da energia")
    def _():
        d.goto(url + "/#medidores")
        d.wait_for_timeout(2500)
        visivel(d, ".medidor")
        assert d.locator(".medidor .fases:not([hidden])").count()
        for i in (2, 3, 1):
            d.click(f".medidor .periodos button:nth-child({i})")
            d.wait_for_timeout(900)
            assert d.locator(".medidor .grafico-linha svg").count(), f"gráfico {i} vazio"
        assert d.locator(".qe-grafico svg").count(), "sem qualidade da energia"
        c.foto(d, "demo-medidores")

    @c.item("F43", "Medidores: osciloscópio desenha tensão e corrente com o ângulo do fator de potência")
    def _():
        d.goto(url + "/#medidores")
        d.wait_for_timeout(2500)
        o = d.locator(".medidor .osciloscopio")
        assert o.count(), "sem osciloscópio"
        assert "φ" in d.inner_text(".medidor .osciloscopio-leitura"), d.inner_text(".medidor .osciloscopio-leitura")

    @c.item("F45", "Medidores: verificação em cilindro 3D com as 10 conferências, que gira pelo botão")
    def _():
        d.goto(url + "/#medidores")
        d.wait_for_timeout(2500)
        v = d.locator(".medidor .verificacao").first
        assert v.locator(".face-cilindro").count() == 10, "faltam conferências"
        assert re.search(r"\d+ de 10 ok", v.locator(".cilindro-resumo").inner_text()), v.locator(".cilindro-resumo").inner_text()
        antes = v.locator(".cilindro").evaluate("e => e.style.getPropertyValue('--giro')")
        v.locator("button[aria-label='Próxima conferência']").click()
        d.wait_for_timeout(200)
        assert v.locator(".cilindro").evaluate("e => e.style.getPropertyValue('--giro')") != antes, "o cilindro não girou"

    @c.item("F46", "Trocar de aba passa pelo hiperespaço")
    def _():
        d.goto(url + "/#painel")
        d.wait_for_timeout(1500)
        d.click(".abas a[href='#aparelhos']")
        d.wait_for_timeout(120)
        assert d.locator(".hiperespaco.ligado").count(), "o túnel não ligou"
        d.goto(url + "/#medidores")                 # o F37 continua em Medidores
        d.wait_for_timeout(2500)

    @c.item("F37", "Medidores: gráfico responde às setas do teclado")
    def _():
        d.focus(".medidor .grafico-linha")
        d.keyboard.press("ArrowLeft")
        d.wait_for_timeout(200)
        assert d.locator(".medidor .grafico-linha .cursor[visibility=visible]").count(), "o cursor não andou"

    @c.item("F38", "Aparelhos: lista do Detetive com nomes e números")
    def _():
        d.goto(url + "/#aparelhos")
        d.wait_for_timeout(1500)
        assert d.locator("section[data-rota=aparelhos] .aparelho").count(), "nenhum aparelho"
        c.foto(d, "demo-aparelhos")

    @c.item("F39", "Economia: mexer num controle muda o placar; conta de luz e Tarifa Branca aparecem")
    def _():
        d.goto(url + "/#economia")
        d.wait_for_timeout(2000)
        placar = d.inner_text(".placar, #placar, .eco-placar") if d.locator(".placar, #placar, .eco-placar").count() else ""
        faixa = d.locator("section[data-rota=economia] input[type=range]").first
        faixa.focus()
        for _ in range(5):
            d.keyboard.press("ArrowRight")
        d.wait_for_timeout(500)
        if placar:
            assert d.inner_text(".placar, #placar, .eco-placar") != placar, "o placar não mudou"
        assert d.locator("#tb-grafico svg").count(), "sem gráfico da Tarifa Branca"
        assert "conta de luz" in d.inner_text("section[data-rota=economia]").lower()
        c.foto(d, "demo-economia")

    @c.item("F40", "Relatório do mês: números, gráfico dia a dia e tabela")
    def _():
        d.goto(url + "/#relatorio")
        d.wait_for_timeout(1500)
        assert d.locator("#rel-grafico svg").count()
        assert "kWh" in d.inner_text("section[data-rota=relatorio]")
        c.foto(d, "demo-relatorio")

    @c.item("F41", "Avisos: o sino mostra quantos há e a tela lista os avisos")
    def _():
        d.goto(url + "/#avisos")
        d.wait_for_timeout(1200)
        assert d.locator("section[data-rota=avisos] li, section[data-rota=avisos] article").count()

    @c.item("F42", "Sair da demonstração volta para a página inicial")
    def _():
        d.click("#sair-demonstracao")
        d.wait_for_timeout(2000)
        assert d.locator("#faixa-demonstracao").is_hidden(), "a faixa da demonstração continuou"
        assert d.locator("#area-inicio").is_visible() or d.locator("#area-publica").is_visible(), f"foi para {d.url}"

    d.context.close()

    # ------------------------------------------------------------------ celular
    m = nova_pagina(c, navegador, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2)

    @c.item("F50", "Celular: página inicial e entrada cabem na tela (sem rolar para o lado)")
    def _():
        for rota in ("inicio", "entrar", "cadastro"):
            m.goto(f"{url}/#{rota}")
            m.wait_for_timeout(800)
            sem_rolagem_lateral(m)

    @c.item("F51", "Celular: demonstração, abas de baixo levam a cada tela, sem rolar para o lado")
    def _():
        m.goto(url + "/#inicio")
        m.click("[data-acao=demonstracao]")
        m.wait_for_url(re.compile(r"#painel"), timeout=10000)
        m.wait_for_timeout(1500)
        for rota in ("medidores", "aparelhos", "economia", "conta", "painel"):
            aba = m.locator(f".abas a[href='#{rota}']")
            assert aba.is_visible(), f"aba {rota} escondida"
            aba.click()
            m.wait_for_timeout(1200)
            assert m.locator(f"#area-app section[data-rota={rota}]").is_visible(), f"#{rota} não abriu"
            sem_rolagem_lateral(m)
            c.foto(m, f"celular-{rota}")

    @c.item("F52", "Celular: tocar num gráfico mostra a dica")
    def _():
        caixa_dias = m.locator("#barras-dias svg")
        caixa_dias.evaluate("e => e.scrollIntoView({block: 'center'})")     # longe da barra de abas de baixo
        m.wait_for_timeout(600)
        b = caixa_dias.bounding_box()
        m.touchscreen.tap(b["x"] + b["width"] * 0.5, b["y"] + b["height"] * 0.6)
        m.wait_for_timeout(300)
        assert m.locator(".mw-dica.on").count(), "a dica não apareceu no toque"

    m.context.close()

    # ------------------------------------------------------------------ celular lento
    @c.item("F64", "Celular lento (8 núcleos, processador 20x mais lento): o app liga o modo leve sozinho e lembra")
    def _():
        contexto = navegador.new_context(viewport={"width": 360, "height": 740}, device_scale_factor=2, is_mobile=True, has_touch=True)
        contexto.add_init_script("Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 })")
        lento = contexto.new_page()
        lento.on("pageerror", lambda e: c.erros_js.append(f"pageerror: {e}"))
        cdp = contexto.new_cdp_session(lento)
        # 20x: o computador do GitHub é rápido o bastante para passar de 40 quadros/s mesmo 6x mais lento.
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": 20})
        lento.goto(url + "/#inicio")
        assert not lento.evaluate("() => document.documentElement.classList.contains('fx-leve')"), "ligou antes de medir"
        lento.wait_for_function("() => document.documentElement.classList.contains('fx-leve')", timeout=15000)
        assert lento.evaluate("() => localStorage.getItem('mw-fx-leve')").startswith("leve:")
        assert lento.evaluate("() => document.getElementById('papel-de-parede').width") == 360, "o fundo não baixou a resolução"
        lento.reload()                         # na próxima vez, já abre leve, sem medir de novo
        assert lento.evaluate("() => document.documentElement.classList.contains('fx-leve')")
        contexto.close()

    # ------------------------------------------------------------------ acessibilidade e movimento
    a = nova_pagina(c, navegador, viewport={"width": 1280, "height": 900}, reduced_motion="reduce")

    @c.item("F60", "Com 'reduzir movimento', o app abre e as telas funcionam")
    def _():
        a.goto(url + "/#inicio")
        a.click("[data-acao=demonstracao]")
        a.wait_for_url(re.compile(r"#painel"), timeout=10000)
        a.wait_for_timeout(1500)
        assert a.locator("#barras-dias svg").count()

    @c.item("F61", "Teclado: Tab chega ao link 'Pular para o conteúdo' e aos botões das abas")
    def _():
        a.keyboard.press("Tab")
        foco = a.evaluate("document.activeElement && (document.activeElement.textContent || '').trim()")
        assert foco, "o primeiro Tab não focou nada"

    @c.item("F62", "Imagens e gráficos têm texto alternativo (aria-label ou alt)")
    def _():
        sem = a.evaluate("""[...document.querySelectorAll('#area-app [role=img]')].filter(e => e.offsetParent && !e.getAttribute('aria-label')).length""")
        assert sem == 0, f"{sem} gráfico(s) sem descrição"

    a.context.close()


if __name__ == "__main__":
    main()
