"""Erros do app no navegador das pessoas: chegam ao servidor e aparecem no painel de operação.

Sem isso, um erro de JavaScript num celular só aparecia se a pessoa reclamasse (e sem a linha do código). O app manda
para POST /api/erros-app, sem cookie (não liga o erro a uma conta), só o necessário para achar o defeito:
- a mensagem, sem e-mails, números longos e códigos (trocados por <e-mail>, <número>, <código>);
- o arquivo e a linha, só dos scripts do próprio site (erros de extensões do navegador ficam de fora);
- o nome da tela (sem o que vem depois, onde podem estar tokens de link) e a versão do app;
- o navegador e o sistema, resumidos aqui a partir do User-Agent ("Safari 17 / iOS"); o User-Agent não é guardado.
Erros iguais (mesma mensagem, arquivo e linha) viram uma linha com a contagem. Ficam 30 dias. O IP só entra nos
limites, como HMAC, e some em um dia (limites.py).
"""
import hashlib
import re

ARQUIVO = re.compile(r"^/(?:estatico/[a-z0-9-]{1,40}\.js|sw\.js)$")
ROTA = re.compile(r"^[a-z0-9-]{0,30}$")
VERSAO = re.compile(r"^[0-9.]{1,16}$")
TROCAS = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<e-mail>"),
    (re.compile(r"\b[A-Za-z0-9_-]{20,}\b"), "<código>"),
    (re.compile(r"\d{6,}"), "<número>"),
]
NAVEGADORES = [("Edg/", "Edge"), ("OPR/", "Opera"), ("SamsungBrowser/", "Samsung Internet"), ("FxiOS/", "Firefox"),
               ("CriOS/", "Chrome"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Version/", "Safari")]
SISTEMAS = [("Android", "Android"), ("iPhone", "iOS"), ("iPad", "iOS"), ("Windows", "Windows"), ("Mac OS X", "macOS"),
            ("CrOS", "ChromeOS"), ("Linux", "Linux")]
RETENCAO_DIAS = 30
MAXIMO_LINHAS = 500


def limpar_mensagem(texto):
    texto = " ".join(str(texto).split())[:300]
    for padrao, troca in TROCAS:
        texto = padrao.sub(troca, texto)
    return texto


def resumir_navegador(agente):
    agente = (agente or "")[:400]
    nome = next(((n, marca) for marca, n in NAVEGADORES if marca in agente), None)
    versao = ""
    if nome:
        m = re.search(re.escape(nome[1]) + r"(\d{1,3})", agente)
        versao = f" {m.group(1)}" if m else ""
    sistema = next((s for marca, s in SISTEMAS if marca in agente), "outro sistema")
    return f"{nome[0] if nome else 'outro navegador'}{versao} / {sistema}"


def _inteiro(valor):
    return valor if isinstance(valor, int) and not isinstance(valor, bool) and 0 <= valor <= 10 ** 6 else 0


class ErrosDoApp:
    def __init__(self, plataforma):
        self.p = plataforma
        self.limite_rede = plataforma.limitador("erros_app_rede", 20, 3600)
        self.limite_geral = plataforma.limitador("erros_app_geral", 300, 3600)

    def registrar(self, dados, rede, agente):
        """Guarda um erro mandado pelo app. Devolve True se guardou (False: fora do formato, de fora ou no limite)."""
        if not isinstance(dados, dict) or not isinstance(dados.get("mensagem"), str) or not dados["mensagem"].strip():
            return False
        arquivo = dados.get("arquivo")
        if not isinstance(arquivo, str) or not ARQUIVO.match(arquivo):
            return False                                   # extensão do navegador ou script de outro site
        agora = self.p.agora()
        if self.limite_rede.esgotado(rede, agora) or self.limite_geral.esgotado("todos", agora):
            return False
        self.limite_rede.registrar(rede, agora)
        self.limite_geral.registrar("todos", agora)
        mensagem = limpar_mensagem(dados["mensagem"])
        linha, coluna = _inteiro(dados.get("linha")), _inteiro(dados.get("coluna"))
        rota = dados.get("rota") if isinstance(dados.get("rota"), str) and ROTA.match(dados["rota"]) else ""
        versao = dados.get("versao") if isinstance(dados.get("versao"), str) and VERSAO.match(dados["versao"]) else ""
        assinatura = hashlib.sha256(f"{mensagem}\n{arquivo}\n{linha}".encode()).hexdigest()[:24]
        conn = self.p.db()
        with conn:
            conn.execute(
                "INSERT INTO erros_app (assinatura, mensagem, arquivo, linha, coluna, rota, navegador, versao, primeira, ultima, vezes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1) ON CONFLICT (assinatura) DO UPDATE SET ultima = excluded.ultima, "
                "vezes = vezes + 1, rota = excluded.rota, navegador = excluded.navegador, versao = excluded.versao",
                (assinatura, mensagem, arquivo, linha, coluna, rota, resumir_navegador(agente), versao, agora, agora))
            excesso = conn.execute("SELECT COUNT(*) FROM erros_app").fetchone()[0] - MAXIMO_LINHAS
            if excesso > 0:
                conn.execute("DELETE FROM erros_app WHERE assinatura IN (SELECT assinatura FROM erros_app ORDER BY ultima LIMIT ?)",
                             (excesso,))
        self.p.vigia.notar("erros_app")
        return True

    def lista(self, dias=7, quantos=15):
        conn = self.p.db()
        desde = self.p.agora() - dias * 86400
        linhas = conn.execute("SELECT * FROM erros_app WHERE ultima > ? ORDER BY vezes DESC, ultima DESC LIMIT ?",
                              (desde, quantos)).fetchall()
        total = conn.execute("SELECT COALESCE(SUM(vezes), 0) FROM erros_app WHERE ultima > ?", (desde,)).fetchone()[0]
        return {"dias": dias, "total": total, "erros": [
            {"mensagem": r["mensagem"], "onde": f"{r['arquivo']}:{r['linha']}:{r['coluna']}", "tela": r["rota"],
             "navegador": r["navegador"], "versao": r["versao"], "vezes": r["vezes"],
             "primeira": self.p.iso(r["primeira"]), "ultima": self.p.iso(r["ultima"])} for r in linhas]}

    def reter(self, conn, agora):
        return conn.execute("DELETE FROM erros_app WHERE ultima < ?", (agora - RETENCAO_DIAS * 86400,)).rowcount
