/* MeterWatt: os efeitos elétricos.
 *
 * - Abertura: ao abrir o app (uma vez por aba), um raio se desenha e a tela aparece de dentro de um
 *   círculo que cresce (clip-path), com um anel de faíscas na borda.
 * - Raio-x elétrico: no topo da página inicial e na entrada, o ponteiro (ou o dedo) abre uma janela com a
 *   fiação da casa por baixo da página. A borda da janela é um arco elétrico que treme.
 * - Papel de parede vivo: raios, lâmpadas, tomadas e baterias flutuam no fundo. Arraste e solte para jogar
 *   (com impulso e quique nas bordas); um clique, ou uma batida forte na borda, desfaz o objeto em faíscas.
 *   Só responde onde não há nada da página por cima: botões, cartões e campos continuam funcionando igual.
 * - Hiperespaço: ao trocar de aba, um túnel de estrelas passa rápido pela tela.
 *
 * Tudo é enfeite: sem este arquivo, o app funciona igual. "Reduzir movimento" desliga tudo; aparelho fraco
 * fica com menos objetos e sem raio-x. Estilos pelo CSSOM (a CSP do site bloqueia o atributo style).
 */
"use strict";
(() => {
  const raiz = document.documentElement;
  const semMovimento = matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (semMovimento) return;
  const leve = raiz.classList.contains("fx-leve") || (navigator.hardwareConcurrency || 8) <= 4;
  const ponteiroFino = matchMedia("(pointer: fine)").matches;
  const $ = (s, r = document) => r.querySelector(s);
  const el = (tag, classe, ...filhos) => { const n = document.createElement(tag); if (classe) n.className = classe; n.append(...filhos); return n; };
  const NS = "http://www.w3.org/2000/svg";
  const sv = (tag, attrs = {}, ...filhos) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); n.append(...filhos); return n; };
  const CORES = ["#36e3ff", "#ffb020", "#ff4fd8", "#46f0a0"];
  const aleat = (a, b) => a + Math.random() * (b - a);
  const dprDe = () => Math.min(2, devicePixelRatio || 1);
  const leveAgora = () => raiz.classList.contains("fx-leve");      // pode ligar depois de abrir (efeitos.js mede)

  // Linha quebrada de raio entre dois pontos: o mesmo desenho serve para os arcos e as faíscas.
  function raio(g, x1, y1, x2, y2, desvio, passos) {
    g.moveTo(x1, y1);
    for (let i = 1; i < passos; i++) {
      const t = i / passos;
      g.lineTo(x1 + (x2 - x1) * t + aleat(-desvio, desvio), y1 + (y2 - y1) * t + aleat(-desvio, desvio));
    }
    g.lineTo(x2, y2);
  }

  /* ------------------------------------------------------------ abertura com clip-path */

  let abriu = false;
  try { abriu = sessionStorage.getItem("mw-abertura") === "1"; sessionStorage.setItem("mw-abertura", "1"); } catch { /* sem storage: abre sempre */ }
  if (!abriu) {
    const cena = el("div", "abertura");
    cena.setAttribute("aria-hidden", "true");
    const desenho = sv("svg", { viewBox: "0 0 24 24", class: "abertura-raio" },
      sv("path", { d: "M13.5 2 5 14h6.2L10.5 22 19 10h-6.2z", pathLength: "100" }));
    cena.append(desenho, el("p", "abertura-nome", "MeterWatt"), el("i", "abertura-anel"));
    document.body.append(cena);
    raiz.classList.add("abrindo");
    setTimeout(() => raiz.classList.add("abertura-revela"), 620);
    setTimeout(() => { raiz.classList.remove("abrindo", "abertura-revela"); cena.remove(); }, 1750);
  }

  /* ------------------------------------------------------------ raio-x elétrico sob o ponteiro */

  // A fiação de uma casa, desenhada por baixo da página: o quadro, os circuitos e quanto cada um gasta.
  function fiacao(largura, altura) {
    const s = sv("svg", { viewBox: `0 0 ${largura} ${altura}`, preserveAspectRatio: "xMidYMid slice", class: "raio-x-desenho" });
    const y0 = altura * 0.18;
    const circuitos = [["Geladeira", "120 W"], ["Chuveiro", "5.400 W"], ["Roteador", "8 W"], ["TV em espera", "2 W"],
      ["Ar-condicionado", "1.100 W"], ["Carregadores", "5 W"], ["Micro-ondas", "1.300 W"], ["Lâmpadas", "60 W"]];
    s.append(sv("rect", { x: 24, y: y0 - 34, width: 150, height: 68, rx: 10, class: "rx-quadro" }),
      sv("text", { x: 40, y: y0 - 6, class: "rx-titulo" }, "QUADRO"),
      sv("text", { x: 40, y: y0 + 16, class: "rx-valor rx-agora" }, "— W agora"),
      sv("path", { d: `M174 ${y0}H${largura - 30}`, class: "rx-barramento" }));
    const passo = (largura - 230) / circuitos.length;
    circuitos.forEach(([nome, w], i) => {
      const x = 220 + i * passo, y = y0 + 90 + (i % 2) * 120;
      s.append(sv("path", { d: `M${x} ${y0}V${y - 18}`, class: "rx-ramal" }),
        sv("circle", { cx: x, cy: y0, r: 4, class: "rx-no" }),
        sv("rect", { x: x - 54, y: y - 18, width: 108, height: 54, rx: 8, class: "rx-carga" }),
        sv("text", { x, y: y + 4, class: "rx-nome", "text-anchor": "middle" }, nome),
        sv("text", { x, y: y + 24, class: "rx-valor", "text-anchor": "middle" }, w));
    });
    s.append(sv("text", { x: 24, y: altura - 24, class: "rx-rodape" }, "o que a conta de luz não mostra: para onde vai cada watt"));
    return s;
  }
  function raioX(alvo) {
    if (!alvo || alvo.dataset.raioX) return;
    alvo.dataset.raioX = "1";
    alvo.classList.add("com-raio-x");
    const camada = el("div", "raio-x");
    camada.setAttribute("aria-hidden", "true");
    const arco = el("canvas", "raio-x-arco");
    camada.append(arco);
    alvo.prepend(camada);
    let x = -999, y = -999, r = 0, alvoR = 0, ativo = false, pedido = 0, desenho = null;
    const montar = () => {
      const b = alvo.getBoundingClientRect();
      desenho?.remove();
      desenho = fiacao(Math.max(600, b.width), Math.max(380, b.height));
      camada.prepend(desenho);
      const d = dprDe();
      arco.width = Math.round(b.width * d); arco.height = Math.round(b.height * d);
    };
    const quadro = () => {
      pedido = 0;
      r += (alvoR - r) * 0.18;
      camada.style.setProperty("--rx-x", `${x.toFixed(0)}px`);
      camada.style.setProperty("--rx-y", `${y.toFixed(0)}px`);
      camada.style.setProperty("--rx-r", `${r.toFixed(1)}px`);
      const g = arco.getContext("2d"), d = dprDe();
      g.setTransform(d, 0, 0, d, 0, 0);
      g.clearRect(0, 0, arco.width, arco.height);
      if (r > 3) {
        // A borda: um arco elétrico que treme, em duas camadas (brilho largo e núcleo fino).
        for (const [larg, cor, alfa] of [[6, "54,227,255", 0.25], [1.6, "220,250,255", 0.95]]) {
          g.beginPath();
          const n = 46;
          for (let i = 0; i <= n; i++) {
            const a = (i / n) * Math.PI * 2, rr = r + aleat(-3.5, 3.5);
            const px = x + Math.cos(a) * rr, py = y + Math.sin(a) * rr;
            if (i) g.lineTo(px, py); else g.moveTo(px, py);
          }
          g.strokeStyle = `rgba(${cor},${alfa})`; g.lineWidth = larg; g.shadowColor = "#36e3ff"; g.shadowBlur = 14; g.stroke();
        }
        // Faíscas que saltam da borda.
        g.shadowBlur = 10;
        for (let k = 0; k < 3; k++) {
          if (Math.random() < 0.45) continue;
          const a = aleat(0, Math.PI * 2), sx = x + Math.cos(a) * r, sy = y + Math.sin(a) * r, l = aleat(14, 34);
          g.beginPath(); raio(g, sx, sy, sx + Math.cos(a) * l, sy + Math.sin(a) * l, 5, 4);
          g.strokeStyle = k % 2 ? "rgba(255,176,32,.9)" : "rgba(160,240,255,.95)"; g.lineWidth = 1.2; g.stroke();
        }
        g.shadowBlur = 0;
      }
      const agora = document.getElementById("visor-demo")?.getAttribute("aria-label");
      const rotulo = $(".rx-agora", camada);
      if (rotulo && agora) rotulo.textContent = `${agora} agora`;
      if (ativo || r > 1) pedido = requestAnimationFrame(quadro);
    };
    const mover = (ev) => {
      const b = alvo.getBoundingClientRect();
      x = ev.clientX - b.left; y = ev.clientY - b.top;
      if (!ativo) { ativo = true; alvoR = Math.min(150, Math.max(90, b.width * 0.12)); if (!desenho) montar(); }
      if (!pedido) pedido = requestAnimationFrame(quadro);
    };
    const soltar = () => { ativo = false; alvoR = 0; if (!pedido) pedido = requestAnimationFrame(quadro); };
    alvo.addEventListener("pointermove", mover, { passive: true });
    alvo.addEventListener("pointerdown", mover, { passive: true });
    alvo.addEventListener("pointerleave", soltar);
    alvo.addEventListener("pointerup", (ev) => { if (ev.pointerType !== "mouse") soltar(); });
    alvo.addEventListener("pointercancel", soltar);
    addEventListener("resize", () => { if (desenho) montar(); });
  }
  if (!leve) { raioX($(".heroi")); raioX($(".marca")); }

  /* ------------------------------------------------------------ papel de parede vivo */

  const tela = el("canvas", "papel-de-parede");
  tela.id = "papel-de-parede";
  tela.setAttribute("aria-hidden", "true");
  const fundoCircuito = $(".fundo-circuito");
  if (fundoCircuito) fundoCircuito.after(tela); else document.body.prepend(tela);
  const ctx = tela.getContext("2d");
  const FORMAS = {
    raio: (g) => { g.moveTo(4, -26); g.lineTo(-14, 4); g.lineTo(-2, 4); g.lineTo(-6, 26); g.lineTo(14, -6); g.lineTo(2, -6); g.closePath(); },
    lampada: (g) => { g.arc(0, -6, 16, Math.PI * 0.8, Math.PI * 2.2); g.lineTo(7, 14); g.lineTo(-7, 14); g.closePath(); g.moveTo(-7, 19); g.lineTo(7, 19); g.moveTo(-5, 24); g.lineTo(5, 24); },
    tomada: (g) => { g.arc(0, 0, 22, 0, Math.PI * 2); g.moveTo(-8, -4); g.arc(-8, -2, 3, 0, Math.PI * 2); g.moveTo(11, -2); g.arc(8, -2, 3, 0, Math.PI * 2); g.moveTo(3, 10); g.arc(0, 10, 3, 0, Math.PI * 2); },
    bateria: (g) => { g.rect(-12, -20, 24, 42); g.rect(-5, -25, 10, 5); g.moveTo(-6, 0); g.lineTo(6, 0); g.moveTo(0, -6); g.lineTo(0, 6); },
  };
  const TIPOS = Object.keys(FORMAS);
  const sprites = {};
  function sprite(tipo, cor) {
    const chave = tipo + cor;
    if (sprites[chave]) return sprites[chave];
    const c = document.createElement("canvas");
    c.width = c.height = 80;
    const g = c.getContext("2d");
    g.translate(40, 40);
    g.beginPath(); FORMAS[tipo](g);
    g.lineJoin = "round"; g.lineCap = "round";
    g.shadowColor = cor; g.shadowBlur = 12;
    g.strokeStyle = cor; g.lineWidth = 2.6; g.stroke();
    g.shadowBlur = 0; g.globalAlpha = 0.12; g.fillStyle = cor; g.fill();
    // Os pontos acesos do desenho viram as partículas quando ele se desfaz.
    const dados = g.getImageData(0, 0, 80, 80).data, pontos = [];
    for (let py = 0; py < 80; py += 3) for (let px = 0; px < 80; px += 3) if (dados[(py * 80 + px) * 4 + 3] > 90) pontos.push([px - 40, py - 40]);
    return (sprites[chave] = { canvas: c, pontos });
  }
  let W = 0, H = 0;
  const medirTela = () => {
    const d = leveAgora() ? 1 : dprDe();          // no modo leve, um pixel por ponto: um quarto do trabalho
    W = innerWidth; H = innerHeight;
    tela.width = Math.round(W * d); tela.height = Math.round(H * d);
    ctx.setTransform(d, 0, 0, d, 0, 0);
  };
  medirTela();
  addEventListener("resize", medirTela);
  const objetos = [], particulas = [];
  let desfeitos = 0;
  function novoObjeto(daBorda) {
    const tipo = TIPOS[(Math.random() * TIPOS.length) | 0], cor = CORES[(Math.random() * CORES.length) | 0];
    const o = { tipo, cor, s: sprite(tipo, cor), x: aleat(60, W - 60), y: aleat(80, H - 60), vx: aleat(-18, 18), vy: aleat(-14, 14),
      a: aleat(0, 6.28), va: aleat(-0.4, 0.4), raio: 30, alfa: daBorda ? 0 : 1, pego: false };
    if (daBorda) { o.x = Math.random() < 0.5 ? -40 : W + 40; o.vx = o.x < 0 ? aleat(20, 50) : aleat(-50, -20); }
    objetos.push(o);
    tela.dataset.objetos = String(objetos.length);
  }
  const QUANTOS = leve ? 3 : (W < 700 ? 4 : 6);
  for (let i = 0; i < QUANTOS; i++) novoObjeto(false);
  addEventListener("mw-leve", () => { medirTela(); objetos.splice(3); tela.dataset.objetos = String(objetos.length); });

  function desfazer(o) {
    const i = objetos.indexOf(o);
    if (i < 0) return;
    objetos.splice(i, 1);
    tela.dataset.objetos = String(objetos.length);
    desfeitos++;
    tela.dataset.desfeitos = String(desfeitos);
    const cos = Math.cos(o.a), sen = Math.sin(o.a);
    for (const [px, py] of o.s.pontos) {
      const x = o.x + px * cos - py * sen, y = o.y + px * sen + py * cos;
      const ang = Math.atan2(y - o.y, x - o.x) + aleat(-0.6, 0.6), forca = aleat(60, 320);
      particulas.push({ x, y, vx: Math.cos(ang) * forca + o.vx * 0.4, vy: Math.sin(ang) * forca + o.vy * 0.4, vida: aleat(0.6, 1.4), max: 1.4, cor: o.cor });
    }
    // Um estalo: raios curtos saindo do centro, no primeiro quadro.
    choques.push({ x: o.x, y: o.y, t: 0.18, cor: o.cor });
    setTimeout(() => novoObjeto(true), 2800);
  }
  const choques = [];

  // Quem pode pegar um objeto: só o fundo, nunca o que está por cima (botões, cartões, campos, gráficos).
  const PAGINA = "a,button,input,select,textarea,label,summary,details,dialog,form,svg,canvas:not(#papel-de-parede),video,"
    + "[role=switch],[role=img],[tabindex],.bloco,.medidor,.eco-grupo,.aparelho,.heroi-visor,.calc,.vitrine-palco,.relogio,.faisca-mascote,"
    + "h1,h2,h3,p,li,dd,dt,td,th,.marca,.cartao-publico,.tela-erro > *";
  // Na tela de erro o apagão cobre o fundo: lá os objetos ficam escondidos e não respondem.
  const livre = (alvo) => document.body.dataset.area !== "erro" && !(alvo && alvo.closest && alvo.closest(PAGINA));
  const achar = (x, y) => { for (let i = objetos.length - 1; i >= 0; i--) { const o = objetos[i]; if (Math.hypot(o.x - x, o.y - y) < o.raio + 8) return o; } return null; };
  let pego = null, rastro = [], inicio = null;
  document.addEventListener("pointerdown", (ev) => {
    if (!livre(ev.target) || ev.button > 0) return;
    const o = achar(ev.clientX, ev.clientY);
    if (!o) return;
    ev.preventDefault();                       // sem selecionar texto nem rolar enquanto segura
    pego = o; o.pego = true; rastro = [[ev.clientX, ev.clientY, performance.now()]]; inicio = rastro[0];
  });
  addEventListener("pointermove", (ev) => {
    if (!pego) {
      if (ponteiroFino) raiz.classList.toggle("parede-mao", livre(ev.target) && Boolean(achar(ev.clientX, ev.clientY)));
      return;
    }
    pego.x = ev.clientX; pego.y = ev.clientY;
    rastro.push([ev.clientX, ev.clientY, performance.now()]);
    if (rastro.length > 6) rastro.shift();
  }, { passive: true });
  addEventListener("pointerup", (ev) => {
    if (!pego) return;
    const o = pego;
    pego = null; o.pego = false;
    const agora = performance.now();
    const andou = Math.hypot(ev.clientX - inicio[0], ev.clientY - inicio[1]);
    if (andou < 6 && agora - inicio[2] < 350) { desfazer(o); return; }   // clique: desfaz em faíscas
    const [x0, y0, t0] = rastro[0];
    const dt = Math.max(0.016, (agora - t0) / 1000);
    o.vx = Math.max(-2600, Math.min(2600, (ev.clientX - x0) / dt));   // impulso do arremesso
    o.vy = Math.max(-2600, Math.min(2600, (ev.clientY - y0) / dt));
    o.va = o.vx / 300;
  });

  // No modo leve, o fundo para quando ninguém mexe por 8 segundos (fica o último quadro) e volta no primeiro toque,
  // rolagem ou movimento do ponteiro: é enfeite, e parado não gasta bateria.
  let antes = performance.now(), anotado = 0, mexeu = performance.now(), parado = false;
  const acordar = () => {
    mexeu = performance.now();
    if (parado) { parado = false; antes = mexeu; requestAnimationFrame(quadroParede); }
  };
  // resize também: mudar o tamanho do canvas apaga o desenho, e um fundo parado ficaria vazio.
  for (const evento of ["pointerdown", "pointermove", "scroll", "keydown", "resize", "mw-leve"]) addEventListener(evento, acordar, { passive: true });
  function quadroParede(agora) {
    if (leveAgora() && agora - mexeu > 8000 && !pego && !particulas.length && !choques.length) { parado = true; return; }
    requestAnimationFrame(quadroParede);
    if (document.hidden) return;
    // Modo leve: ~20 quadros por segundo com tudo flutuando devagar (no máximo 18 px/s, não se nota), ~30 quando
    // alguém arremessa ou desfaz um objeto.
    if (leveAgora() && agora - antes < (pego || particulas.length || choques.length ? 31 : 48)) return;
    const dt = Math.min(0.05, (agora - antes) / 1000);
    antes = agora;
    ctx.clearRect(0, 0, W, H);
    for (const o of [...objetos]) {
      if (!o.pego) {
        o.vx *= Math.pow(0.55, dt); o.vy *= Math.pow(0.55, dt);           // o arremesso perde força...
        const vel = Math.hypot(o.vx, o.vy);
        if (vel < 14) { o.vx += aleat(-6, 6) * dt; o.vy += aleat(-6, 6) * dt; }   // ...e volta a flutuar
        o.x += o.vx * dt; o.y += o.vy * dt; o.a += o.va * dt; o.va *= Math.pow(0.7, dt);
        const bateu = (o.x < o.raio && o.vx < 0) || (o.x > W - o.raio && o.vx > 0) || (o.y < o.raio && o.vy < 0) || (o.y > H - o.raio && o.vy > 0);
        if (bateu && o.alfa >= 1) {
          if (vel > 1400) { desfazer(o); continue; }                       // batida forte na borda: desfaz
          if (o.x < o.raio || o.x > W - o.raio) o.vx *= -0.7;
          if (o.y < o.raio || o.y > H - o.raio) o.vy *= -0.7;
        }
        if (o.alfa < 1) o.alfa = Math.min(1, o.alfa + dt * 0.8);
      }
      ctx.save();
      ctx.globalAlpha = 0.55 * o.alfa + (o.pego ? 0.35 : 0);
      ctx.translate(o.x, o.y); ctx.rotate(o.a);
      const k = o.pego ? 1.18 : 1;
      ctx.drawImage(o.s.canvas, -40 * k, -40 * k, 80 * k, 80 * k);
      ctx.restore();
    }
    for (let i = particulas.length - 1; i >= 0; i--) {
      const p = particulas[i];
      p.vida -= dt;
      if (p.vida <= 0) { particulas.splice(i, 1); continue; }
      p.vx *= Math.pow(0.25, dt); p.vy = p.vy * Math.pow(0.25, dt) + 40 * dt;
      p.x += p.vx * dt; p.y += p.vy * dt;
      ctx.globalAlpha = Math.max(0, p.vida / p.max) * (Math.random() < 0.15 ? 0.3 : 1);   // pisca como faísca
      ctx.fillStyle = p.cor;
      ctx.fillRect(p.x - 1.2, p.y - 1.2, 2.4, 2.4);
    }
    for (let i = choques.length - 1; i >= 0; i--) {
      const c = choques[i];
      c.t -= dt;
      if (c.t <= 0) { choques.splice(i, 1); continue; }
      ctx.globalAlpha = c.t / 0.18;
      ctx.strokeStyle = c.cor; ctx.lineWidth = 1.5; ctx.shadowColor = c.cor; ctx.shadowBlur = 12;
      ctx.beginPath();
      for (let k = 0; k < 6; k++) { const a = (k / 6) * 6.28 + aleat(0, 0.6); raio(ctx, c.x, c.y, c.x + Math.cos(a) * 60, c.y + Math.sin(a) * 60, 6, 4); }
      ctx.stroke(); ctx.shadowBlur = 0;
    }
    ctx.globalAlpha = 1;
    if (agora - anotado < 250) return;          // mexer no DOM a cada quadro recalcula estilos: 4 vezes por segundo basta
    anotado = agora;
    const o0 = objetos.find((o) => o.alfa >= 1 && !o.pego);           // para a conferência automática achar um objeto
    tela.dataset.primeiro = o0 ? `${Math.round(o0.x)},${Math.round(o0.y)}` : "";
    tela.dataset.todos = objetos.filter((o) => o.alfa >= 1 && !o.pego).map((o) => `${Math.round(o.x)},${Math.round(o.y)}`).join(";");
  }
  requestAnimationFrame(quadroParede);

  /* ------------------------------------------------------------ hiperespaço na troca de abas */

  const tunel = el("canvas", "hiperespaco");
  tunel.setAttribute("aria-hidden", "true");
  document.body.append(tunel);
  let fimTunel = 0, pedidoTunel = 0, estrelas = [];
  function quadroTunel(agora) {
    const g = tunel.getContext("2d"), d = dprDe();
    const w = innerWidth, h = innerHeight, cx = w / 2, cy = h * 0.42;
    const resta = (fimTunel - agora) / 560;
    if (resta <= 0) { tunel.classList.remove("ligado"); pedidoTunel = 0; return; }
    g.setTransform(d, 0, 0, d, 0, 0);
    g.clearRect(0, 0, w, h);
    const vel = Math.sin(Math.min(1, 1 - resta) * Math.PI);        // acelera e freia: suave
    for (const s of estrelas) {
      s.z -= (0.9 + vel * 3.2) * 0.016;
      if (s.z <= 0.05) { s.z = 1; s.a = aleat(0, 6.28); }
      const r1 = (1 / s.z) * 40, r2 = (1 / (s.z + 0.05 + vel * 0.25)) * 40;
      g.globalAlpha = Math.min(1, (1 - s.z) * 1.4) * Math.min(1, resta * 2.2);
      g.strokeStyle = s.cor; g.lineWidth = 1 + (1 - s.z) * 1.6;
      g.beginPath(); g.moveTo(cx + Math.cos(s.a) * r2, cy + Math.sin(s.a) * r2); g.lineTo(cx + Math.cos(s.a) * r1, cy + Math.sin(s.a) * r1); g.stroke();
    }
    g.globalAlpha = 1;
    pedidoTunel = requestAnimationFrame(quadroTunel);
  }
  document.addEventListener("mw:troca-tela", () => {
    const d = dprDe();
    tunel.width = Math.round(innerWidth * d); tunel.height = Math.round(innerHeight * d);
    if (!estrelas.length) estrelas = Array.from({ length: leve ? 60 : 140 }, () => ({ a: aleat(0, 6.28), z: aleat(0.1, 1), cor: CORES[(Math.random() * 3) | 0] }));
    fimTunel = performance.now() + 560;
    tunel.classList.add("ligado");
    if (!pedidoTunel) pedidoTunel = requestAnimationFrame(quadroTunel);
  });
})();
