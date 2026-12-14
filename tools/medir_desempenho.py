"""Mede o app num "celular barato": processador 6 vezes mais lento e rede 4G fraca, num navegador de verdade.

Sobe o servidor numa pasta temporária (como o conferir_front.py) e mede, com o Chromium do Playwright:

- página inicial: primeira pintura, maior pintura (LCP), tempo bloqueado (soma do que passa de 50 ms em cada tarefa
  longa, até a página ficar parada) e quanto a tela pula (CLS);
- demonstração: do toque em "Ver o app funcionando" até o número de agora aparecer, e a troca entre abas;
- parado: quanto do processador o app gasta 10 s depois do último toque (com o painel ao vivo e na página inicial),
  e quantos quadros por segundo consegue. No celular barato isso vira bateria e aparelho quente; 100% com poucos
  quadros quer dizer que o aparelho não dá conta (a animação engasga).

    python tools/medir_desempenho.py                 # celular barato (CPU 6x, 4G fraca)
    python tools/medir_desempenho.py --cpu 4         # celular intermediário
    python tools/medir_desempenho.py --json saida.json

Os números variam de uma rodada para outra (e de computador para computador): compare antes e depois na mesma
máquina. O servidor de teste manda os arquivos sem compressão; em produção o Caddy comprime (zstd/gzip), então o
tempo de rede aqui é pior que o real. O relatório mostra os dois tamanhos.
"""
import argparse
import gzip
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

from playwright.sync_api import sync_playwright

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from conferir_front import porta_livre  # noqa: E402

# "4G fraca" do Lighthouse: 150 ms de ida e volta, 1,6 Mbit/s para baixo, 750 kbit/s para cima.
PARADO_S = 10        # "parado" = ninguém toca na tela há este tanto (o modo leve para o fundo depois de 8 s)
REDE = {"offline": False, "latency": 150, "downloadThroughput": 1.6e6 / 8, "uploadThroughput": 750e3 / 8}
CELULAR = {"viewport": {"width": 360, "height": 740}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True,
           "user_agent": "Mozilla/5.0 (Linux; Android 12; Celular barato) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/120.0 Mobile Safari/537.36"}

# Celular barato costuma ter 8 núcleos lentos e 3 a 4 GB: o navegador conta 8 núcleos e 4 GB, e não "aparelho fraco".
OBSERVADOR = """
Object.defineProperty(Navigator.prototype, "hardwareConcurrency", {get: () => 8});
Object.defineProperty(Navigator.prototype, "deviceMemory", {get: () => 4});
window.__mw = {longas: [], lcp: 0, cls: 0, fcp: 0};
new PerformanceObserver((l) => l.getEntries().forEach((e) => __mw.longas.push([e.startTime, e.duration]))).observe({type: "longtask", buffered: true});
new PerformanceObserver((l) => l.getEntries().forEach((e) => { __mw.lcp = e.startTime; })).observe({type: "largest-contentful-paint", buffered: true});
new PerformanceObserver((l) => l.getEntries().forEach((e) => { if (!e.hadRecentInput) __mw.cls += e.value; })).observe({type: "layout-shift", buffered: true});
new PerformanceObserver((l) => l.getEntries().forEach((e) => { if (e.name === "first-contentful-paint") __mw.fcp = e.startTime; })).observe({type: "paint", buffered: true});
"""


def tamanhos_estaticos():
    pasta = os.path.join(RAIZ, "src", "meterwatt", "estatico")
    saida = {}
    for nome in ("index.html", "app.css", "app.js", "graficos.js", "efeitos.js", "vitrine.js", "eletrico.js",
                 "economia-calculo.js", "demonstracao.js"):
        dados = open(os.path.join(pasta, nome), "rb").read()
        saida[nome] = (len(dados), len(gzip.compress(dados, 9)))
    return saida


def nova_pagina(navegador, cpu, rede=True):
    contexto = navegador.new_context(**CELULAR)
    pagina = contexto.new_page()
    cdp = contexto.new_cdp_session(pagina)
    cdp.send("Performance.enable")
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": cpu})
    if rede:
        cdp.send("Network.enable")
        cdp.send("Network.emulateNetworkConditions", REDE)
    pagina.add_init_script(OBSERVADOR)
    return pagina, cdp


def ocupacao(cdp, pagina, segundos):
    """Fração do tempo em que a thread principal trabalhou, parada, por `segundos` (do relógio de verdade)."""
    def metricas():
        return {m["name"]: m["value"] for m in cdp.send("Performance.getMetrics")["metrics"]}
    antes = metricas()
    quadros = pagina.evaluate("""(ms) => new Promise((ok) => { let n = 0; const fim = performance.now() + ms;
        const passo = (t) => { n++; if (t < fim) requestAnimationFrame(passo); else ok(n); }; requestAnimationFrame(passo); })""",
                              segundos * 1000)
    depois = metricas()
    gasto = depois["TaskDuration"] - antes["TaskDuration"]
    # TaskDuration já vem em tempo "lento" (o Chromium multiplica pelo estrangulamento): é o que o celular gastaria.
    return {"cpu_pct": round(100 * gasto / segundos, 1), "quadros_por_s": round(quadros / segundos, 1),
            "script_ms": round(1000 * (depois["ScriptDuration"] - antes["ScriptDuration"])),
            "layout_estilo_ms": round(1000 * (depois["LayoutDuration"] - antes["LayoutDuration"]
                                              + depois["RecalcStyleDuration"] - antes["RecalcStyleDuration"]))}


def bloqueado(pagina, ate_ms=None):
    longas = pagina.evaluate("__mw.longas")
    return round(sum(max(0, d - 50) for t, d in longas if ate_ms is None or t <= ate_ms))


def medir(url, cpu, repeticoes):
    resultados = {"cpu": cpu, "rede": "4G fraca (150 ms, 1,6 Mbit/s)", "estaticos": tamanhos_estaticos()}
    with sync_playwright() as pw:
        navegador = pw.chromium.launch()
        inicio = []
        for _ in range(repeticoes):
            p, cdp = nova_pagina(navegador, cpu)
            t0 = time.time()
            p.goto(url + "/#inicio", wait_until="load")
            carregou = time.time() - t0
            p.wait_for_timeout(PARADO_S * 1000)    # o app mede os quadros ao abrir e decide se liga o modo leve
            m = p.evaluate("__mw")
            inicio.append({"fcp_ms": round(m["fcp"]), "lcp_ms": round(m["lcp"]), "cls": round(m["cls"], 3),
                           "bloqueado_ms": bloqueado(p), "load_s": round(carregou, 2),
                           "bytes_rede": p.evaluate("performance.getEntriesByType('resource').reduce((s, r) => s + r.transferSize, 0)"
                                                    " + performance.getEntriesByType('navigation')[0].transferSize")})
            inicio[-1]["parado"] = ocupacao(cdp, p, 8)
            inicio[-1]["modo_leve"] = p.evaluate("() => document.documentElement.classList.contains('fx-leve')")
            p.context.close()
        resultados["inicio"] = inicio

        demo = []
        for _ in range(repeticoes):
            p, cdp = nova_pagina(navegador, cpu)
            p.goto(url + "/#inicio", wait_until="load")
            p.wait_for_timeout(1500)
            p.evaluate("__mw.longas = []")
            t0 = time.time()
            p.click("[data-acao=demonstracao] >> visible=true")
            p.wait_for_function("() => /\\d/.test((document.querySelector('#visor-agora') || {}).textContent || '')", timeout=60000)
            abrir = time.time() - t0
            p.wait_for_timeout(PARADO_S * 1000)
            r = {"abrir_s": round(abrir, 2), "bloqueado_ao_abrir_ms": bloqueado(p)}
            r["painel_parado"] = ocupacao(cdp, p, 8)
            r["modo_leve"] = p.evaluate("() => document.documentElement.classList.contains('fx-leve')")
            trocas = {}
            for rota, pronto in (("aparelhos", "section[data-rota=aparelhos]"), ("economia", "section[data-rota=economia]"),
                                 ("relatorio", "section[data-rota=relatorio]"), ("painel", "#visor-agora")):
                p.evaluate("__mw.longas = []")
                t0 = time.time()
                p.evaluate(f"location.hash = '#{rota}'")
                p.wait_for_selector(pronto, state="visible", timeout=30000)
                p.wait_for_function("() => document.querySelectorAll('.carregando, [aria-busy=true]').length === 0", timeout=30000)
                trocas[rota] = {"s": round(time.time() - t0, 2)}
                p.wait_for_timeout(1500)
                trocas[rota]["bloqueado_ms"] = bloqueado(p)
            r["trocas"] = trocas
            demo.append(r)
            p.context.close()
        resultados["demonstracao"] = demo
        navegador.close()
    return resultados


def mediana(valores):
    v = sorted(valores)
    return v[len(v) // 2]


def relatorio(r):
    print(f"Celular barato: processador {r['cpu']}x mais lento, rede {r['rede']}.\n")
    print("Arquivos (sem compressão -> comprimidos como em produção):")
    for nome, (cru, comp) in r["estaticos"].items():
        print(f"  {nome:22s} {cru / 1024:7.1f} KB -> {comp / 1024:6.1f} KB")
    i = r["inicio"]
    print("\nPágina inicial (mediana de %d):" % len(i))
    print(f"  primeira pintura {mediana([x['fcp_ms'] for x in i])} ms, maior pintura {mediana([x['lcp_ms'] for x in i])} ms, "
          f"tela pulando {mediana([x['cls'] for x in i])}, tempo bloqueado {mediana([x['bloqueado_ms'] for x in i])} ms, "
          f"{mediana([x['bytes_rede'] for x in i]) / 1024:.0f} KB pela rede")
    pi = [x["parado"] for x in i]
    print(f"  parada: processador {mediana([x['cpu_pct'] for x in pi])}% ocupado, {mediana([x['quadros_por_s'] for x in pi])} quadros/s"
          f" (modo leve ligado em {sum(x['modo_leve'] for x in i)} de {len(i)})")
    d = r["demonstracao"]
    print("\nDemonstração (mediana de %d):" % len(d))
    print(f"  abrir até o número aparecer: {mediana([x['abrir_s'] for x in d])} s "
          f"(bloqueado {mediana([x['bloqueado_ao_abrir_ms'] for x in d])} ms)")
    pp = [x["painel_parado"] for x in d]
    print(f"  painel ao vivo, sem mexer: processador {mediana([x['cpu_pct'] for x in pp])}% ocupado, "
          f"{mediana([x['quadros_por_s'] for x in pp])} quadros/s, script {mediana([x['script_ms'] for x in pp])} ms "
          f"e layout/estilo {mediana([x['layout_estilo_ms'] for x in pp])} ms em 8 s (modo leve em {sum(x['modo_leve'] for x in d)} de {len(d)})")
    for rota in d[0]["trocas"]:
        print(f"  ir para {rota:10s} {mediana([x['trocas'][rota]['s'] for x in d])} s "
              f"(bloqueado {mediana([x['trocas'][rota]['bloqueado_ms'] for x in d])} ms)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cpu", type=float, default=6, help="quantas vezes mais lento que este computador (padrão 6)")
    ap.add_argument("--repeticoes", type=int, default=3)
    ap.add_argument("--json", help="grava os números num arquivo")
    args = ap.parse_args()

    pasta = tempfile.mkdtemp(prefix="meterwatt-desempenho-")
    porta = porta_livre()
    url = f"http://localhost:{porta}"
    env = dict(os.environ, MW_PASTA_INSTANCIA=os.path.join(pasta, "instancia"), MW_HTTP_PORTA=str(porta), MW_URL_PUBLICA=url)
    env.pop("MW_MODO", None)
    registro = open(os.path.join(pasta, "servidor.log"), "w")
    servidor = subprocess.Popen([sys.executable, "-m", "meterwatt", "--sem-mqtt"], cwd=os.path.join(RAIZ, "src"), env=env,
                                stdout=registro, stderr=subprocess.STDOUT)
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(url + "/api/publico/saude", timeout=1)
                break
            except OSError:
                time.sleep(0.3)
        else:
            raise SystemExit("O servidor não subiu.")
        r = medir(url, args.cpu, args.repeticoes)
    finally:
        servidor.terminate()
        servidor.wait(10)
    relatorio(r)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(r, f, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
