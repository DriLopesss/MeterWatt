/* MeterWatt: aplicativo com contas.
 *
 * Regras deste arquivo:
 * - Nada de innerHTML com dado vindo do servidor: tudo entra por textContent (função el()).
 * - O token da sessão fica num cookie HttpOnly que o JavaScript nem enxerga. Aqui só
 *   circula o token CSRF, enviado no cabeçalho X-CSRF-Token.
 * - As rotas ficam depois do "#": links de e-mail com token nunca chegam ao servidor
 *   nem aparecem em registros de acesso.
 */
"use strict";

const estado = { csrf: null, eu: null, info: null, medidores: [], periodo: {}, timers: [], rota: null };
const $ = (sel, raiz = document) => raiz.querySelector(sel);
const $$ = (sel, raiz = document) => Array.from(raiz.querySelectorAll(sel));
const semMovimento = matchMedia("(prefers-reduced-motion: reduce)").matches;

/* Trusted Types (a CSP do servidor exige): o navegador só aceita endereço de script criado por esta política,
 * e ela só cria os desta lista. Um script injetado não consegue carregar outro nem usar innerHTML com texto. */
const SCRIPTS_PERMITIDOS = new Set(["/sw.js", "/estatico/demonstracao.js"]);
const politicaTT = window.trustedTypes && window.trustedTypes.createPolicy
  ? window.trustedTypes.createPolicy("meterwatt", {
    createScriptURL: (endereco) => {
      if (SCRIPTS_PERMITIDOS.has(endereco)) return endereco;
      throw new TypeError(`Script fora da lista: ${endereco}`);
    },
  })
  : null;
const enderecoDeScript = (endereco) => (politicaTT ? politicaTT.createScriptURL(endereco) : endereco);

/* ------------------------------------------------------------------ utilidades */

function el(tag, attrs = {}, ...filhos) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const f of filhos.flat()) if (f !== null && f !== undefined && f !== false) n.append(f instanceof Node ? f : String(f));
  return n;
}

const fmt = {
  num: (v, casas = 0) => v == null ? "—" : Number(v).toLocaleString("pt-BR", { minimumFractionDigits: casas, maximumFractionDigits: casas }),
  reais: (v) => v == null ? "—" : Number(v).toLocaleString("pt-BR", { style: "currency", currency: "BRL" }),
  kwh: (v) => v == null ? "—" : `${fmt.num(v, v < 10 ? 2 : 1)} kWh`,
  quando: (iso) => {
    if (!iso) return "—";
    const d = new Date(iso);
    return d.toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  },
  relativo: (iso) => {
    const s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (s < 90) return "agora há pouco";
    if (s < 3600) return `há ${Math.round(s / 60)} min`;
    if (s < 86400) return `há ${Math.round(s / 3600)} h`;
    return `há ${Math.round(s / 86400)} dia(s)`;
  },
};

function numeroDigitado(texto) {
  if (texto == null || String(texto).trim() === "") return null;
  const n = Number(String(texto).replace(/\./g, "").replace(",", "."));
  return Number.isFinite(n) ? n : NaN;
}

function avisar(texto, ruim = false) {
  const a = $("#aviso");
  a.textContent = texto;
  a.classList.toggle("ruim", ruim);
  a.hidden = false;
  clearTimeout(avisar.t);
  avisar.t = setTimeout(() => { a.hidden = true; }, 4500);
}

function baixar(nome, conteudo, tipo) {
  const url = URL.createObjectURL(new Blob([conteudo], { type: tipo }));
  const a = el("a", { href: url, download: nome });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

/* ------------------------------------------------------------------ API */

class ErroApi extends Error {
  constructor(status, corpo) {
    super((corpo && corpo.erro) || "Não foi possível falar com o servidor. Confira a conexão e tente de novo.");
    this.status = status;
    this.codigo = corpo && corpo.codigo;
  }
}

/* Erros do app: vão para o servidor (erros_app.py) e aparecem no painel de operação. Sem cookie (não ligam o erro a
 * uma conta), só dos scripts do próprio site, no máximo 5 por página aberta e cada um uma vez. */
const errosDoApp = (() => {
  const vistos = new Set();
  let enviados = 0;
  function relatar(mensagem, arquivo, linha, coluna) {
    if (enviados >= 5 || !mensagem) return;
    let caminho = null;
    try {
      const u = new URL(arquivo, location.href);
      if (u.origin === location.origin) caminho = u.pathname;
    } catch { /* sem arquivo */ }
    if (!caminho || !/^\/(estatico\/[a-z0-9-]+\.js|sw\.js)$/.test(caminho)) return;     // extensão ou script de fora
    const chave = `${mensagem}|${caminho}|${linha}`;
    if (vistos.has(chave)) return;
    vistos.add(chave);
    enviados++;
    const rota = (location.hash.slice(1).split("/")[0] || "inicio").toLowerCase().slice(0, 30);   // nunca o token do link
    fetch("/api/erros-app", {
      method: "POST", credentials: "omit", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mensagem: String(mensagem).slice(0, 300), arquivo: caminho, linha: linha | 0, coluna: coluna | 0,
        rota: /^[a-z0-9-]*$/.test(rota) ? rota : "", versao: (estado.info && estado.info.versao) || "" }),
    }).catch(() => {});
  }
  addEventListener("error", (ev) => relatar(ev.message, ev.filename, ev.lineno, ev.colno));
  addEventListener("unhandledrejection", (ev) => {
    const r = ev.reason;
    if (r instanceof ErroApi) return;                    // resposta do servidor ou sem conexão: já aparece na tela
    const m = String((r && r.stack) || "").match(/(https?:\/\/[^\s)]+?):(\d+):(\d+)/);
    relatar(`Promessa sem tratamento: ${(r && r.message) || r}`, m ? m[1] : "", m ? +m[2] : 0, m ? +m[3] : 0);
  });
  return { relatar };
})();

const LEITURAS_DA_CASA = [/^\/api\/medidores(\/[A-Za-z0-9_-]+\/historico)?(\?|$)/, /^\/api\/(meta|fantasma|agora\/partes|relatorios)(\/|\?|$)/,
  /^\/api\/consumo\/(dias|horas)(\?|$)/];
const casaLeitura = (caminho) => LEITURAS_DA_CASA.some((r) => r.test(caminho));

async function api(metodo, caminho, dados, { cru = false } = {}) {
  const opcoes = { method: metodo, credentials: "same-origin", headers: { Accept: "application/json" } };
  // Vendo a casa de outra pessoa: as leituras do painel e do relatório vão com a casa escolhida (o servidor confere).
  if (metodo === "GET" && estado.casa && (estado.rota === "painel" || estado.rota === "relatorio") && casaLeitura(caminho)) {
    opcoes.headers["X-MW-Casa"] = String(estado.casa);
  }
  if (metodo !== "GET") {
    opcoes.headers["Content-Type"] = "application/json";
    opcoes.body = JSON.stringify(dados || {});
    if (estado.csrf) opcoes.headers["X-CSRF-Token"] = estado.csrf;
  }
  let r;
  try {
    r = await fetch(caminho, opcoes);
  } catch {
    throw new ErroApi(0, null);
  }
  if (cru && r.ok) return r;
  const corpo = await r.json().catch(() => null);
  if (!r.ok) {
    const erro = new ErroApi(r.status, corpo);
    if (erro.codigo === "sem_acesso" && estado.casa) {          // a dona tirou o acesso: volta para a própria casa
      estado.casa = null;
      lembrar("mw-casa", "");
      avisar("Você não tem mais acesso a essa casa.", true);
      carregarEu().then(() => ir("painel")).catch(() => {});
    } else if (erro.codigo === "sem_sessao" && estado.eu) {
      estado.eu = null;
      estado.csrf = null;
      avisar("A sessão terminou. Entre de novo.");
      ir("entrar");
    } else if (erro.codigo === "2fa_obrigatorio") {
      $("#faixa-2fa").hidden = false;
    }
    throw erro;
  }
  if (corpo && corpo.csrf) estado.csrf = corpo.csrf;
  return corpo;
}

/* Liga um formulário à API: desabilita o botão, mostra o erro no lugar certo. */
function formulario(form, enviar) {
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const erro = $(".erro", form);
    const botao = $("[type=submit]", form);
    erro.textContent = "";
    $$("[aria-invalid]", form).forEach((c) => c.removeAttribute("aria-invalid"));
    const vazio = $$("input[required]", form).find((c) => (c.type === "checkbox" ? !c.checked : !c.value.trim()));
    if (vazio) {
      vazio.setAttribute("aria-invalid", "true");
      vazio.focus();
      erro.textContent = vazio.type === "checkbox" ? "Marque as autorizações obrigatórias para continuar." : "Preencha este campo.";
      return;
    }
    botao.disabled = true;
    try {
      await enviar(Object.fromEntries(new FormData(form)), form);
    } catch (e) {
      erro.textContent = e.message;
    } finally {
      botao.disabled = false;
    }
  });
}

/* ------------------------------------------------------------------ rotas */

const ROTAS_PUBLICAS = new Set(["entrar", "cadastro", "enviado", "confirmar", "esqueci", "redefinir", "2fa"]);
const ROTAS_APP = new Set(["painel", "medidores", "aparelhos", "economia", "conta", "avisos", "plano", "pagamento-teste", "seguranca", "privacidade", "relatorio", "compartilhar", "integracao", "operacao"]);
// No celular, estas telas ficam dentro da aba "Conta".
const DENTRO_DE_CONTA = new Set(["conta", "seguranca", "privacidade", "plano", "avisos", "pagamento-teste", "compartilhar", "integracao", "operacao"]);
const ROTAS_INICIO = new Set(["inicio", "fila", "convite", "sair-da-fila"]);
const DOCUMENTOS = new Set(["politica", "termos", "excluir-conta"]);
const TITULOS = { entrar: "Entrar", cadastro: "Criar conta", painel: "Painel", medidores: "Medidores", seguranca: "Segurança",
  privacidade: "Privacidade", politica: "Política de privacidade", termos: "Termos de uso", "2fa": "Verificação",
  inicio: "Energia que você enxerga", fila: "Lista de espera", "sair-da-fila": "Sair da lista", aparelhos: "Aparelhos",
  avisos: "Avisos", plano: "Plano", relatorio: "Relatório do mês", compartilhar: "Compartilhar a casa", integracao: "Home Assistant", operacao: "Operação do servidor", "pagamento-teste": "Pagamento de teste", economia: "E se eu…?", conta: "Conta",
  "excluir-conta": "Excluir a conta" };

function ir(rota) {
  if (location.hash !== `#${rota}`) location.hash = rota;
  else mostrar();
}

function pararTimers() {
  estado.timers.forEach(clearInterval);
  estado.timers = [];
}

async function mostrar() {
  const [rotaBruta, token] = location.hash.replace(/^#\/?/, "").split("/");
  let rota = rotaBruta;
  if (rota === "convite") {            // link de convite: guarda o código e mostra a página inicial
    estado.convite = token;
    rota = "inicio";
  }
  const alvo = rota || (estado.eu ? "painel" : "inicio");
  pararTimers();
  fecharDialogos();
  $("#area-sem-conexao").hidden = !estado.semConexao;
  if (estado.semConexao) {           // abriu sem internet: não dá para saber se a conta está aberta
    document.body.dataset.tela = "sem-conexao";
    ["#area-publica", "#area-app", "#area-erro", "#area-inicio"].forEach((a) => { $(a).hidden = true; });
    demo.ligar(false);
    particulas.ligar(false);
    document.title = "Sem conexão | MeterWatt";
    estado.timers.push(setInterval(() => { if (!document.hidden && navigator.onLine) reconectar(); }, 20000));
    return;
  }

  // Para os enfeites (vitrine.js): só com uma conta de verdade aberta a vitrine mostra a casa real.
  document.body.dataset.conta = estado.eu && !window.MW_DEMONSTRACAO ? "sim" : "nao";
  let area;
  if (DOCUMENTOS.has(alvo)) area = estado.eu ? "app" : "publica";
  else if (ROTAS_PUBLICAS.has(alvo)) area = "publica";
  else if (ROTAS_APP.has(alvo)) area = "app";
  else if (ROTAS_INICIO.has(alvo)) area = "inicio";
  else area = "erro";

  if (area === "app" && !estado.eu) {
    if (alvo === "compartilhar" && token) conviteGuardado(token);   // volta ao convite depois de entrar
    return ir("entrar");
  }
  if (area === "publica" && estado.eu && alvo !== "confirmar" && alvo !== "redefinir") return ir("painel");

  document.body.dataset.tela = alvo;
  document.body.dataset.area = area;
  $("#area-publica").hidden = area !== "publica";
  $("#area-app").hidden = area !== "app";
  $("#area-erro").hidden = area !== "erro";
  $("#area-inicio").hidden = area !== "inicio";
  demo.ligar(alvo === "inicio");
  document.title = `${TITULOS[alvo] || "Página não encontrada"} | MeterWatt`;
  if (area === "erro") {
    $("#area-erro .botao").setAttribute("href", estado.eu ? "#painel" : "#inicio");
    $("#area-erro .botao").textContent = estado.eu ? "Voltar ao painel" : "Ir para o início";
    return;
  }

  const raiz = area === "app" ? $("#area-app") : area === "inicio" ? $("#area-inicio") : $("#area-publica");
  $$("section[data-rota]", raiz).forEach((s) => { s.hidden = s.dataset.rota !== alvo; });
  $$(".abas a").forEach((a) => {
    const atual = a.dataset.aba === alvo || (a.dataset.aba === "conta" && DENTRO_DE_CONTA.has(alvo))
      || (a.dataset.aba === "painel" && alvo === "relatorio");
    if (atual) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  if (estado.rota !== null && estado.rota !== alvo) $(area === "app" ? "#conteudo-app" : area === "inicio" ? "#conteudo-inicio" : "#conteudo").focus({ preventScroll: true });
  estado.rota = alvo;
  window.scrollTo({ top: 0 });
  particulas.ligar(area === "publica" || area === "inicio");

  const telas = { painel: telaPainel, medidores: telaMedidores, seguranca: telaSeguranca, privacidade: telaPrivacidade,
    aparelhos: telaAparelhos, avisos: telaAvisos, plano: telaPlano, "pagamento-teste": () => telaPagamentoTeste(token),
    economia: () => telaEconomia(token), conta: telaConta, relatorio: () => telaRelatorio(token), compartilhar: () => telaCompartilhar(token), integracao: telaIntegracao, operacao: telaOperacao,
    inicio: telaInicio, fila: () => telaFila(token), "sair-da-fila": () => { estado.tokenFila = token; },
    confirmar: () => confirmarEmail(token), redefinir: () => telaRedefinir(token), "2fa": tela2fa };
  if (DOCUMENTOS.has(alvo)) return mostrarDocumento(alvo, raiz);
  if (telas[alvo]) {
    try {
      await telas[alvo]();
    } catch (e) {
      if (e.codigo !== "sem_sessao" && e.codigo !== "2fa_obrigatorio") avisar(e.message, true);
    }
  }
}

/* ------------------------------------------------------------------ documentos */

function mostrarDocumento(nome, raiz) {
  const destino = $(`section[data-rota="${nome}"]`, raiz);
  destino.replaceChildren($(`#doc-${nome}`).content.cloneNode(true));
  const info = estado.info || {};
  const valores = { ...(info.retencao || {}), ...(info.contato || {}), termos_versao: info.termos_versao, privacidade_versao: info.privacidade_versao };
  $$("[data-info]", destino).forEach((s) => { if (valores[s.dataset.info] != null) s.textContent = valores[s.dataset.info]; });
  destino.append(el("p", { class: "rodape-form" }, el("a", { href: estado.eu ? "#privacidade" : "#entrar" }, "Voltar")));
}

/* ------------------------------------------------------------------ entrada e cadastro */

function forcaDaSenha(s) {
  if (!s) return 0;
  let pontos = 0;
  if (s.length >= 10) pontos++;
  if (s.length >= 14) pontos++;
  if (/[a-z]/.test(s) && /[A-Z]/.test(s)) pontos++;
  if (/\d/.test(s) && /[^A-Za-z0-9]/.test(s)) pontos++;
  if (new Set(s).size < 5) pontos = 1;
  return Math.max(1, Math.min(4, pontos));
}

async function depoisDeEntrar(resposta) {
  limparEconomia();
  push.servidor = null;
  if (resposta.etapa === "aguardando_2fa") return ir("2fa");
  estado.casa = null;
  await carregarEu();
  const convite = conviteGuardado();
  if (convite) { conviteGuardado(null); return ir(`compartilhar/${convite}`); }
  ir("painel");
  conferirNotificacoes().then(redesenharNotificacoes).catch(() => {});
}

async function carregarEu() {
  estado.eu = await api("GET", "/api/conta/eu");
  estado.csrf = estado.eu.csrf;
  $("#nome-usuario").textContent = estado.eu.nome;
  atualizarSino(estado.eu.avisos_nao_lidos);
  $("#faixa-2fa").hidden = !(estado.eu.exigir_2fa && !estado.eu.dois_fatores);
}

function ligarFormulariosPublicos() {
  $$(".ver-senha").forEach((b) => b.addEventListener("click", () => {
    const campo = b.previousElementSibling;
    const mostrar = campo.type === "password";
    campo.type = mostrar ? "text" : "password";
    b.textContent = mostrar ? "ocultar" : "ver";
    b.setAttribute("aria-label", mostrar ? "Ocultar senha" : "Mostrar senha");
  }));
  const senhaCadastro = $("#form-cadastro [name=senha]");
  senhaCadastro.addEventListener("input", () => { $("#form-cadastro .forca").dataset.nivel = forcaDaSenha(senhaCadastro.value); });

  formulario($("#form-entrar"), async (d, form) => {
    $(".reenviar", form).hidden = true;
    try {
      await depoisDeEntrar(await api("POST", "/api/conta/entrar", { email: d.email, senha: d.senha }));
      form.reset();
    } catch (e) {
      if (e.codigo === "email_nao_confirmado") $(".reenviar", form).hidden = false;
      throw e;
    }
  });
  $("#botao-reenviar").addEventListener("click", async () => {
    const email = $("#form-entrar [name=email]").value;
    try {
      const r = await api("POST", "/api/conta/reenviar", { email });
      $("#texto-enviado").textContent = r.mensagem;
      ir("enviado");
    } catch (e) { avisar(e.message, true); }
  });

  formulario($("#form-cadastro"), async (d, form) => {
    const aceites = {};
    ["termos", "privacidade", "consumo", "historico_longo", "novidades"].forEach((f) => { aceites[f] = !!d[f]; });
    if (d.senha.length < 10) throw new Error("A senha precisa ter pelo menos 10 caracteres.");
    const r = await api("POST", "/api/conta/cadastro", { nome: d.nome, email: d.email, senha: d.senha, aceites });
    form.reset();
    $("#texto-enviado").textContent = `${r.mensagem} Abra o link para ativar a conta.`;
    ir("enviado");
  });

  formulario($("#form-esqueci"), async (d, form) => {
    const r = await api("POST", "/api/conta/esqueci", { email: d.email });
    form.reset();
    $("#texto-enviado").textContent = r.mensagem;
    ir("enviado");
  });

  formulario($("#form-redefinir"), async (d, form) => {
    let r;
    try {
      r = await api("POST", "/api/conta/redefinir", { token: estado.tokenRedefinir, senha: d.senha });
    } catch (e) {
      if (e.codigo !== "link_invalido") throw e;
      form.reset();
      $("#texto-redefinir").textContent = e.message;
      $("#redefinir-sem-link").hidden = false;
      form.hidden = true;
      return;
    }
    form.reset();
    estado.eu = null;
    avisar(r.mensagem);
    ir("entrar");
  });

  formulario($("#form-2fa"), async (d, form) => {
    await depoisDeEntrar(await api("POST", "/api/conta/2fa", { codigo: d.codigo }));
    form.reset();
  });
}

// Confere o link assim que a página abre: quem abriu um link velho fica sabendo antes de digitar a senha nova.
async function telaRedefinir(token) {
  estado.tokenRedefinir = token;
  const form = $("#form-redefinir");
  const semLink = $("#redefinir-sem-link");
  const mostrarErro = (mensagem) => {
    $("#texto-redefinir").textContent = mensagem;
    semLink.hidden = false;
    form.hidden = true;
  };
  semLink.hidden = true;
  form.hidden = false;
  if (!token) return mostrarErro("Abra o link do e-mail \"Redefinir a senha do MeterWatt\". Se não tem esse e-mail, peça um.");
  try {
    await api("POST", "/api/conta/redefinir/conferir", { token });
    form.elements.senha.focus();
  } catch (e) {
    if (e.codigo === "link_invalido") mostrarErro(e.message);
  }
}

async function confirmarEmail(token) {
  const texto = $("#texto-confirmar");
  texto.textContent = "Um instante…";
  history.replaceState(null, "", "#confirmar");   // o token sai da barra de endereço
  try {
    const r = await api("POST", "/api/conta/confirmar", { token });
    texto.textContent = r.mensagem;
  } catch (e) {
    texto.textContent = e.message;
  }
}

async function tela2fa() {
  try {
    await api("GET", "/api/conta/2fa/etapa");
    $("#form-2fa [name=codigo]").focus();
  } catch {
    ir("entrar");
  }
}

async function sair() {
  if (window.MW_DEMONSTRACAO && !window.MW_DEMONSTRACAO_ARQUIVO) return sairDaDemonstracao();
  await desligarNotificacoesAoSair();
  try { await api("POST", "/api/conta/sair"); } catch { /* sai mesmo assim */ }
  estado.eu = null;
  estado.csrf = null;
  limparEconomia();          // o que foi ajustado no "E se eu…?" não passa para a próxima conta
  ir("entrar");
}

/* ------------------------------------------------------------------ painel */

/* O "relógio de luz": dígitos que viram quando o número muda. Serve ao painel, à página
 * inicial e ao "E se eu…?". `prefixo` aparece antes dos dígitos (ex.: "R$"). */
function criarVisor(caixa) {
  let atual = { texto: "", unidade: "", prefixo: "" };
  return {
    mostrar(texto, unidade, prefixo = "") {
      if (texto === atual.texto && unidade === atual.unidade && prefixo === atual.prefixo) return;
      const casas = $$(".digito", caixa);
      if (texto.length !== atual.texto.length || prefixo !== atual.prefixo || casas.length !== texto.length) {
        caixa.replaceChildren(
          ...(prefixo ? [el("span", { class: "relogio-prefixo" }, prefixo)] : []),
          ...[...texto].map((c) => el("span", { class: /[.,]/.test(c) ? "digito sinal" : "digito" }, el("span", {}, c))),
          el("span", { class: "relogio-unidade" }, unidade));
      } else {
        [...texto].forEach((c, i) => {
          if (c === atual.texto[i]) return;
          const velho = casas[i].lastElementChild;
          const novo = el("span", { class: semMovimento ? "" : "entra" }, c);
          if (semMovimento) { velho.replaceWith(novo); return; }
          $$(".sai", casas[i]).forEach((x) => x.remove());          // arrastando rápido, não acumula
          velho.className = "sai";
          casas[i].append(novo);
          setTimeout(() => velho.remove(), 450);
        });
        $(".relogio-unidade", caixa).textContent = unidade;
      }
      atual = { texto, unidade, prefixo };
      caixa.setAttribute("aria-label", `${prefixo} ${texto} ${unidade}`.trim());
    },
  };
}

const visor = criarVisor($("#visor-agora"));

function prepararEscolhaDeCasa() {
  const casas = (estado.eu && estado.eu.casas) || [];
  if (estado.casa == null) {
    const guardada = Number(lembrar("mw-casa"));
    if (guardada && casas.some((c) => c.dono_id === guardada)) estado.casa = guardada;
  }
  if (estado.casa && !casas.some((c) => c.dono_id === estado.casa)) estado.casa = null;
  $("#casa-escolha").hidden = !casas.length;
  const select = $("#casa-select");
  select.replaceChildren(el("option", { value: "" }, "Minha casa"), ...casas.map((c) => el("option", { value: c.dono_id }, `Casa de ${c.nome}`)));
  select.value = estado.casa ? String(estado.casa) : "";
  select.onchange = () => {
    estado.casa = select.value ? Number(select.value) : null;
    lembrar("mw-casa", select.value);
    estado.perfil = null;
    mostrar();
  };
  const leitura = !!estado.casa;
  document.body.classList.toggle("vendo-outra-casa", leitura);
  $("#casa-leitura").hidden = !leitura;
  const nome = leitura ? casas.find((c) => c.dono_id === estado.casa).nome : null;
  $('[data-rota="painel"] .relogio-rotulo').textContent = leitura ? `Casa de ${nome} agora` : "Sua casa agora";
}

async function telaPainel() {
  prepararEscolhaDeCasa();
  prepararCasa3d();
  // O formulário da meta já sai preenchido, antes de os números chegarem.
  const f = $("#form-preferencias");
  f.elements.meta_mensal_reais.value = estado.eu.meta_mensal_reais != null ? fmt.num(estado.eu.meta_mensal_reais, 2) : "";
  f.elements.tarifa_kwh.value = estado.eu.tarifa_kwh != null ? fmt.num(estado.eu.tarifa_kwh, 4) : "";
  f.elements.tarifa_kwh.placeholder = estado.eu.tarifa_padrao != null ? `padrão: ${fmt.num(estado.eu.tarifa_padrao, 2)}` : "ex.: 0,92";
  f.elements.ligacao.value = estado.eu.ligacao || "";
  await Promise.all([atualizarAgora(), atualizarMeta(), atualizarFantasma(), atualizarDias(),
    atualizarPerfil().catch(() => {}), atualizarFluxo().catch(() => {})]);
  if (!estado.casa) await atualizarEconomiaPainel().catch(() => {});
  else $("#bloco-economia").hidden = true;
  desenharConviteApp();
  estado.timers.push(setInterval(() => { if (!document.hidden) atualizarAgora().catch(() => {}); }, 2000));
  estado.timers.push(setInterval(() => { if (!document.hidden) atualizarFluxo().catch(() => {}); }, 5000));
  estado.timers.push(setInterval(() => {
    if (document.hidden) return;
    atualizarMeta().catch(() => {});
    atualizarPerfil().catch(() => {});
    atualizarDias().catch(() => {});            // a barra de hoje cresce ao longo do dia
    atualizarFantasma().then(() => (estado.casa ? null : atualizarEconomiaPainel())).catch(() => {});
  }, 60000));
}

async function atualizarAgora() {
  const r = await api("GET", "/api/medidores");
  estado.medidores = r.medidores;
  const vazio = r.medidores.length === 0;
  $("#painel-vazio").hidden = !vazio;
  $(".relogio").hidden = vazio;
  $(".grade-painel").hidden = vazio;
  if (vazio) return;
  // O total é o das entradas: um medidor de circuito mede uma parte do que a entrada já mede.
  const daCasa = r.medidores.filter((m) => m.papel !== "circuito");
  const online = daCasa.filter((m) => m.online && m.potencia != null);
  const total = online.reduce((s, m) => s + m.potencia, 0);
  if (estado.casa3d) estado.casa3d.definir(online.length ? total : 0, estado.faixa);
  const unidade = online.length && online.every((m) => m.unidade === "VA") ? "VA" : "W";
  const texto = online.length ? String(Math.round(total)) : "---";
  visor.mostrar(texto, unidade);
  $(".relogio").dataset.estado = online.length ? "ok" : "sem-sinal";
  const custoHora = online.reduce((s, m) => (m.custo_por_hora == null ? s : (s ?? 0) + m.custo_por_hora), null);
  // Para os enfeites (efeitos.js): a Faísca comenta e o disco do relógio gira nesta velocidade.
  document.dispatchEvent(new CustomEvent("mw:agora", { detail: { watts: online.length ? total : null, unidade, custoHora } }));
  const simulado = online.some((m) => m.simulado);
  $("#agora-sub").textContent = online.length
    ? `${custoHora != null ? `${fmt.reais(custoHora)} por hora neste ritmo` : "Informe a tarifa para ver em reais"}${simulado ? " (dados simulados)" : ""}`
    : "Nenhum medidor enviando leituras agora.";
  const kwh = daCasa.reduce((s, m) => s + m.kwh_hoje, 0);
  const custo = daCasa.reduce((s, m) => (m.custo_hoje == null ? s : (s ?? 0) + m.custo_hoje), null);
  $("#hoje-kwh").textContent = fmt.kwh(kwh);
  $("#hoje-custo").textContent = custo != null ? `${fmt.reais(custo)} até agora` : "Informe a tarifa para ver em reais";
}

const nomeDoMes = (mes) => new Date(`${mes}-15T12:00:00`).toLocaleDateString("pt-BR", { month: "long" });

/* O que a previsão da conta já inclui além da energia: a bandeira do mês (quando a ANEEL anunciou) e o
 * mínimo da ligação (quando a casa gasta menos que ele). */
function linhaDaConta(m) {
  const saida = [];
  if (m.minimo && m.minimo.aplicado) {
    saida.push(`O consumo previsto fica abaixo do mínimo da ligação (${m.minimo.kwh} kWh), então a conta cobra o mínimo.`);
  }
  const b = m.bandeira;
  if (b && b.informada) {
    saida.push(b.adicional > 0
      ? `Inclui a bandeira ${b.nome} de ${nomeDoMes(b.mes)}: ${fmt.reais(b.adicional)} a mais, fora os impostos sobre ela.`
      : `Bandeira de ${nomeDoMes(b.mes)}: ${b.nome}, sem acréscimo.`);
  }
  return saida;
}

async function atualizarMeta() {
  const m = await api("GET", "/api/meta");
  const bloco = $("#bloco-meta");
  const C = 2 * Math.PI * 50;
  const arco = (fracao) => `${Math.max(0, Math.min(1, fracao)) * C} ${C}`;
  bloco.dataset.status = m.status || "";
  const conta = $("#meta-conta");
  const extras = m.sem_tarifa ? [] : linhaDaConta(m);
  conta.textContent = extras.join(" ");
  conta.hidden = !extras.length;
  if (m.sem_tarifa) {
    $("#meta-projecao").textContent = "—";
    $("#meta-linha").textContent = "";
    $("#meta-mensagem").textContent = "Informe a tarifa da sua conta de luz para acompanhar o gasto em reais.";
    $(".anel-gasto", bloco).style.strokeDasharray = arco(0);
    $(".anel-projecao", bloco).style.strokeDasharray = arco(0);
    return;
  }
  $("#meta-projecao").textContent = fmt.reais(m.projecao);
  if (!m.meta) {
    $("#meta-linha").textContent = `previsão para o mês | ${fmt.reais(m.gasto_ate_agora)} até agora`;
    $("#meta-mensagem").textContent = "Defina quanto quer gastar no mês. A gente avisa quando o ritmo passar do combinado.";
    $(".anel-gasto", bloco).style.strokeDasharray = arco(0);
    $(".anel-projecao", bloco).style.strokeDasharray = arco(0);
    return;
  }
  $("#meta-linha").textContent = `previsão para o mês, de uma meta de ${fmt.reais(m.meta)}`;
  $(".anel-gasto", bloco).style.strokeDasharray = arco(m.gasto_ate_agora / m.meta);
  $(".anel-projecao", bloco).style.strokeDasharray = arco(m.projecao / m.meta);
  const dias = Math.ceil(m.dias_restantes);
  const mensagens = {
    ok: `No ritmo dos últimos dias, sobra ${fmt.reais(m.meta - m.projecao)}. Já foram ${fmt.reais(m.gasto_ate_agora)}.`,
    atencao: `Perto do limite: dá para gastar até ${fmt.reais(m.folga_diaria)} por dia nos ${dias} dias que faltam.`,
    acima: m.folga_diaria != null && m.folga_diaria > 0
      ? `Neste ritmo, passa ${fmt.reais(m.projecao - m.meta)} da meta. Para caber, o limite é ${fmt.reais(m.folga_diaria)} por dia (a média tem sido ${fmt.reais(m.media_diaria)}).`
      : `Neste ritmo, passa ${fmt.reais(m.projecao - m.meta)} da meta.`,
  };
  $("#meta-mensagem").textContent = mensagens[m.status] + (m.base_de_dias < 3 ? " A previsão melhora depois de alguns dias de medição." : "");
}

async function atualizarFantasma() {
  const f = await api("GET", "/api/fantasma");
  estado.fantasma = f;
  const caixa = $("#fantasma-conteudo");
  if (!f.disponivel) {
    caixa.replaceChildren(el("p", { class: "fantasma-texto" },
      "O que a casa gasta parada, com todo mundo dormindo. ", f.motivo || "Ainda sem dados suficientes."));
    return;
  }
  const fatia = f.fatia_do_consumo;
  const barra = el("i");
  caixa.replaceChildren(
    el("div", { class: "fantasma-numero" },
      el("p", { class: "valor-grande" }, `${fmt.num(f.watts)} ${f.estimado ? "VA" : "W"}`),
      el("p", { class: "valor-sub" }, "sempre ligados")),
    el("p", { class: "fantasma-texto" },
      f.custo_mes != null
        ? `Isso dá ${fmt.kwh(f.kwh_mes)} e ${fmt.reais(f.custo_mes)} por mês, ou ${fmt.reais(f.custo_ano)} por ano, sem ninguém usar nada.`
        : `Isso dá ${fmt.kwh(f.kwh_mes)} por mês sem ninguém usar nada.`),
    fatia != null ? el("div", {}, el("p", { class: "fantasma-texto" }, `${fmt.num(fatia * 100)}% de tudo o que a casa gastou na última semana.`),
      el("div", { class: "fantasma-fatia" }, barra)) : null,
    el("p", { class: "dica" }, `Base de ${f.noites} noite(s) medida(s)${f.estimado ? "; medidor só de corrente: valor estimado" : ""}.`),
  );
  requestAnimationFrame(() => { barra.style.width = `${Math.round((fatia || 0) * 100)}%`; });
}

async function atualizarDias() {
  const r = await api("GET", "/api/consumo/dias?dias=14");
  const caixa = $("#barras-dias");
  if (window.MWGraficos) window.MWGraficos.desenharUltimosDias(caixa, r);
  const total = r.dias.reduce((s, d) => s + d.kwh, 0);
  caixa.setAttribute("aria-label", `Consumo por dia nos últimos 14 dias: total de ${fmt.kwh(total)}`);
  // Resumo ao lado do "Hoje": ontem e a média dos últimos 7 dias completos.
  const completos = r.dias.slice(0, -1).filter((d) => d.kwh > 0);
  const ontem = r.dias[r.dias.length - 2];
  const semana = completos.slice(-7);
  const media = semana.length ? semana.reduce((s, d) => s + d.kwh, 0) / semana.length : null;
  $("#hoje-comparacao").replaceChildren(
    el("div", {}, el("dt", {}, "Ontem"), el("dd", {}, ontem && ontem.kwh > 0 ? fmt.kwh(ontem.kwh) : "—")),
    el("div", {}, el("dt", {}, "Média por dia"), el("dd", {}, media != null ? fmt.kwh(media) : "—")),
    el("div", {}, el("dt", {}, "Média em reais"), el("dd", {}, media != null && r.tarifa_kwh != null ? fmt.reais(media * r.tarifa_kwh) : "—")));
}

/* A casa em 3D em volta do número de agora. Fica guardado, neste aparelho, se a pessoa preferiu esconder. */
function prepararCasa3d() {
  if (!window.MWGraficos) return;
  if (!estado.casa3d) {
    estado.casa3d = new MWGraficos.CasaEm3D($("#casa-3d"), $(".relogio"), $("#visor-agora"));
    const ligada = lembrar("mw-casa-3d") !== "0";               // sem armazenamento (aba anônima): fica ligada
    const aplicar = (sim) => {
      $("#botao-3d").setAttribute("aria-pressed", String(sim));
      $(".relogio").classList.toggle("com-3d", sim);
      estado.casa3d.ligar(sim);
    };
    aplicar(ligada);
    $("#botao-3d").addEventListener("click", () => {
      const sim = $("#botao-3d").getAttribute("aria-pressed") !== "true";
      aplicar(sim);
      lembrar("mw-casa-3d", sim ? "1" : "0");
    });
  }
  requestAnimationFrame(() => { estado.casa3d.medir(); estado.casa3d.agendar(); });
}

const NOTAS_DO_FLUXO = {
  circuitos: "Cada circuito tem o seu medidor. O resto da casa é a entrada menos os circuitos.",
  imoveis: "Um medidor de entrada por imóvel. O número grande lá em cima soma todos.",
};

async function atualizarFluxo() {
  const r = await api("GET", "/api/agora/partes");
  const caixa = $("#fluxo"), nota = $("#fluxo-nota"), aviso = $("#fluxo-aviso");
  aviso.hidden = !r.aviso;
  aviso.textContent = r.aviso || "";
  if (!r.disponivel) {
    caixa.replaceChildren(el("p", { class: "fluxo-vazio" }, r.motivo));
    $("#fluxo-total").textContent = "";
    nota.textContent = "";
    return;
  }
  $("#fluxo-total").textContent = `${fmt.num(r.total)} ${r.unidade}${r.custo_por_hora != null ? `, ${fmt.reais(r.custo_por_hora)} por hora` : ""}`;
  window.MWGraficos.desenharFluxo(caixa, r);
  const aparelhos = r.partes.some((p) => p.tipo === "aparelho");
  const base = r.partes.some((p) => p.tipo === "base");
  const paraODetetive = el("a", { href: "#aparelhos" }, "Aparelhos");
  if (NOTAS_DO_FLUXO[r.fonte]) nota.replaceChildren(NOTAS_DO_FLUXO[r.fonte]);
  else if (r.fonte === "detetive") {
    nota.replaceChildren(aparelhos
      ? "Os aparelhos são palpites do Detetive: degraus de potência que ainda não desligaram. Sempre ligado é o mínimo das madrugadas."
      : "O Detetive não reconheceu nenhum aparelho ligado agora. Sempre ligado é o mínimo das madrugadas.");
  } else {
    nota.replaceChildren(base ? "Sempre ligado é o mínimo das madrugadas. " : "Com duas madrugadas medidas, aparece o que fica sempre ligado. ",
      "Para ver aparelho por aparelho, ligue o Detetive em ", paraODetetive, ".");
  }
}

// "das 19h às 20h", com a concordância da meia-noite e da 1h.
function deHoraEmHora(h) {
  const fim = (h + 1) % 24;
  const de = h === 0 ? "da meia-noite" : h === 1 ? "da 1h" : `das ${h}h`;
  const ate = fim === 0 ? "à meia-noite" : fim === 1 ? "à 1h" : `às ${fim}h`;
  return `${de} ${ate}`;
}

async function atualizarPerfil() {
  const r = await api("GET", "/api/consumo/horas?dias=14");
  estado.faixa = r.faixa;
  if (!window.MWGraficos) return;
  estado.perfil = estado.perfil || window.MWGraficos.criarPerfil($("#bloco-perfil"));
  estado.perfil.atualizar(r);
  const partes = [];
  const tipo = r.normal && r.normal.tipo === "fim_de_semana" ? "um fim de semana" : "um dia útil";
  if (r.comparacao) {
    // A comparação usa só as horas inteiras antes desta: a hora que está correndo fica de fora.
    const { hoje_kwh: hoje, normal_kwh: normal, horas } = r.comparacao;
    const dif = normal > 0 ? (hoje - normal) / normal : 0;
    const pct = Math.round(Math.abs(dif) * 100);
    const periodo = horas === r.hora_atual ? `Da meia-noite até as ${r.hora_atual}h` : `Nas ${horas} horas medidas até as ${r.hora_atual}h`;
    partes.push(pct < 5 ? `${periodo}, hoje está perto do normal de ${tipo}: ${fmt.kwh(hoje)}.`
      : `${periodo}, hoje gastou ${fmt.kwh(hoje)}: ${pct}% ${dif < 0 ? "abaixo" : "acima"} do normal de ${tipo} no mesmo horário.`);
  }
  if (r.pico) {
    partes.push(`O horário mais pesado costuma ser ${deHoraEmHora(r.pico.hora)}: ${fmt.kwh(r.pico.kwh)}`
      + (r.pico.custo_mes != null ? `, cerca de ${fmt.reais(r.pico.custo_mes)} por mês só nessa hora.` : "."));
  }
  if (!r.normal) partes.push("Com alguns dias de medição, aparece aqui o normal da casa para comparar com hoje.");
  $("#perfil-resumo").textContent = partes.join(" ");
}

function ligarPreferencias() {
  formulario($("#form-preferencias"), async (d) => {
    const meta = numeroDigitado(d.meta_mensal_reais);
    const tarifa = numeroDigitado(d.tarifa_kwh);
    if (Number.isNaN(meta) || Number.isNaN(tarifa)) throw new Error("Use só números, como 180 ou 0,92.");
    const ligacao = d.ligacao || null;
    await api("PUT", "/api/conta/preferencias", { meta_mensal_reais: meta, tarifa_kwh: tarifa, ligacao });
    estado.eu.meta_mensal_reais = meta;
    estado.eu.tarifa_kwh = tarifa;
    estado.eu.ligacao = ligacao;
    avisar("Meta, tarifa e ligação salvas.");
    await Promise.all([atualizarAgora(), atualizarMeta(), atualizarFantasma(), atualizarDias(),
      atualizarPerfil().catch(() => {}), atualizarFluxo().catch(() => {})]);
  });
}

/* ------------------------------------------------------------------ relatório do mês */

const SEMANA_CURTA = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"];
const diaDoMes = (iso) => `${iso.slice(8, 10)}/${iso.slice(5, 7)}`;

async function telaRelatorio(mes) {
  const lista = await api("GET", "/api/relatorios");
  const escolha = $("#rel-mes");
  const meses = lista.meses.length ? lista.meses : [{ mes: lista.atual, nome: "este mês" }];
  // Sem mês no endereço: o último mês fechado (no começo do mês, é o que interessa); se não há, o atual.
  const alvo = mes && /^\d{4}-\d{2}$/.test(mes) ? mes : (meses.find((m) => m.mes !== lista.atual) || meses[0]).mes;
  escolha.replaceChildren(...meses.map((m) => el("option", { value: m.mes, selected: m.mes === alvo }, m.nome)));
  if (!meses.some((m) => m.mes === alvo)) escolha.prepend(el("option", { value: alvo, selected: true }, alvo));
  escolha.onchange = () => ir(`relatorio/${escolha.value}`);
  $("#rel-imprimir").onclick = () => window.print();
  const r = await api("GET", `/api/relatorios/${alvo}`);
  estado.relatorio = r;
  $("#rel-planilha").onclick = () => baixarPlanilha(r);
  desenharRelatorio(r);
}

function desenharRelatorio(r) {
  const nome = r.nome.charAt(0).toUpperCase() + r.nome.slice(1);
  const casa = nomeDaCasa();
  $("#rel-titulo").textContent = casa ? `Casa de ${casa}: relatório de ${r.nome}` : `Relatório de ${r.nome}`;
  document.title = `Relatório de ${r.nome} | MeterWatt`;
  const aviso = $("#rel-aviso");
  const avisos = [];
  if (r.parcial) avisos.push("O mês ainda não acabou: os números vão até ontem, e o total inclui o que já foi medido hoje.");
  if (r.dias_medidos < r.dias.filter((d) => !r.parcial || d.dia < r.dias[r.dias.length - 1].dia).length) {
    avisos.push(`Dias medidos por inteiro: ${r.dias_medidos} de ${r.dias_no_mes}.`);
  }
  aviso.textContent = avisos.join(" ");
  aviso.hidden = !avisos.length;

  const variacao = r.anterior && r.anterior.variacao != null ? r.anterior.variacao : null;
  const numero = (rotulo, valor, sub) => el("div", { class: "rel-numero" }, el("dt", {}, rotulo), el("dd", {}, valor), sub ? el("dd", { class: "rel-sub" }, sub) : null);
  $("#rel-numeros").replaceChildren(
    numero("Consumo", fmt.kwh(r.kwh), r.parcial ? "até agora" : `${r.dias_no_mes} dias`),
    numero("Custo estimado", r.custo != null ? fmt.reais(r.custo) : "—", r.bandeira ? `bandeira ${r.bandeira.nome}` : r.custo != null ? "energia × tarifa" : "informe a tarifa"),
    numero("Média por dia", r.media_dia != null ? fmt.kwh(r.media_dia) : "—", r.dias_medidos ? `${r.dias_medidos} dias medidos` : "sem dia inteiro medido"),
    numero(`Contra ${r.anterior ? r.anterior.nome.split(" de ")[0] : "o mês anterior"}`,
      variacao == null ? "—" : `${variacao > 0 ? "+" : variacao < 0 ? "−" : ""}${fmt.num(Math.abs(variacao) * 100, 0)}%`,
      variacao == null ? "precisa de 7 dias medidos em cada mês" : "na média por dia"));

  if (window.MWGraficos) window.MWGraficos.desenharDiasDoMes($("#rel-grafico"), r);
  $("#rel-legenda").textContent = [
    r.media_dia != null ? `Linha tracejada: a média, ${fmt.kwh(r.media_dia)} por dia medido.` : "",
    r.dias.some((d) => !d.inteiro && d.kwh > 0) ? "Barras só com contorno: dias com medição incompleta (o consumo de verdade foi maior)." : "",
  ].filter(Boolean).join(" ");
  $("#rel-tabela").replaceChildren(el("table", {},
    el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Dia"), el("th", { scope: "col" }, "kWh"), el("th", { scope: "col" }, "Custo"), el("th", { scope: "col" }, "Medido"))),
    el("tbody", {}, ...r.dias.map((d) => el("tr", {}, el("th", { scope: "row" }, `${SEMANA_CURTA[d.dia_da_semana]} ${diaDoMes(d.dia)}`),
      el("td", {}, fmt.num(d.kwh, 2)), el("td", {}, d.custo != null ? fmt.reais(d.custo) : "—"), el("td", {}, d.inteiro ? "inteiro" : "em parte"))))));

  const itens = [];
  if (r.mais_caro) itens.push(`O dia que mais gastou foi ${diaDoMes(r.mais_caro.dia)}, com ${fmt.kwh(r.mais_caro.kwh)}; o que menos gastou, ${diaDoMes(r.mais_barato.dia)}, com ${fmt.kwh(r.mais_barato.kwh)}.`);
  if (r.semana && r.semana.dia_util != null && r.semana.fim_de_semana != null) {
    itens.push(`Num dia útil, a casa gastou em média ${fmt.kwh(r.semana.dia_util)}; num dia de fim de semana, ${fmt.kwh(r.semana.fim_de_semana)}.`);
  }
  if (r.pico) itens.push(`O horário mais pesado foi das ${r.pico.hora}h às ${(r.pico.hora + 1) % 24}h: ${fmt.kwh(r.pico.kwh)} por dia, em média${r.tarifa_kwh != null ? `, cerca de ${fmt.reais(r.pico.kwh * r.tarifa_kwh * r.dias_medidos)} no mês` : ""}.`);
  if (r.fantasma) itens.push(`O consumo em espera foi de ${fmt.num(r.fantasma.watts, 0)} W, ${fmt.kwh(r.fantasma.kwh)} nos dias medidos${r.fantasma.fatia != null ? ` (${Math.round(r.fantasma.fatia * 100)}% do consumo)` : ""}.`);
  if (r.anterior) itens.push(`Em ${r.anterior.nome}, a média foi de ${fmt.kwh(r.anterior.media_dia)} por dia.`);
  if (!itens.length) itens.push("Com pelo menos um dia inteiro medido, aparecem aqui o dia mais caro, o horário mais pesado e o consumo em espera.");
  $("#rel-lista").replaceChildren(...itens.map((t) => el("li", {}, t)));

  $("#rel-aparelhos").hidden = !r.aparelhos.length;
  $("#rel-aparelhos-lista").replaceChildren(...r.aparelhos.map((a) => el("li", {}, el("strong", {}, a.nome),
    a.palpite ? ` (parece ${a.palpite})` : "", `: ${fmt.kwh(a.kwh)} em ${a.vezes} vez${a.vezes === 1 ? "" : "es"}`,
    a.custo != null ? `, ${fmt.reais(a.custo)}` : "")));
}

/* Planilha dos dias, montada aqui mesmo (funciona também na demonstração). Ponto e vírgula e vírgula decimal:
 * o Excel em português abre direto. */
function baixarPlanilha(r) {
  const n = (v, c) => (v == null ? "" : v.toFixed(c).replace(".", ","));
  const linhas = [["dia", "dia_da_semana", "kwh", "custo_reais", "medido_por_inteiro"].join(";"),
    ...r.dias.map((d) => [d.dia, SEMANA_CURTA[d.dia_da_semana], n(d.kwh, 3), n(d.custo, 2), d.inteiro ? "sim" : "não"].join(";"))];
  const arquivo = new Blob(["\ufeff" + linhas.join("\r\n") + "\r\n"], { type: "text/csv;charset=utf-8" });
  const a = el("a", { href: URL.createObjectURL(arquivo), download: `meterwatt-${r.mes}.csv` });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

/* ------------------------------------------------------------------ medidores */

async function telaMedidores() {
  await desenharMedidores();
  desenharQualidade().catch(() => {});
  let voltas = 0;
  estado.timers.push(setInterval(() => {
    if (document.hidden || $(".renomear:not([hidden])")) return;
    voltas++;
    desenharMedidores(true).then(() => {
      if (voltas % 3) return;
      // A cada 9 s, o gráfico das últimas 2 horas anda junto com os números.
      $$("#lista-medidores .medidor").forEach((cartao) => {
        const id = cartao.dataset.id;
        if ((estado.periodo[id] || "2h") === "2h") desenharGrafico($(".grafico-linha", cartao), id, "2h");
      });
    }).catch(() => {});
  }, 3000));
}

async function desenharMedidores(soNumeros = false) {
  const r = await api("GET", "/api/medidores");
  estado.medidores = r.medidores;
  const lista = $("#lista-medidores");
  $("#medidores-dica").hidden = !r.medidores.some((m) => m.simulado);
  if (!r.medidores.length) {
    lista.replaceChildren(el("div", { class: "vazio" }, el("h2", {}, "Nenhum medidor por aqui"),
      el("p", {}, "Toque em Adicionar medidor para receber o código de pareamento. Leva menos de um minuto."),
    ));
    return;
  }
  if (soNumeros && lista.children.length === r.medidores.length && r.medidores.every((m, i) => lista.children[i].dataset.id === m.id)) {
    r.medidores.forEach((m, i) => preencherMedidas(lista.children[i], m));
    return;
  }
  lista.replaceChildren(...r.medidores.map(cartaoMedidor));
}

// O que o firmware manda em "erro_sensor" (pzem_modbus.h), dito para quem está na bancada.
const ERROS_DO_SENSOR = {
  sem_resposta: "O PZEM não respondeu. Ele só responde com os bornes de tensão ligados na rede; com a rede ligada, confira 5V, GND, TX → GPIO16 e RX → GPIO17 pelo conversor de nível.",
  resposta_incompleta: "A resposta do PZEM chegou cortada: mau contato ou fio solto na serial. Use fios curtos e GND comum.",
  crc_invalido: "A resposta do PZEM chegou com defeito (ruído ou nível de tensão). Confira o conversor de nível, o GND comum e fios curtos.",
  endereco_errado: "Respondeu um PZEM com outro endereço. Com um módulo só, deixe PZEM_ENDERECOS {0xF8} no config.h.",
  funcao_errada: "O módulo respondeu outra coisa. Confira se é um PZEM-004T v3.0 (o v1 usa outro protocolo).",
  excecao_modbus: "O PZEM recusou o pedido. Confira se é um PZEM-004T v3.0 (o v1 usa outro protocolo).",
  fora_da_faixa: "O PZEM mandou números que ele não consegue medir: desconfie da leitura e confira a ligação da rede.",
  enderecos_invalidos: "O config.h tem endereços de PZEM repetidos ou fora de 1 a 247 (PZEM_ENDERECOS).",
};
function explicarErroSensor(codigo) {
  return ERROS_DO_SENSOR[codigo] || (codigo ? `Código do medidor: ${codigo}.` : "");
}

/* Verificação do medidor: dez conferências num cilindro 3D que gira sozinho (arraste ou use as setas).
 * Cada face diz o que está bem e o que conferir. Para leitores de tela é uma lista comum, na mesma ordem. */
function verificacoesDo(m) {
  const n = (v, c = 0) => fmt.num(v, c);
  const v = m.tensao_v, fp = m.fp, hz = m.frequencia_hz, rssi = m.rssi;
  const nominal = v == null ? null : Math.abs(v - 127) < Math.abs(v - 220) ? 127 : 220;
  const faixa = nominal === 127 ? [117, 133, 110, 135] : [202, 231, 191, 233];
  const versao = (fw) => (fw || "").split(".").map(Number);
  const fwNovo = (() => { const [a, b] = versao(m.fw); return a > 3 || (a === 3 && b >= 6); })();
  const fases = m.fases || [];
  const esperadas = m.fases_esperadas || 1;
  return [
    ["Conexão", m.online ? ["ok", "Medindo agora"] : ["falha", m.segundos_desde_mensagem != null ? `Sem sinal há ${fmt.relativo(new Date(Date.now() - m.segundos_desde_mensagem * 1000)).replace(/^há /, "")}` : "Nunca mandou leitura"]],
    ["Sensor", m.sensor_ok === true ? ["ok", "PZEM respondendo"] : m.sensor_ok === false ? ["falha", m.erro_sensor || "sem leitura"] : ["sem", "Sem leitura ainda"]],
    ["Tensão", v == null ? ["sem", "—"] : v >= faixa[0] && v <= faixa[1] ? ["ok", `${n(v, 1)} V, faixa adequada`]
      : v >= faixa[2] && v <= faixa[3] ? ["atencao", `${n(v, 1)} V, faixa precária`] : ["falha", `${n(v, 1)} V, fora da faixa`]],
    ["Corrente", m.corrente_a == null ? ["sem", "—"] : ["ok", `${n(m.corrente_a, 2)} A`]],
    ["Fator de potência", fp == null ? ["sem", "—"] : fp >= 0.92 ? ["ok", `${n(fp, 2)}, bom`] : ["atencao", `${n(fp, 2)}, baixo`]],
    ["Frequência", hz == null ? ["sem", "—"] : Math.abs(hz - 60) <= 0.5 ? ["ok", `${n(hz, 1)} Hz`] : ["atencao", `${n(hz, 1)} Hz, fora do normal`]],
    ["Wi-Fi", rssi == null ? ["sem", "—"] : rssi >= -67 ? ["ok", `${rssi} dBm, forte`] : rssi >= -80 ? ["atencao", `${rssi} dBm, fraco`] : ["falha", `${rssi} dBm, muito fraco`]],
    ["Fases", fases.some((f) => !f.ok) ? ["falha", `fase ${fases.filter((f) => !f.ok).map((f) => f.fase).join(" e ")} sem leitura`]
      : Math.max(1, fases.length) < esperadas ? ["atencao", `mede ${Math.max(1, fases.length)} de ${esperadas}`] : ["ok", `${Math.max(1, fases.length)} medida${fases.length > 1 ? "s" : ""}`]],
    ["Firmware", !m.fw || m.fw === "simulador" ? ["sem", m.fw || "—"] : fwNovo ? ["ok", `versão ${m.fw}`] : ["atencao", `${m.fw}: atualize para 3.6`]],
    ["Segurança", m.credencial_propria ? ["ok", "senha só deste medidor"] : ["atencao", "senha da bancada (rede de casa)"]],
  ].map(([nome, [estadoV, texto]]) => ({ nome, estado: estadoV, texto }));
}
const ROTULO_VERIFICACAO = { ok: "ok", atencao: "atenção", falha: "falha", sem: "sem dado" };
const giroDoCilindro = new WeakMap();
function desenharVerificacao(caixa, m) {
  if (!caixa) return;
  const itens = verificacoesDo(m);
  let g = giroDoCilindro.get(caixa);
  if (!g) {
    const lista = el("ul", { class: "cilindro" });
    const palco = el("div", { class: "cilindro-palco" }, lista);
    const resumo = el("p", { class: "cilindro-resumo" });
    const girar = (passo) => { g.indice += passo; g.parado = Date.now() + 12000; posicionar(); };
    caixa.replaceChildren(
      el("h3", { class: "verificacao-titulo" }, "Verificação"),
      palco,
      el("div", { class: "cilindro-controles" },
        el("button", { type: "button", class: "discreto", "aria-label": "Conferência anterior", onclick: () => girar(-1) }, "‹"),
        resumo,
        el("button", { type: "button", class: "discreto", "aria-label": "Próxima conferência", onclick: () => girar(1) }, "›")));
    g = { lista, resumo, indice: 0, parado: 0, arrasto: null };
    giroDoCilindro.set(caixa, g);
    const n = itens.length, passoGraus = 360 / n;
    const posicionar = () => {
      lista.style.setProperty("--giro", `${(-g.indice * passoGraus).toFixed(2)}deg`);
      const frente = ((g.indice % n) + n) % n;
      [...lista.children].forEach((li, i) => li.classList.toggle("na-frente", i === frente));
    };
    g.posicionar = posicionar;
    // Arrastar para os lados gira; um toque sem arrastar não faz nada (a página continua rolando na vertical).
    palco.addEventListener("pointerdown", (ev) => { g.arrasto = { x: ev.clientX, indice: g.indice }; });
    palco.addEventListener("pointermove", (ev) => {
      if (!g.arrasto) return;
      const passos = Math.round((g.arrasto.x - ev.clientX) / 60);
      if (g.indice !== g.arrasto.indice + passos) { g.indice = g.arrasto.indice + passos; g.parado = Date.now() + 12000; posicionar(); }
    });
    ["pointerup", "pointercancel", "pointerleave"].forEach((t) => palco.addEventListener(t, () => { g.arrasto = null; }));
    caixa.addEventListener("pointerenter", () => { g.parado = Date.now() + 4000; });
    caixa.addEventListener("focusin", () => { g.parado = Date.now() + 12000; });
    if (!semMovimento) g.timer = setInterval(() => {
      if (!caixa.isConnected) { clearInterval(g.timer); return; }
      if (document.hidden || Date.now() < g.parado || caixa.matches(":hover")) return;
      g.indice++; posicionar();
    }, 2600);
    lista.style.setProperty("--raio", `${Math.round(78 / Math.tan(Math.PI / n))}px`);
    itens.forEach((_, i) => {
      const li = el("li", { class: "face-cilindro" }, el("span", { class: "face-nome" }), el("strong", { class: "face-texto" }), el("span", { class: "face-estado" }));
      li.style.setProperty("--angulo", `${(i * passoGraus).toFixed(2)}deg`);
      lista.append(li);
    });
    posicionar();
  }
  itens.forEach((it, i) => {
    const li = g.lista.children[i];
    if (!li) return;
    li.dataset.estado = it.estado;
    li.children[0].textContent = it.nome;
    li.children[1].textContent = it.texto;
    li.children[2].textContent = ROTULO_VERIFICACAO[it.estado];
  });
  const ok = itens.filter((it) => it.estado === "ok").length;
  const ruins = itens.filter((it) => it.estado === "falha").length;
  g.resumo.textContent = `${ok} de ${itens.length} ok${ruins ? `, ${ruins} com falha` : ""}`;
  caixa.dataset.estado = ruins ? "falha" : itens.some((it) => it.estado === "atencao") ? "atencao" : "ok";
}

function preencherMedidas(cartao, m) {
  cartao.dataset.online = m.online;
  cartao.dataset.sensor = m.sensor_ok === false ? "falha" : "ok";
  const estadoTexto = !m.online ? (m.segundos_desde_mensagem != null
      ? `Sem sinal. Última mensagem ${fmt.relativo(new Date(Date.now() - m.segundos_desde_mensagem * 1000))}.`
      : "Ainda não mandou nenhuma mensagem.")
    : m.sensor_ok === false ? `Medidor conectado, mas o sensor não deu leitura. ${explicarErroSensor(m.erro_sensor)}`
    : (m.fases || []).some((f) => !f.ok) ? `Medindo agora, sem a fase ${m.fases.filter((f) => !f.ok).map((f) => f.fase).join(" e ")}: o total está incompleto`
    : "Medindo agora";
  $(".medidor-estado", cartao).textContent = estadoTexto;
  const valores = {
    potencia: m.potencia != null ? `${fmt.num(m.potencia)} ${m.unidade}` : "—",
    tensao: m.tensao_v != null ? `${fmt.num(m.tensao_v, 1)} V` : "—",
    corrente: m.corrente_a != null ? `${fmt.num(m.corrente_a, 2)} A` : "—",
    fp: m.fp != null ? fmt.num(m.fp, 2) : "—",
    frequencia: m.frequencia_hz != null ? `${fmt.num(m.frequencia_hz, 1)} Hz` : "—",
    hoje: fmt.kwh(m.kwh_hoje),
    custo: m.custo_hoje != null ? fmt.reais(m.custo_hoje) : "—",
    sinal: m.rssi != null ? `${m.rssi} dBm` : "—",
  };
  Object.entries(valores).forEach(([k, v]) => { const dd = $(`[data-medida="${k}"]`, cartao); if (dd) dd.textContent = v; });
  desenharVerificacao($(".verificacao", cartao), m);
  desenharFases(cartao, m);
  const rec = $(".recuperacao", cartao);
  const r = m.recuperacao;
  if (r) {
    const hora = (iso) => new Date(iso).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
    const dia = new Date(r.de).toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit" });
    rec.textContent = `Sem conexão em ${dia}, das ${hora(r.de)} às ${hora(r.ate)}: o medidor guardou ${r.minutos} ${r.minutos === 1 ? "minuto" : "minutos"} `
      + "e mandou quando a conexão voltou."
      + (r.perdidos ? ` Antes disso, ${r.perdidos} ${r.perdidos === 1 ? "minuto não coube" : "minutos não couberam"} na memória (cabem 12 horas): a energia deles entrou junto, no primeiro minuto guardado.`
        : " Nada se perdeu.");
  }
  rec.hidden = !r;
}

const NOME_LIGACAO = { 1: "monofásica", 2: "bifásica", 3: "trifásica" };

/* Casa com duas ou três fases: cada fase do medidor e o aviso quando ele mede menos fases do que a ligação da casa. */
function desenharFases(cartao, m) {
  const caixa = $(".fases", cartao);
  const multi = Array.isArray(m.fases) && m.fases.length > 1;
  $('[data-medida="tensao"]', cartao).previousElementSibling.textContent = multi ? "Tensão (média)" : "Tensão";
  caixa.hidden = !multi;
  if (multi) {
    const linhas = m.fases.map((f) => (f.ok
      ? el("tr", {}, el("th", { scope: "row" }, `Fase ${f.fase}`), el("td", {}, `${fmt.num(f.tensao_v, 1)} V`),
        el("td", {}, `${fmt.num(f.corrente_a, 2)} A`), el("td", {}, `${fmt.num(f.potencia_w)} W`))
      : el("tr", { class: "fase-muda" }, el("th", { scope: "row" }, `Fase ${f.fase}`),
        el("td", { colspan: "3" }, "sem resposta: falta de energia nessa fase ou fio solto no sensor"))));
    $("tbody", caixa).replaceChildren(...linhas);
  }
  // Quantas fases ele mede, contra quantas a ligação informada tem (só medidor de entrada, com leitura).
  const aviso = $(".aviso-fases", cartao);
  const mede = multi ? m.fases.length : 1;
  const esperadas = m.fases_esperadas;
  let texto = "";
  if (esperadas && m.online && m.sensor_ok !== null && mede < esperadas) {
    texto = `A ligação da casa está como ${NOME_LIGACAO[esperadas]}, mas este medidor mede ${mede === 1 ? "1 fase" : `${mede} fases`}. `
      + "O consumo do que está ligado nas outras fases não entra no total. Para medir a casa inteira, é um PZEM por fase "
      + "(o eletricista confere como é a entrada).";
  } else if (esperadas && m.online && multi && mede > esperadas) {
    texto = `Este medidor mede ${mede} fases, mas a ligação da casa está como ${NOME_LIGACAO[esperadas]}. Confira o tipo de ligação no Painel, em "Ajustar" da meta.`;
  }
  aviso.textContent = texto;
  aviso.hidden = !texto;
}

function cartaoMedidor(m) {
  const medida = (chave, rotulo, destaque) => el("div", { class: destaque ? "destaque" : null }, el("dt", {}, rotulo), el("dd", { "data-medida": chave }, "—"));
  const canvas = el("div", { class: "grafico-linha", tabindex: "0", role: "img", "aria-label": `Gráfico de consumo de ${m.apelido}` });
  const periodo = estado.periodo[m.id] || "2h";
  const botoesPeriodo = ["2h", "24h", "7d"].map((p) => el("button", {
    type: "button", "aria-pressed": String(p === periodo),
    onclick: (ev) => {
      estado.periodo[m.id] = p;
      $$("button", ev.target.parentElement).forEach((b) => b.setAttribute("aria-pressed", String(b === ev.target)));
      desenharGrafico(canvas, m.id, p);
    },
  }, { "2h": "2 horas", "24h": "24 horas", "7d": "7 dias" }[p]));
  const campoNome = el("input", { value: m.apelido, maxlength: "40", "aria-label": "Nome do medidor" });
  const formNome = el("form", { class: "renomear", hidden: true, onsubmit: async (ev) => {
    ev.preventDefault();
    try {
      await api("PATCH", `/api/medidores/${encodeURIComponent(m.id)}`, { apelido: campoNome.value });
      avisar("Nome salvo.");
      await desenharMedidores();
    } catch (e) { avisar(e.message, true); }
  } }, campoNome, el("button", { class: "secundario", type: "submit" }, "Salvar nome"),
  el("button", { class: "discreto", type: "button", onclick: () => { formNome.hidden = true; } }, "Cancelar"));

  const entrada = m.papel === "circuito" ? estado.medidores.find((x) => x.id === m.dentro_de) : null;
  const cartao = el("article", { class: "medidor", "data-id": m.id },
    el("div", { class: "medidor-topo" },
      el("h2", {}, el("span", { class: "ponto", "aria-hidden": "true" }), m.apelido),
      m.papel === "circuito" ? el("span", { class: "etiqueta circuito" }, entrada ? `circuito de ${entrada.apelido}` : "circuito") : null,
      m.simulado ? el("span", { class: "etiqueta simulado" }, "simulado") : null,
      m.energia_estimada ? el("span", { class: "etiqueta estimado", title: "Medidor só de corrente: potência aparente e consumo estimado" }, "estimado") : null,
      el("span", { class: "medidor-id", title: "Identificador do medidor e versão do firmware" }, m.fw && m.fw !== "simulador" ? `${m.id} · firmware ${m.fw}` : m.id)),
    el("p", { class: "dica medidor-estado" }),
    el("section", { class: "verificacao", "aria-label": `Verificação de ${m.apelido}` }),
    el("dl", { class: "medidas" },
      medida("potencia", "Potência", true), medida("tensao", "Tensão"), medida("corrente", "Corrente"), medida("fp", "Fator de potência"),
      medida("frequencia", "Frequência"), medida("hoje", "Hoje"), medida("custo", "Custo hoje"), medida("sinal", "Sinal do Wi-Fi")),
    el("div", { class: "fases", hidden: true },
      el("table", {}, el("caption", {}, "Por fase"),
        el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Fase"), el("th", { scope: "col" }, "Tensão"),
          el("th", { scope: "col" }, "Corrente"), el("th", { scope: "col" }, "Potência"))),
        el("tbody")),
      el("p", { class: "dica" }, "A potência da casa é a soma das fases. Um aparelho de 220 V ligado entre duas fases aparece dividido entre elas.")),
    el("p", { class: "aviso-balanco aviso-fases", role: "status", hidden: true }),
    el("p", { class: "dica recuperacao", hidden: true }),
    el("div", { class: "grafico" }, el("div", { class: "periodos", role: "group", "aria-label": "Período do gráfico" }, botoesPeriodo), canvas),
    estado.medidores.length > 1 ? papelDoMedidor(m) : null,
    formNome,
    el("div", { class: "medidor-acoes" },
      el("button", { type: "button", class: "discreto", onclick: () => { formNome.hidden = false; campoNome.focus(); } }, "Renomear"),
      el("button", { type: "button", class: "discreto perigo", onclick: () => removerMedidor(m) }, "Remover")),
  );
  preencherMedidas(cartao, m);
  requestAnimationFrame(() => desenharGrafico(canvas, m.id, periodo));
  return cartao;
}

/* Entrada ou circuito: com mais de um medidor, cada um diz o que mede, para o total não somar a mesma
 * energia duas vezes (o medidor do ar-condicionado já está dentro do medidor da casa). */
function papelDoMedidor(m) {
  const entradas = estado.medidores.filter((x) => x.papel === "casa" && x.id !== m.id);
  const nome = `papel-${m.id}`;
  const selecao = entradas.length > 1
    ? el("select", { "aria-label": "Dentro de qual medidor de entrada", onchange: () => salvar("circuito") },
      entradas.map((e) => el("option", { value: e.id, selected: e.id === m.dentro_de }, e.apelido)))
    : null;
  async function salvar(papel) {
    const dados = { papel };
    if (papel === "circuito" && selecao) dados.dentro_de = selecao.value;
    try {
      await api("PATCH", `/api/medidores/${encodeURIComponent(m.id)}`, dados);
      avisar(papel === "casa" ? `${m.apelido} agora soma no total da conta.` : `${m.apelido} agora é um circuito: não soma de novo no total.`);
    } catch (e) { avisar(e.message, true); }
    await desenharMedidores();
  }
  const opcao = (valor, titulo, detalhe, ...extra) => el("label", { class: "papel-opcao" },
    el("input", { type: "radio", name: nome, value: valor, checked: m.papel === valor, onchange: () => salvar(valor) }),
    el("span", { class: "papel-texto" }, el("strong", {}, titulo), el("small", {}, detalhe), ...extra));
  return el("fieldset", { class: "papel" }, el("legend", {}, "O que este medidor mede"),
    opcao("casa", "A entrada de um imóvel", "Soma no total da conta."),
    entradas.length
      ? opcao("circuito", entradas.length === 1 ? `Um circuito dentro de ${entradas[0].apelido}` : "Um circuito dentro de",
        "Parte do que a entrada já mede: não soma de novo.", selecao)
      : null);
}

// A linha de potência de um medidor (graficos.js desenha). Guarda a última resposta para redesenhar
// na mesma hora quando a largura muda (girar o celular, abrir o menu).
const observadorLinha = new ResizeObserver((entradas) => {
  for (const e of entradas) {
    const caixa = e.target;
    if (caixa._historico && Math.abs(caixa.clientWidth - (caixa._largura || 0)) > 8 && window.MWGraficos) {
      caixa._largura = caixa.clientWidth;
      window.MWGraficos.desenharLinha(caixa, caixa._historico);
    }
  }
});

async function desenharGrafico(caixa, id, periodo) {
  let h;
  try { h = await api("GET", `/api/medidores/${encodeURIComponent(id)}/historico?periodo=${periodo}`); } catch { return; }
  if (!caixa.isConnected || !window.MWGraficos) return;
  caixa._historico = h;
  caixa._largura = caixa.clientWidth;
  window.MWGraficos.desenharLinha(caixa, h);
  observadorLinha.observe(caixa);
}

async function removerMedidor(m) {
  const ok = await confirmar({ titulo: `Remover ${m.apelido}?`,
    texto: "O medidor sai da sua conta e todas as leituras dele são apagadas. Para usar de novo, é só parear outra vez.",
    botao: "Remover medidor", semSenha: true });
  if (!ok) return;
  try {
    await api("DELETE", `/api/medidores/${encodeURIComponent(m.id)}`);
    avisar("Medidor removido.");
    await desenharMedidores();
  } catch (e) { avisar(e.message, true); }
}

async function abrirPareamento() {
  const d = $("#dialogo-parear");
  let r;
  try {
    r = await api("POST", "/api/medidores/codigo");
  } catch (e) {
    avisar(e.message, true);
    if (e.codigo === "limite_plano") ir("plano");
    return;
  }
  const antes = new Set(estado.medidores.map((m) => m.id));
  const fimCodigo = Date.now() + r.validade_s * 1000;
  $("#parear-codigo").textContent = r.codigo;
  const status = $("#parear-status");
  status.className = "parear-status";
  status.textContent = "Esperando o medidor…";
  d.showModal();
  const contar = () => {
    const s = Math.max(0, Math.round((fimCodigo - Date.now()) / 1000));
    $("#parear-tempo").textContent = s ? `Vale por mais ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : "Este código expirou. Feche e gere outro.";
    if (!s) clearInterval(relogio);
  };
  const relogio = setInterval(contar, 1000);
  contar();                    // sem esperar 1 s: o texto de um código anterior não aparece
  const consulta = setInterval(async () => {
    try {
      const s = await api("POST", "/api/medidores/codigo/situacao", { codigo: r.codigo });
      if (s.situacao === "pareado" && !s.novo) {
        // O código foi usado por um medidor que já estava na conta (o mesmo aparelho, ou o simulador com o mesmo --id).
        clearInterval(consulta);
        status.className = "parear-status";
        status.textContent = `Esse medidor já está pareado (${s.apelido}) e não houve mudanças. `
          + "Para adicionar outro medidor, gere um código novo e use no outro aparelho.";
        return;
      }
      if (s.situacao !== "pareado") return;
      const lista = await api("GET", "/api/medidores");
      const novo = lista.medidores.find((m) => !antes.has(m.id));
      if (novo) {
        clearInterval(consulta);
        status.className = "parear-status ok";
        status.textContent = `${novo.apelido} pareado!`;
        const entradas = lista.medidores.filter((m) => m.papel === "casa" && m.id !== novo.id);
        if (!entradas.length) { setTimeout(() => { if (d.open) d.close(); }, 1600); return; }
        perguntarPapel(d, novo, entradas);
      }
    } catch { /* tenta de novo */ }
  }, 3000);
  d.addEventListener("close", () => {
    clearInterval(relogio); clearInterval(consulta);
    $("#parear-papel").hidden = true;
    if (estado.rota === "medidores") desenharMedidores();
  }, { once: true });
}

/* Logo depois de parear o segundo medidor: ele mede outro imóvel ou um circuito de dentro da casa? */
function perguntarPapel(dialogo, novo, entradas) {
  const caixa = $("#parear-papel");
  const escolher = async (dados) => {
    try {
      await api("PATCH", `/api/medidores/${encodeURIComponent(novo.id)}`, dados);
    } catch (e) { avisar(e.message, true); }
    if (dialogo.open) dialogo.close();
  };
  caixa.replaceChildren(
    el("p", { class: "parear-pergunta" }, `O que o ${novo.apelido} mede?`),
    el("div", { class: "botoes" },
      ...entradas.map((e) => el("button", { type: "button", class: "secundario", onclick: () => escolher({ papel: "circuito", dentro_de: e.id }) },
        `Um circuito dentro de ${e.apelido}`)),
      el("button", { type: "button", class: "secundario", onclick: () => escolher({ papel: "casa" }) }, "A entrada de outro imóvel")),
    el("p", { class: "dica" }, "Um circuito (o ar-condicionado, a cozinha) já passa pelo medidor da entrada, então não soma de novo no total. Dá para mudar depois, em Medidores."));
  caixa.hidden = false;
  caixa.querySelector("button").focus();
}

/* ------------------------------------------------------------------ segurança */

async function telaSeguranca() {
  await carregarEu();
  desenharDoisFatores();
  await Promise.all([desenharPasskeys(), desenharSessoes()]);
}

/* ------------------------------------------------------------------ chaves de acesso (WebAuthn) */

const base64url = {
  bytes: (texto) => {
    const base = texto.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((texto.length + 3) % 4);
    return Uint8Array.from(atob(base), (c) => c.charCodeAt(0));
  },
  texto: (dados) => {
    let bin = "";
    new Uint8Array(dados).forEach((b) => { bin += String.fromCharCode(b); });
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  },
};

// Precisa de HTTPS (ou localhost): pelo IP da rede de casa, o navegador nem oferece.
const passkeyPossivel = () => !!(window.PublicKeyCredential && window.isSecureContext && navigator.credentials);

function erroDePasskey(e) {
  if (e instanceof ErroApi) return e.message;
  if (e && e.name === "NotAllowedError") return "Cancelado, ou o tempo acabou. Tente de novo quando quiser.";
  if (e && e.name === "InvalidStateError") return "Este aparelho já tem uma chave de acesso desta conta.";
  if (e && e.name === "SecurityError") return "O navegador recusou: abra o MeterWatt pelo endereço oficial (com HTTPS) e tente de novo.";
  return "Não deu para usar a chave de acesso neste aparelho.";
}

async function entrarComPasskey() {
  const erro = $("#erro-passkey");
  const botao = $("#botao-passkey");
  erro.textContent = "";
  botao.disabled = true;
  try {
    const o = await api("POST", "/api/conta/passkey/opcoes");
    const c = await navigator.credentials.get({ publicKey: {
      challenge: base64url.bytes(o.challenge), rpId: o.rpId, timeout: o.timeout, userVerification: o.userVerification, allowCredentials: [],
    } });
    const credencial = { id: c.id, type: c.type, response: {
      clientDataJSON: base64url.texto(c.response.clientDataJSON), authenticatorData: base64url.texto(c.response.authenticatorData),
      signature: base64url.texto(c.response.signature), userHandle: c.response.userHandle ? base64url.texto(c.response.userHandle) : null,
    } };
    await depoisDeEntrar(await api("POST", "/api/conta/passkey/entrar", { credencial }));
  } catch (e) {
    erro.textContent = erroDePasskey(e);
  } finally {
    botao.disabled = false;
  }
}

async function criarPasskey() {
  let opcoes = null;
  await confirmar({ titulo: "Criar chave de acesso", texto: "Depois da senha, o aparelho pede a digital, o rosto ou o PIN.",
    botao: "Continuar", pedirCodigo: !!estado.eu.dois_fatores,
    enviar: async (d) => { opcoes = await api("POST", "/api/conta/passkeys/opcoes", d); } });
  if (!opcoes) return;
  try {
    const c = await navigator.credentials.create({ publicKey: {
      ...opcoes,
      challenge: base64url.bytes(opcoes.challenge),
      user: { ...opcoes.user, id: base64url.bytes(opcoes.user.id) },
      excludeCredentials: opcoes.excludeCredentials.map((x) => ({ ...x, id: base64url.bytes(x.id) })),
    } });
    const transportes = typeof c.response.getTransports === "function" ? c.response.getTransports() : [];
    const credencial = { id: c.id, type: c.type, response: {
      clientDataJSON: base64url.texto(c.response.clientDataJSON), attestationObject: base64url.texto(c.response.attestationObject),
      transports: transportes,
    } };
    desenharPasskeys(await api("POST", "/api/conta/passkeys", { credencial }));
    avisar("Chave de acesso criada. Da próxima vez, entre com ela.");
  } catch (e) {
    avisar(erroDePasskey(e), true);
  }
}

async function desenharPasskeys(lista) {
  const r = lista || await api("GET", "/api/conta/passkeys");
  const possivel = passkeyPossivel();
  $("#passkey-indisponivel").hidden = possivel;
  $("#criar-passkey").hidden = !possivel;
  $("#criar-passkey").disabled = r.passkeys.length >= r.maximo;
  $("#lista-passkeys").replaceChildren(...(r.passkeys.length ? r.passkeys.map((k) => el("li", {},
    el("div", { class: "info" }, el("strong", {}, k.nome),
      el("small", {}, `Criada em ${fmt.quando(k.criada_em)}${k.ultimo_uso ? ` | último uso ${fmt.relativo(k.ultimo_uso)}` : " | ainda não usada"}${k.sincronizada ? " | sincronizada na nuvem do aparelho" : ""}`)),
    el("button", { class: "discreto perigo", type: "button", onclick: async () => {
      let nova = null;
      await confirmar({ titulo: `Apagar a chave "${k.nome}"?`, texto: "Ela para de servir para entrar. A senha continua valendo.",
        botao: "Apagar chave", pedirCodigo: !!estado.eu.dois_fatores,
        enviar: async (d) => { nova = await api("DELETE", `/api/conta/passkeys/${k.id}`, d); } });
      if (nova) { desenharPasskeys(nova); avisar("Chave de acesso apagada."); }
    } }, "Apagar")))
    : [el("li", { class: "dica" }, "Nenhuma chave de acesso ainda.")]));
}

function desenharDoisFatores(codigosNovos) {
  const caixa = $("#dois-fatores");
  const eu = estado.eu;
  if (codigosNovos) {
    caixa.replaceChildren(
      el("p", { class: "estado-2fa ligado" }, "Ativada"),
      el("p", {}, "Guarde estes códigos de backup num lugar seguro, fora do celular. Cada um serve uma vez, se você perder o aparelho. Eles não vão aparecer de novo."),
      el("ul", { class: "codigos-backup" }, codigosNovos.map((c) => el("li", {}, c))),
      el("div", { class: "botoes" },
        el("button", { class: "secundario", type: "button", onclick: () => baixar("meterwatt-codigos-de-backup.txt",
          `Códigos de backup do MeterWatt (${eu.email})\nCada código vale uma vez.\n\n${codigosNovos.join("\n")}\n`, "text/plain") }, "Baixar como texto"),
        el("button", { class: "primario", type: "button", onclick: () => desenharDoisFatores() }, "Já guardei")),
    );
    return;
  }
  if (eu.dois_fatores) {
    caixa.replaceChildren(
      el("p", { class: "estado-2fa ligado" }, "Ativada"),
      el("p", { class: "texto" }, `Além da senha, a entrada pede o código do aplicativo autenticador. Restam ${eu.codigos_backup_restantes} código(s) de backup.`),
      el("div", { class: "botoes" },
        el("button", { class: "secundario", type: "button", onclick: async () => {
          let novos = null;
          await confirmar({ titulo: "Gerar códigos de backup novos", texto: "Os códigos antigos param de valer.", botao: "Gerar códigos", pedirCodigo: true,
            enviar: async (d) => { novos = (await api("POST", "/api/conta/2fa/codigos", d)).codigos_backup; } });
          if (novos) desenharDoisFatores(novos);
        } }, "Gerar códigos de backup novos"),
        eu.exigir_2fa ? null : el("button", { class: "secundario perigo", type: "button", onclick: async () => {
          const dados = await confirmar({ titulo: "Desativar a verificação em duas etapas?", texto: "A conta fica protegida só pela senha.", botao: "Desativar", pedirCodigo: true,
            enviar: (d) => api("POST", "/api/conta/2fa/desativar", d) });
          if (!dados) return;
          avisar("Verificação em duas etapas desativada.");
          await carregarEu();
          desenharDoisFatores();
        } }, "Desativar")),
    );
    return;
  }
  caixa.replaceChildren(
    el("p", { class: "estado-2fa" }, "Desativada"),
    el("p", { class: "texto" }, "Com ela, quem descobrir a sua senha ainda precisa do seu celular para entrar. Funciona com Google Authenticator, Microsoft Authenticator, Authy, 2FAS e similares."),
    el("div", {}, el("button", { class: "primario", type: "button", onclick: iniciarDoisFatores }, "Ativar verificação em duas etapas")),
  );
}

async function iniciarDoisFatores() {
  let r;
  try { r = await api("POST", "/api/conta/2fa/iniciar"); } catch (e) { avisar(e.message, true); return; }
  const campo = el("input", { name: "codigo", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "7", class: "codigo-grande", required: true, "aria-label": "Código de 6 números" });
  const form = el("form", { class: "form-estreito", novalidate: true },
    el("label", {}, "Digite o código que aparece no aplicativo", campo),
    el("p", { class: "erro", role: "alert" }),
    el("div", { class: "botoes" }, el("button", { class: "primario", type: "submit" }, "Confirmar e ativar"),
      el("button", { class: "discreto", type: "button", onclick: () => desenharDoisFatores() }, "Cancelar")));
  formulario(form, async (d) => {
    const resp = await api("POST", "/api/conta/2fa/ativar", { codigo: d.codigo });
    await carregarEu();
    desenharDoisFatores(resp.codigos_backup);
    avisar("Verificação em duas etapas ativada.");
  });
  $("#dois-fatores").replaceChildren(
    el("div", { class: "ativacao" },
      el("img", { class: "qr", src: r.qr, alt: "QR code para o aplicativo autenticador" }),
      el("div", { class: "form-estreito" },
        el("p", {}, "1. No aplicativo autenticador, toque em adicionar e leia o QR code."),
        el("p", { class: "dica" }, "Não dá para ler? Digite esta chave:"),
        el("p", { class: "segredo" }, r.segredo),
        el("p", {}, "2. Confirme com o código de 6 números."),
        form)),
  );
  campo.focus();
}

const COMO_ENTROU = { senha: "Entrou com a senha", "senha+2fa": "Entrou com a senha e o código", passkey: "Entrou com chave de acesso" };

async function desenharSessoes() {
  const r = await api("GET", "/api/conta/sessoes");
  $("#encerrar-outras").hidden = r.sessoes.length < 2;
  $("#lista-sessoes").replaceChildren(...r.sessoes.map((s) => el("li", {},
    el("div", { class: "info" }, el("strong", {}, s.navegador || "Navegador desconhecido"),
      el("small", {}, `${COMO_ENTROU[s.metodo] || COMO_ENTROU.senha} | rede ${s.rede || "desconhecida"} | aberta em ${fmt.quando(s.criada_em)} | último uso ${fmt.relativo(s.ultimo_uso)}`)),
    s.atual ? el("span", { class: "atual" }, "Este aparelho")
      : el("button", { class: "discreto perigo", type: "button", onclick: async () => {
        try { await api("DELETE", `/api/conta/sessoes/${s.id}`); avisar("Sessão encerrada."); await desenharSessoes(); } catch (e) { avisar(e.message, true); }
      } }, "Encerrar"))));
}

function ligarSeguranca() {
  $("#criar-passkey").addEventListener("click", () => criarPasskey().catch((e) => avisar(erroDePasskey(e), true)));
  $("#entrar-passkey").hidden = !passkeyPossivel();
  $("#botao-passkey").addEventListener("click", entrarComPasskey);
  formulario($("#form-senha"), async (d, form) => {
    const r = await api("POST", "/api/conta/senha", d);
    form.reset();
    avisar(r.mensagem);
    await desenharSessoes();
  });
  $("#encerrar-outras").addEventListener("click", async () => {
    try {
      const r = await api("POST", "/api/conta/sessoes/encerrar-outras");
      avisar(`${r.encerradas} sessão(ões) encerrada(s).`);
      await desenharSessoes();
    } catch (e) { avisar(e.message, true); }
  });
}

/* ------------------------------------------------------------------ privacidade */

const NOMES_RETENCAO = {
  leituras_detalhadas_horas: ["Leituras de segundo a segundo", "horas"],
  consumo_5_minutos_dias: ["Consumo de 5 em 5 minutos", "dias"],
  consumo_5_minutos_dias_com_historico_longo: ["… com histórico longo autorizado", "dias"],
  atividade_da_conta_dias: ["Atividade da conta", "dias"],
  conta_nao_confirmada_dias: ["Conta que nunca confirmou o e-mail", "dias"],
  backup_copias: ["O que você apaga sai das cópias de segurança em até", "dias"],
};
const EVENTOS_DE_ALERTA = new Set(["login_falhou", "login_2fa_falhou", "cadastro_repetido", "pareamento_recusado", "login_codigo_backup",
  "login_2fa_bloqueado", "login_passkey_falhou", "passkey_suspeita"]);

async function telaPrivacidade() {
  const [p, a] = await Promise.all([api("GET", "/api/privacidade"), api("GET", "/api/privacidade/atividade")]);
  desenharAutorizacoes(p);
  $("#retencao").replaceChildren(...Object.entries(NOMES_RETENCAO).filter(([k]) => p.retencao[k] != null)
    .flatMap(([k, [nome, unidade]]) => [el("dt", {}, nome), el("dd", {}, `${p.retencao[k]} ${unidade}`)]));
  $("#atividade").replaceChildren(...a.atividade.map((ev) => el("li", {},
    el("time", { datetime: ev.quando }, fmt.quando(ev.quando)),
    el("span", { class: EVENTOS_DE_ALERTA.has(ev.evento) ? "alerta" : null }, ev.descricao, ev.detalhe ? ` (${ev.detalhe})` : "", ev.rede ? ` | rede ${ev.rede}` : ""))));
  $("#contato-encarregado").textContent = p.email_privacidade ? ` | Encarregado de dados: ${p.email_privacidade}` : "";
}

function desenharAutorizacoes(p) {
  $("#lista-autorizacoes").replaceChildren(...p.finalidades.map((f) => {
    const chave = el("button", {
      type: "button", class: "chave", role: "switch", "aria-checked": String(f.aceito), "aria-label": f.nome, disabled: !f.revogavel,
      onclick: async () => {
        const novo = !f.aceito;
        if (f.id === "consumo" && !novo) {
          const ok = await confirmar({ titulo: "Parar de guardar o consumo?", semSenha: true, botao: "Parar de guardar",
            texto: "Os medidores param de registrar leituras novas e o painel fica parado. O que já foi guardado continua até você apagar ou até passar o prazo. Dá para voltar a autorizar quando quiser." });
          if (!ok) return;
        }
        if (f.id === "aparelhos" && !novo) {
          const ok = await confirmar({ titulo: "Desligar o Detetive?", semSenha: true, botao: "Desligar e apagar",
            texto: "Tudo o que ele guardou é apagado agora: os aparelhos, os nomes que você deu e os horários em que cada um ligou. Ações do plano de economia ligadas a um aparelho continuam, mas sem a conferência por aparelho." });
          if (!ok) return;
        }
        try {
          desenharAutorizacoes(await api("PUT", `/api/privacidade/${f.id}`, { aceito: novo }));
          if (f.id === "consumo") estado.eu.consentimento_consumo = novo;
          limparEconomia();                       // os números do "E se eu…?" mudam com as autorizações
          avisar(novo ? "Autorização registrada." : "Autorização revogada.");
        } catch (e) { avisar(e.message, true); }
      },
    });
    return el("li", {},
      el("div", {}, el("h3", {}, f.nome), el("p", {}, f.descricao),
        el("small", {}, f.revogavel ? (f.desde ? `${f.aceito ? "Autorizado" : "Não autorizado"} em ${fmt.quando(f.desde)}` : "")
          : "Necessário para usar o serviço. Para sair, exclua a conta.")),
      chave);
  }));
}

function ligarPrivacidade() {
  $("#botao-exportar").addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    try {
      const r = await api("POST", "/api/privacidade/exportar", {}, { cru: true });
      const nome = (r.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/);
      baixar(nome ? nome[1] : "meterwatt-meus-dados.json", await r.text(), "application/json");
      avisar("Cópia dos dados baixada.");
    } catch (e) { avisar(e.message, true); } finally { ev.target.disabled = false; }
  });
  $("#botao-apagar-consumo").addEventListener("click", async () => {
    const dados = await confirmar({ titulo: "Apagar todo o consumo?", botao: "Apagar consumo", pedirCodigo: estado.eu.dois_fatores,
      texto: "Todas as leituras e totais de todos os medidores são apagados. Não tem como desfazer.",
      enviar: (d) => api("POST", "/api/privacidade/apagar-consumo", d) });
    if (dados) { avisar("Consumo apagado."); limparEconomia(); telaPrivacidade(); }
  });
  $("#botao-excluir-conta").addEventListener("click", async () => {
    const dados = await confirmar({ titulo: "Excluir a conta?", botao: "Excluir para sempre", pedirCodigo: estado.eu.dois_fatores, frase: true,
      texto: "A conta, os medidores, o consumo, as sessões e as autorizações são apagados agora. Os medidores param de enviar para cá. Se quiser, baixe uma cópia dos dados antes.",
      enviar: (d) => api("POST", "/api/privacidade/excluir-conta", d) });
    if (dados) {
      estado.eu = null;
      estado.csrf = null;
      avisar("Conta excluída. Até mais.");
      ir("entrar");
    }
  });
}

/* ------------------------------------------------------------------ avisos */

function atualizarSino(n) {
  const conta = $("#sino-conta");
  conta.hidden = !n;
  conta.textContent = n > 9 ? "9+" : String(n || "");
  $("#sino").setAttribute("aria-label", n ? `Avisos: ${n} não lido(s)` : "Avisos");
  // No app instalado, o número também aparece no ícone da tela inicial (quando o sistema deixa).
  if (window.MW_DEMONSTRACAO) return;
  try {
    if (n && navigator.setAppBadge) navigator.setAppBadge(n).catch(() => {});
    else if (!n && navigator.clearAppBadge) navigator.clearAppBadge().catch(() => {});
  } catch { /* sem suporte */ }
}

async function telaAvisos() {
  const [avisos] = await Promise.all([api("GET", "/api/avisos"), carregarNotificacoes()]);
  desenharAvisos(avisos);
  desenharNotificacoes();
  if (estado.eu.avisos_nao_lidos) {
    await api("POST", "/api/avisos/lidos");
    estado.eu.avisos_nao_lidos = 0;
    atualizarSino(0);
  }
}

function desenharAvisos(r) {
  $("#lista-avisos").replaceChildren(...(r.avisos.length ? r.avisos.map((a) => el("li", { class: a.lido ? null : "novo" },
    el("div", {}, el("h3", {}, a.titulo), el("p", {}, a.texto)),
    el("time", { datetime: a.quando }, fmt.quando(a.quando))))
    : [el("li", { class: "vazio-linha" }, "Nenhum aviso por enquanto. Quando um medidor cair, a meta apertar ou o consumo fugir do normal, aparece aqui.")]));
  const chave = (c, campo, rotulo) => el("div", { class: "canal" }, el("span", { "aria-hidden": "true" }, rotulo),
    el("button", { type: "button", class: "chave", role: "switch", "aria-checked": String(c[campo]), "aria-label": `${c.nome}: ${rotulo.toLowerCase()}`,
      onclick: async () => {
        try { desenharAvisos(await api("PUT", `/api/avisos/config/${c.tipo}`, { [campo]: !c[campo] })); } catch (e) { avisar(e.message, true); }
      } }));
  $("#avisos-config").replaceChildren(...r.config.map((c) => el("li", {},
    el("div", {}, el("h3", {}, c.nome), el("p", {}, c.descricao)),
    el("div", { class: "canais" }, chave(c, "por_push", "Notificação"), chave(c, "por_email", "E-mail")))));
}

/* O bloco "Notificações" da tela Avisos: como está neste aparelho e a lista dos aparelhos ligados. */
function desenharNotificacoes() {
  const caixa = $("#notificacoes-aqui");
  const s = push.servidor;
  const linhas = [];
  const botao = (texto, classe, acao) => el("button", { type: "button", class: classe, onclick: (ev) => acao(ev.currentTarget) }, texto);
  if (s && s.demonstracao) {
    linhas.push(el("p", {}, "Na demonstração, as notificações ficam desligadas: nada sai do seu navegador. No app de verdade, é aqui que você liga os avisos no celular."));
  } else if (s && !s.disponivel) {
    linhas.push(el("p", {}, "Este servidor ainda não foi configurado para mandar notificações. Os avisos continuam aparecendo aqui e por e-mail."));
  } else if (!push.suportado && app.ios && !app.instalado) {
    linhas.push(el("p", {}, "No iPhone e no iPad, as notificações chegam com o MeterWatt instalado na tela de início. Instale e ligue por lá."),
      el("div", { class: "botoes" }, botao("Como instalar", "secundario", () => $("#dialogo-instalar").showModal())));
  } else if (!push.suportado) {
    linhas.push(el("p", {}, "Este navegador não recebe notificações. No celular, use o Chrome no Android ou instale o app no iPhone."));
  } else if (push.inscricao) {
    linhas.push(el("p", { class: "estado-aparelho", "data-ligado": "" }, "Ligadas neste aparelho"),
      el("p", {}, "Os avisos chegam aqui mesmo com o app fechado. Escolha abaixo quais avisos viram notificação."),
      el("div", { class: "botoes" }, botao("Mandar um teste", "secundario", testarNotificacao), botao("Desligar neste aparelho", "discreto", desligarNotificacoes)));
  } else if (typeof Notification !== "undefined" && Notification.permission === "denied") {
    linhas.push(el("p", { class: "estado-aparelho" }, "Bloqueadas neste aparelho"),
      el("p", {}, app.instalado
        ? "As notificações do MeterWatt estão bloqueadas nas configurações do aparelho. Libere em Ajustes (ou Configurações), Notificações, MeterWatt, e volte aqui."
        : "O navegador bloqueou as notificações deste site. Libere nas permissões do site (o ícone ao lado do endereço) e volte aqui."));
  } else {
    linhas.push(el("p", { class: "estado-aparelho" }, "Desligadas neste aparelho"),
      el("p", {}, "Ligue para saber na hora quando um medidor ficar sem sinal, a meta apertar ou o consumo fugir do normal, mesmo com o app fechado."),
      el("div", { class: "botoes" }, botao("Ligar notificações", "primario", ligarNotificacoes)));
  }
  caixa.replaceChildren(...linhas);
  const aparelhos = (s && s.aparelhos) || [];
  const lista = $("#notificacoes-aparelhos");
  lista.hidden = !aparelhos.length;
  lista.replaceChildren(...aparelhos.map((a) => el("li", {},
    el("div", { class: "info" }, el("strong", {}, a.aparelho || "Aparelho"),
      el("small", {}, `Ligadas desde ${fmt.quando(a.desde).split(",")[0]}${a.ultimo_envio ? ` | última notificação ${fmt.relativo(a.ultimo_envio)}` : ""}`)),
    a.id === push.id ? el("span", { class: "atual" }, "Este aparelho")
      : el("button", { class: "discreto perigo", type: "button", onclick: () => removerAparelho(a) }, "Remover"))));
}

/* ------------------------------------------------------------------ Detetive de aparelhos */

async function telaAparelhos() {
  await desenharAparelhos();
  estado.timers.push(setInterval(() => { if (!document.hidden && !$("#aparelhos-conteudo form:not([hidden])")) desenharAparelhos().catch(() => {}); }, 15000));
}

async function desenharAparelhos() {
  const r = await api("GET", "/api/aparelhos");
  const caixa = $("#aparelhos-conteudo");
  if (!r.autorizado) {
    caixa.replaceChildren(el("div", { class: "vazio" },
      el("h2", {}, "O Detetive está desligado"),
      el("p", {}, "Saber qual aparelho ligou, e quando, revela mais da rotina da casa do que o consumo total. Por isso ele só funciona se você ligar, e tudo o que ele guardar é apagado quando você desligar."),
      el("button", { class: "primario", type: "button", onclick: async () => {
        try {
          await api("PUT", "/api/privacidade/aparelhos", { aceito: true });
          avisar("Detetive ligado. Os primeiros aparelhos aparecem depois de se repetirem 3 vezes.");
          await desenharAparelhos();
        } catch (e) { avisar(e.message, true); }
      } }, "Ligar o Detetive")));
    return;
  }
  if (!r.tem_medidor_compativel) {
    caixa.replaceChildren(el("div", { class: "vazio" }, el("h2", {}, "Esperando um medidor"),
      el("p", {}, "O Detetive precisa de um medidor de potência (PZEM) enviando leituras a cada 1 ou 2 segundos.")));
    return;
  }
  if (!r.aparelhos.length) {
    caixa.replaceChildren(el("div", { class: "vazio" }, el("h2", {}, "Observando a casa"),
      el("p", {}, r.em_estudo ? `${r.em_estudo} padrão(ões) em observação. Cada um aparece aqui depois de se repetir ${r.ciclos_para_aparecer} vezes.`
        : "Ainda não vimos nenhum aparelho ligar e desligar. Deixe o medidor funcionando por algumas horas.")));
    return;
  }
  caixa.replaceChildren(el("div", { class: "lista-aparelhos" }, r.aparelhos.map(cartaoAparelho)));
  if (r.em_estudo) caixa.append(el("p", { class: "dica" }, `Mais ${r.em_estudo} padrão(ões) em observação.`));
}

function cartaoAparelho(a) {
  const campo = el("input", { value: a.nome || "", maxlength: "40", placeholder: "ex.: Geladeira", "aria-label": "Nome do aparelho" });
  const form = el("form", { class: "renomear", hidden: true, onsubmit: async (ev) => {
    ev.preventDefault();
    try {
      await api("PATCH", `/api/aparelhos/${a.id}`, { nome: campo.value });
      avisar("Nome salvo.");
      await desenharAparelhos();
    } catch (e) { avisar(e.message, true); }
  } }, campo, el("button", { class: "secundario", type: "submit" }, "Salvar nome"),
  el("button", { class: "discreto", type: "button", onclick: () => { form.hidden = true; } }, "Cancelar"));
  const dado = (rotulo, valor) => el("div", {}, el("dt", {}, rotulo), el("dd", {}, valor));
  return el("article", { class: `aparelho${a.ligado_agora ? " ligado" : ""}` },
    el("div", { class: "medidor-topo" },
      el("h2", {}, el("span", { class: "ponto", "aria-hidden": "true" }), a.nome || `Aparelho de ${fmt.num(a.potencia_w)} W`),
      a.ligado_agora ? el("span", { class: "etiqueta ligado" }, "ligado agora") : null),
    !a.nome && a.palpite ? el("p", { class: "dica" }, `Pela potência e pelo tempo ligado, parece ${a.palpite}. É só um palpite: dê o nome certo.`) : null,
    el("dl", { class: "medidas" },
      dado("Potência", `${fmt.num(a.potencia_w)} W`),
      dado("Ligou na semana", `${a.vezes_na_semana} vez(es)`),
      dado("Fica ligado", a.duracao_media_min >= 90 ? `${fmt.num(a.duracao_media_min / 60, 1)} h`
        : a.duracao_media_min < 1 ? `${Math.round(a.duracao_media_min * 60)} s` : `${fmt.num(a.duracao_media_min, a.duracao_media_min < 10 ? 1 : 0)} min`),
      dado("Por mês", a.kwh_mes != null ? fmt.kwh(a.kwh_mes) : "—"),
      dado("Custo por mês", a.custo_mes != null ? fmt.reais(a.custo_mes) : "—"),
      dado("Última vez", a.ultima_vez ? fmt.relativo(a.ultima_vez) : "—")),
    form,
    el("div", { class: "medidor-acoes" },
      el("button", { type: "button", class: "discreto", onclick: () => { form.hidden = false; campo.focus(); } }, a.nome ? "Renomear" : "Dar um nome"),
      el("button", { type: "button", class: "discreto", onclick: async () => {
        const ok = await confirmar({ titulo: "Isso não é um aparelho?", semSenha: true, botao: "Esconder",
          texto: "O grupo some da lista. O consumo total da casa não muda." });
        if (!ok) return;
        try { await api("PATCH", `/api/aparelhos/${a.id}`, { oculto: true }); await desenharAparelhos(); } catch (e) { avisar(e.message, true); }
      } }, "Não é um aparelho")));
}

/* ------------------------------------------------------------------ E se eu…? (simulador de economia) */

/* Como a tela funciona:
 * - Cada "ideia" é uma ação que pode entrar no plano. As fórmulas estão em economia-calculo.js,
 *   as mesmas do servidor. A ideia lê os próprios parâmetros e sabe se já está no plano (`salva`).
 * - O que a pessoa ajusta fica em eco.valores, por chave. Assim a tela pode ser redesenhada
 *   inteira depois de salvar sem perder nada do que foi arrastado.
 * - O placar soma as ideias com economia, descontando a sobreposição de banho e posição verão,
 *   do mesmo jeito que o servidor soma o plano. */

const ECO_APARELHOS = [
  { nome: "Ar-condicionado", potencia_w: 900 },
  { nome: "Ferro de passar", potencia_w: 1100 },
  { nome: "Secador de cabelo", potencia_w: 1800 },
  { nome: "Aquecedor", potencia_w: 1500 },
];
const ECO_FONTES = { detetive: "medido pelo Detetive", medido: "medido nas madrugadas", tipico: "valor típico", ajustado: "ajustado por você",
  plano: "como no seu plano" };
const eco = { dados: null, valores: {}, extras: [], ideias: [], grupos: [], visor: null, timer: 0, anuncio: 0, ajustarAberto: false, nExtras: 0, nControles: 0 };

const limitar = (v, [min, max]) => Math.min(max, Math.max(min, v));
const limparNome = (nome) => String(nome || "").normalize("NFC").split(/\s+/).filter(Boolean).join(" ");
const chaveOutro = (nome) => `usar_menos:outro:${limparNome(nome).toLowerCase()}`;
const diaMes = (iso) => new Date(iso).toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit" });
const minutos = (m) => `${fmt.num(m, Number.isInteger(m) ? 0 : 1)} min`;
const chaveDe = (ideia) => (typeof ideia.chave === "function" ? ideia.chave() : ideia.chave);
const planoPorChave = (chave) => eco.dados.plano.find((a) => a.chave === chave) || null;
const emDinheiro = (kwh) => (eco.dados.tarifa_kwh != null ? fmt.reais(kwh * eco.dados.tarifa_kwh) : fmt.kwh(kwh));

function limparEconomia() {
  eco.valores = {};
  eco.extras = [];
  eco.dados = null;
}

function valorDe(chave, inicial) {
  if (!eco.valores[chave]) eco.valores[chave] = inicial();
  return eco.valores[chave];
}

async function telaEconomia(foco) {
  eco.visor = eco.visor || criarVisor($("#visor-economia"));
  aplicarEconomia(await api("GET", "/api/economia"));
  atualizarTarifaBranca().catch(() => { $("#tb-resultado").textContent = "Não deu para carregar a comparação agora."; });
  atualizarContasLuz().catch(() => {});
  const alvo = foco && $(`.eco-grupo[data-grupo="${CSS.escape(foco)}"]`);
  if (alvo) {
    alvo.scrollIntoView({ block: "start" });
    const primeiro = $("input, button", alvo);
    if (primeiro) primeiro.focus({ preventScroll: true });
  }
}

/* ---------- Conferir com a conta de luz */

/* Valor em reais ou kWh: "189,28", "1.234,56", "189.28" (um ponto com 1 ou 2 casas é vírgula) ou "182". */
function valorDigitado(texto) {
  const s = String(texto ?? "").trim().replace(/^R\$\s*/i, "");
  if (/^\d+\.\d{1,2}$/.test(s)) return Number(s);
  return numeroDigitado(s);
}

const SITUACAO_CONTA = {
  bate: ["confere", "O MeterWatt mediu quase o mesmo que a distribuidora cobrou."],
  perto: ["diferença pequena", "Diferença pequena: parte dela vem do horário da leitura no último dia."],
  diferente: ["diferença grande", "Diferença grande. Confira se todos os circuitos da casa passam pelo medidor, a calibração e os dias sem sinal."],
  pouca_medicao: ["pouca medição", ""],
};

async function atualizarContasLuz() {
  desenharContasLuz(await api("GET", "/api/contas-de-luz"));
}

function desenharContasLuz(r) {
  const data = (d) => d.split("-").reverse().slice(0, 2).join("/");
  const cartoes = r.contas.map((c) => {
    const [rotulo, frase] = SITUACAO_CONTA[c.situacao];
    const pct = c.diferenca != null ? `${c.diferenca > 0 ? "+" : "−"}${fmt.num(Math.abs(c.diferenca) * 100, 1)}%` : "—";
    const partes = [frase];
    if (c.situacao === "pouca_medicao") partes.push(`O MeterWatt mediu só ${Math.round(c.cobertura * 100)}% desse período: não dá para comparar.`);
    else if (c.cobertura < 0.995) partes.push(`Faltou medir ${Math.round((1 - c.cobertura) * 100)}% do período; completamos com a média dos dias medidos.`);
    if (c.estimado) partes.push("O medidor só de corrente estima o consumo, então a comparação é aproximada.");
    const usarTarifa = c.tarifa_efetiva != null && Math.abs((r.tarifa_kwh ?? 0) - c.tarifa_efetiva) > 0.00005;
    return el("article", { class: "cl-conta" },
      el("div", { class: "cl-topo" },
        el("span", { class: "cl-periodo" }, `${data(c.inicio)} a ${data(c.fim)} (${c.dias} dias)`),
        el("span", { class: `etiqueta cl-${c.situacao}` }, rotulo)),
      el("dl", { class: "cl-numeros" },
        el("div", {}, el("dt", {}, "Distribuidora"), el("dd", {}, fmt.kwh(c.kwh))),
        el("div", {}, el("dt", {}, "MeterWatt"), el("dd", {}, fmt.kwh(c.medido_ajustado ?? c.medido_kwh))),
        el("div", {}, el("dt", {}, "Diferença"), el("dd", {}, pct))),
      el("p", { class: "cl-frase" }, partes.filter(Boolean).join(" ")),
      c.tarifa_efetiva != null ? el("p", { class: "cl-frase" },
        `Você pagou ${fmt.reais(c.tarifa_efetiva)} por kWh nessa conta, contando impostos, bandeira e o resto (como a iluminação pública).`) : null,
      el("div", { class: "cl-acoes" },
        usarTarifa ? el("button", { type: "button", class: "secundario", onclick: async () => {
          try {
            const t = await api("POST", `/api/contas-de-luz/${c.id}/usar-tarifa`);
            estado.eu.tarifa_kwh = t.tarifa_kwh;
            avisar(`Pronto: as contas do app usam ${fmt.reais(t.tarifa_kwh)} por kWh.`);
            aplicarEconomia(await api("GET", "/api/economia"));
            await Promise.all([atualizarContasLuz(), atualizarTarifaBranca()]);
          } catch (e) { avisar(e.message, true); }
        } }, `Usar ${fmt.reais(c.tarifa_efetiva)} por kWh nas contas do app`) : null,
        el("button", { type: "button", class: "discreto perigo", onclick: async () => {
          try { await api("DELETE", `/api/contas-de-luz/${c.id}`); avisar("Conta apagada."); await atualizarContasLuz(); }
          catch (e) { avisar(e.message, true); }
        } }, "Apagar")));
  });
  $("#cl-lista").replaceChildren(...cartoes);
  if (!estado.clMostrada) { $("#cl-ajustar").open = !r.contas.length; estado.clMostrada = true; }
}

function ligarContasLuz() {
  formulario($("#form-conta-luz"), async (d, form) => {
    const kwh = valorDigitado(d.kwh), total = valorDigitado(d.total);
    if (Number.isNaN(kwh) || Number.isNaN(total)) throw new Error("Use só números, como 182 ou 189,28.");
    const c = await api("POST", "/api/contas-de-luz", { inicio: d.inicio, fim: d.fim, kwh, total });
    form.reset();
    $("#cl-ajustar").open = false;
    await atualizarContasLuz();
    avisar(SITUACAO_CONTA[c.situacao][0] === "confere" ? "Conta conferida: o medidor confere." : "Conta guardada. Veja a comparação.");
  });
}

/* ---------- Tarifa Branca: vale a pena? */

const POSTOS = [["fora", "Fora de ponta"], ["intermediario", "Intermediário"], ["ponta", "Ponta"]];

/* Preço digitado: "0,75", "0.75" ou "R$ 0,75". Preço por kWh não tem milhar, então o ponto é a vírgula. */
function precoDigitado(texto) {
  if (texto == null || String(texto).trim() === "") return null;
  let s = String(texto).trim().replace(/^R\$\s*/i, "");
  if (s.includes(",")) s = s.replace(/\./g, "").replace(",", ".");
  const n = Number(s);
  return Number.isFinite(n) ? n : NaN;
}

async function atualizarTarifaBranca() {
  desenharTarifaBranca(await api("GET", "/api/economia/tarifa-branca"));
}

function ligarTarifaBranca() {
  formulario($("#form-tarifa-branca"), async (d) => {
    const precos = Object.fromEntries(POSTOS.map(([k]) => [k, precoDigitado(d[k])]).concat([["convencional", precoDigitado(d.convencional)]]));
    if (Object.values(precos).some(Number.isNaN)) throw new Error("Use só números nos preços, como 0,75.");
    const r = await api("PUT", "/api/conta/tarifa-branca", { ponta_inicio: d.ponta_inicio || null, ...precos });
    desenharTarifaBranca(r);
    avisar(r.precos ? "Horário e preços salvos." : "Horário salvo.");
  });
}

function desenharTarifaBranca(r) {
  const G = window.MWGraficos;
  const form = $("#form-tarifa-branca");
  const hora = (texto) => (G ? G.horaCurta(texto) : texto);
  const faixa = (x) => `${hora(x.inicio)} às ${hora(x.fim)}`;
  // O formulário mostra o que está guardado.
  form.elements.ponta_inicio.value = r.ponta.exemplo ? "" : r.ponta.inicio;
  ["convencional", "fora", "intermediario", "ponta"].forEach((k) => {
    // Tabela de distribuidora tem preço com até 6 casas: mostra todas, para salvar de novo sem arredondar.
    form.elements[k].value = r.precos ? r.precos[k].toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 6 }) : "";
  });
  // Na primeira vez, o formulário já vem aberto se faltam os preços; depois, fica como a pessoa deixou.
  if (!estado.tbMostrada) { $("#tb-ajustar").open = !r.precos; estado.tbMostrada = true; }
  const resultado = $("#tb-resultado"), figura = $("#tb-figura"), tabela = $("#tb-tabela");
  const empate = $("#tb-empate"), aparelhos = $("#tb-aparelhos");
  empate.hidden = aparelhos.hidden = true;
  if (!r.disponivel) {
    resultado.textContent = r.motivo === "Nenhum medidor pareado."
      ? "Com o medidor pareado e alguns dias de medição, aqui aparece quanto a sua casa pagaria na Tarifa Branca."
      : `Para comparar, o MeterWatt precisa de alguns dias inteiros medidos. ${r.motivo}`;
    figura.hidden = true;
    tabela.replaceChildren();
    return;
  }
  const pct = (k) => `${Math.round(r.mes.percentual[k] * 100)}%`;
  const exemplo = r.ponta.exemplo ? " (usando 18h às 21h como exemplo: troque pelo horário da sua distribuidora)" : "";
  const partes = [];
  if (r.custo) {
    const d = r.custo.diferenca;
    partes.push(Math.abs(d) < 1
      ? `Na Tarifa Branca, a sua conta ficaria praticamente igual: ${fmt.reais(Math.abs(d))} de diferença por mês.`
      : `Na Tarifa Branca, a sua conta ficaria cerca de ${fmt.reais(Math.abs(d))} mais ${d > 0 ? "cara" : "barata"} por mês.`);
    partes.push(`${pct("ponta")} do que a casa gasta no mês cai na ponta (${faixa(r.ponta)})${exemplo}.`);
  } else {
    partes.push(`${pct("ponta")} do que a casa gasta no mês cai na ponta (${faixa(r.ponta)}) e ${pct("intermediario")} no intermediário${exemplo}.`);
    partes.push("Para saber se a Tarifa Branca compensa, informe os preços da sua distribuidora abaixo.");
  }
  partes.push(`A conta usa ${r.dias_medidos} dias medidos das últimas 4 semanas.`);
  resultado.textContent = partes.join(" ");

  figura.hidden = false;
  if (G) G.desenharTarifaBranca($("#tb-grafico"), r);
  const legenda = POSTOS.map(([k, nome]) => {
    const marca = el("span", { class: "legenda-barra", "aria-hidden": "true" });
    marca.style.setProperty("--cor", G ? G.COR_POSTO[k] : "currentColor");
    const quando = k === "ponta" ? faixa(r.ponta) : k === "intermediario" ? r.intermediario.map(faixa).join(" e ") : "as outras horas";
    return el("span", { class: "legenda-item" }, marca, `${nome}: ${quando}`);
  });
  $("#tb-legenda").replaceChildren(...legenda);

  // A tabela: kWh por mês de cada posto e, com os preços, quanto custa em cada modalidade.
  const comPreco = !!r.custo;
  const preco = (k) => fmt.reais(r.precos[k] * r.fator);
  const linhas = POSTOS.map(([k, nome]) => el("tr", {},
    el("th", { scope: "row" }, nome),
    el("td", {}, fmt.num(r.mes.kwh[k], 1)),
    comPreco ? el("td", { class: "tb-preco" }, preco(k)) : null,
    comPreco ? el("td", {}, fmt.reais(r.custo.postos[k])) : null));
  const total = (nome, kwh, precoTexto, custo, classe) => el("tr", { class: classe },
    el("th", { scope: "row" }, nome), el("td", {}, fmt.num(kwh, 1)),
    comPreco ? el("td", { class: "tb-preco" }, precoTexto) : null, comPreco ? el("td", {}, custo) : null);
  const corpo = el("tbody", {}, ...linhas,
    total("Tarifa Branca", r.mes.kwh.total, "", comPreco ? fmt.reais(r.custo.branca) : "", "tb-total"));
  if (comPreco) corpo.append(total("Convencional", r.mes.kwh.total, preco("convencional"), fmt.reais(r.custo.convencional), "tb-total"));
  tabela.replaceChildren(el("table", {},
    el("caption", {}, comPreco ? "Num mês, com o jeito de usar da sua casa" : "Num mês, com o jeito de usar da sua casa (kWh)"),
    el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Horário"), el("th", { scope: "col" }, "kWh por mês"),
      comPreco ? el("th", { scope: "col", class: "tb-preco" }, "R$ por kWh") : null, comPreco ? el("th", { scope: "col" }, "Por mês") : null)),
    corpo));
  if (comPreco && r.fator === 1 && !r.tarifa_kwh) {
    tabela.append(el("p", { class: "dica" }, "Sem a tarifa da sua conta (na meta do mês), os valores usam os preços da tabela como estão: se ela é sem impostos, a conta de verdade fica maior nas duas."));
  }
  if (r.minimo && r.minimo.abaixo) {
    tabela.append(el("p", { class: "dica" }, `A casa gasta menos que o mínimo da ligação (${r.minimo.kwh} kWh por mês): nas duas modalidades a conta cobra o mínimo, e a comparação perde o sentido.`));
  }

  // Para empatar (ou o quanto já compensa) e quem mais pesa na ponta.
  const topo = r.aparelhos_na_ponta[0];
  if (r.empate) {
    empate.hidden = false;
    const e = r.empate;
    empate.textContent = !e.cabe_na_ponta
      ? "Nem tirando todo o consumo da ponta a Tarifa Branca ficaria mais barata para a sua casa."
      : `Para empatar, seria preciso tirar da ponta cerca de ${fmt.num(e.kwh_mes, 1)} kWh por mês, uns ${fmt.num(e.kwh_por_dia_util, 1)} kWh por dia útil, ` +
        "e usar essa energia em outro horário." +
        (topo && topo.kwh_mes >= e.kwh_mes
          ? ` ${topo.nome}${topo.palpite ? ` (parece ${topo.palpite})` : ""} gasta sozinho ${fmt.num(topo.kwh_mes, 1)} kWh por mês na ponta: ` +
            "usado fora da ponta e do intermediário, já bastaria."
          : "");
  } else if (r.custo && r.custo.diferenca < 0 && r.precos.ponta > r.precos.fora) {
    empate.hidden = false;
    empate.textContent = `E cada kWh que sair da ponta para fora dela economiza mais ${fmt.reais((r.precos.ponta - r.precos.fora) * r.fator)} na Tarifa Branca.`;
  }
  if (r.aparelhos_na_ponta.length) {
    aparelhos.hidden = false;
    aparelhos.replaceChildren(el("h3", {}, "Quem mais gasta na ponta"), el("ul", {}, ...r.aparelhos_na_ponta.map((a) => el("li", {},
      el("strong", {}, a.nome), a.palpite ? ` (parece ${a.palpite})` : "", `: ${fmt.num(a.kwh_mes, 1)} kWh por mês`,
      r.custo ? `, ${fmt.reais(a.kwh_mes * r.precos.ponta * r.fator)} na Tarifa Branca` : "")),
    ), el("p", { class: "dica" }, "Palpite do Detetive: os ciclos de cada aparelho que caíram no horário de ponta dos dias úteis."));
  }
}

/* Redesenha a tela a partir do que veio do servidor. `focoChave`: ideia que recebe o foco. */
function aplicarEconomia(dados, focoChave = null) {
  eco.dados = dados;
  prepararChuveiro();
  desenharIdeias();
  desenharPlanoEconomia();
  desenharTarifaEconomia();
  atualizarPlacar();
  if (focoChave) {
    const caixa = $(`[data-chave="${CSS.escape(focoChave)}"]`);
    const alvo = caixa && ($(".eco-acoes button", caixa) || $("input", caixa));
    if (alvo) alvo.focus({ preventScroll: true });
  }
}

/* ---------- peças de montar */

/* Controle deslizante com rótulo e valor ao lado. */
function controle({ rotulo, min, max, passo = 1, valor, texto, aoMudar }) {
  const id = `eco-c${++eco.nControles}`;
  const entrada = el("input", { type: "range", id, min, max, step: passo });
  const saida = el("output", { for: id });
  entrada.value = valor;
  const pintar = () => {
    const v = Number(entrada.value);
    const mn = Number(entrada.min), mx = Number(entrada.max);
    saida.textContent = texto(v);
    entrada.setAttribute("aria-valuetext", texto(v));
    entrada.style.setProperty("--p", `${mx > mn ? ((v - mn) / (mx - mn)) * 100 : 0}%`);
    entrada.disabled = mx <= mn;
  };
  entrada.addEventListener("input", () => { pintar(); aoMudar(Number(entrada.value)); });
  entrada.addEventListener("change", anunciarPlacar);
  pintar();
  return {
    raiz: el("div", { class: "eco-controle" }, el("label", { for: id }, rotulo), saida, entrada),
    entrada,
    novoMaximo(max) {         // muda o limite sem redesenhar (o foco continua onde está)
      entrada.max = max;
      if (Number(entrada.value) > max) { entrada.value = max; aoMudar(max); }
      pintar();
    },
  };
}

function novaIdeia(def) {
  const ideia = { aparelho_id: null, ...def, dom: {}, r: null };
  ideia.salva = planoPorChave(chaveDe(ideia));
  eco.ideias.push(ideia);
  return ideia;
}

/* O pedaço de uma ideia: título opcional, controles, efeito e o rodapé com economia e botões. */
function blocoIdeia(ideia, { titulo = null, filhos = [] }) {
  ideia.dom.ganho = el("p", { class: "eco-ganho" });
  ideia.dom.acoes = el("div", { class: "eco-acoes" });
  ideia.dom.erro = el("p", { class: "erro", role: "alert" });
  ideia.dom.raiz = el("div", { class: "eco-sub", "data-chave": chaveDe(ideia) },
    titulo ? el("h3", {}, titulo) : null, ...filhos,
    el("div", { class: "eco-rodape" }, ideia.dom.ganho, ideia.dom.acoes), ideia.dom.erro);
  return ideia.dom.raiz;
}

function grupo({ id, titulo, fonte = null, contexto, filhos }) {
  const etiqueta = el("span", { class: `etiqueta${fonte === "tipico" ? " estimado" : ""}` }, fonte ? ECO_FONTES[fonte] : "");
  etiqueta.hidden = !fonte;
  const caixa = el("article", { class: "eco-grupo", "data-grupo": id },
    el("div", { class: "eco-grupo-topo" }, el("h2", {}, titulo), etiqueta),
    contexto, ...filhos);
  caixa.etiqueta = etiqueta;
  return caixa;
}

function calcularIdeia(ideia) {
  const parametros = ideia.ler();
  if (!parametros) return { ok: false, inativa: true, kwh: 0 };
  const v = MWEconomia.validar(ideia.tipo, parametros);
  if (!v.ok) return { ok: false, erro: v.erro, kwh: 0 };
  return { ok: true, p: v.p, kwh: MWEconomia.kwhMes(ideia.tipo, v.p) };
}

function recalcular(ideia) {
  const r = calcularIdeia(ideia);
  ideia.r = r;
  const { ganho, erro } = ideia.dom;
  ganho.toggleAttribute("data-zero", !(r.kwh > 0));
  const tarifa = eco.dados.tarifa_kwh;
  ganho.replaceChildren(...(tarifa != null
    ? [el("strong", {}, fmt.reais(r.kwh * tarifa)), " por mês", el("small", {}, fmt.kwh(r.kwh))]
    : [el("strong", {}, fmt.kwh(r.kwh)), " por mês"]));
  erro.textContent = r.ok || r.inativa ? "" : r.erro;
  ideia.dom.raiz.toggleAttribute("data-inativa", !!r.inativa);
  desenharAcoes(ideia);
  return r;
}

function mudouDoSalvo(ideia) {
  const s = ideia.salva, r = ideia.r;
  if (!s || !r || !r.ok) return false;
  return Object.keys(r.p).some((k) => {
    const a = r.p[k], b = s.parametros[k];
    return a == null || b == null ? a != b : Math.abs(a - b) > 1e-6;   // eslint-disable-line eqeqeq
  });
}

function desenharAcoes(ideia) {
  const s = ideia.salva, r = ideia.r;
  const pode = r.ok && r.kwh > 0;
  const mudou = mudouDoSalvo(ideia);
  const marca = `${s ? s.id : ""}|${pode}|${mudou}`;
  ideia.dom.raiz.toggleAttribute("data-no-plano", !!s);
  if (ideia.dom.acoes.dataset.marca === marca) return;          // nada mudou: não troca os botões
  ideia.dom.acoes.dataset.marca = marca;
  ideia.dom.acoes.replaceChildren(...[
    s ? el("span", { class: "selo-plano" }, `No plano desde ${diaMes(s.desde)}`) : null,
    pode && (!s || mudou) ? el("button", { type: "button", class: "verde", onclick: (ev) => salvarIdeia(ideia, ev.currentTarget) },
      s ? "Atualizar o plano" : "Vou tentar") : null,
    s ? el("button", { type: "button", class: "discreto", onclick: (ev) => removerIdeia(ideia, ev.currentTarget) }, "Tirar do plano") : null,
  ].filter(Boolean));       // replaceChildren escreveria "null" na tela
}

function tituloDe(ideia) {
  if (ideia.tipo !== "usar_menos") return ideia.titulo;
  return `Usar menos (${limparNome(ideia.nomeAtual())})`;
}

async function salvarIdeia(ideia, botao) {
  const r = calcularIdeia(ideia);
  if (!r.ok) { ideia.dom.erro.textContent = r.erro || ""; return; }
  const corpo = { tipo: ideia.tipo, parametros: r.p };
  if (ideia.aparelho_id) corpo.aparelho_id = ideia.aparelho_id;
  let chave = chaveDe(ideia);
  if (ideia.tipo === "usar_menos" && !ideia.aparelho_id) {
    corpo.nome = limparNome(ideia.nomeAtual());
    if (!corpo.nome) {
      ideia.dom.erro.textContent = "Dê um nome ao aparelho para pôr no plano.";
      if (ideia.dom.nome) ideia.dom.nome.focus();
      return;
    }
    chave = chaveOutro(corpo.nome);
  }
  const titulo = tituloDe(ideia);
  const jaEstava = !!planoPorChave(chave);
  botao.disabled = true;
  try {
    const novo = await api("POST", "/api/economia/plano", corpo);
    if (chave !== chaveDe(ideia)) {          // linha "Outro aparelho": passa a ser a linha do plano
      eco.valores[chave] = { ...eco.valores[chaveDe(ideia)], nome: corpo.nome };
      eco.extras = eco.extras.filter((x) => x.id !== ideia.extraId);
    }
    avisar(jaEstava ? `Plano atualizado: ${titulo}.` : `“${titulo}” entrou no plano. Daqui a alguns dias dá para conferir se a economia apareceu.`);
    aplicarEconomia(novo, chave);
  } catch (e) {
    ideia.dom.erro.textContent = e.message;
    botao.disabled = false;
  }
}

async function removerIdeia(ideia, botao) {
  const titulo = tituloDe(ideia);
  botao.disabled = true;
  try {
    const novo = await api("DELETE", `/api/economia/plano/${ideia.salva.id}`);
    // Um aparelho com nome dado pela pessoa continua na lista, para dar para voltar atrás.
    if (ideia.tipo === "usar_menos" && !ideia.aparelho_id && !eco.extras.some((x) => x.chave === chaveDe(ideia))) {
      eco.extras.push({ id: `x${++eco.nExtras}`, chave: chaveDe(ideia), nome: limparNome(ideia.nomeAtual()), potencia_w: ideia.r.p ? ideia.r.p.potencia_w : 1000, editavel: true });
    }
    avisar(`“${titulo}” saiu do plano.`);
    aplicarEconomia(novo, chaveDe(ideia));
  } catch (e) {
    ideia.dom.erro.textContent = e.message;
    botao.disabled = false;
  }
}

/* ---------- os cartões */

function desenharIdeias() {
  eco.ideias = [];
  eco.grupos = [];
  $("#eco-cartoes").replaceChildren(grupoChuveiro(), grupoFantasma(), grupoUsarMenos(), grupoGeladeira());
  eco.grupos.forEach((atualizar) => atualizar());
}

/* Banho mais curto e posição verão dividem os dados do chuveiro (do Detetive ou típicos).
 * Com o chuveiro no plano, valem os dados que foram para o plano; `daMedicao` volta para a
 * medição mais recente (que muda justamente quando a pessoa passa a tomar banhos mais curtos). */
function prepararChuveiro(daMedicao = false) {
  const d = eco.dados, C = MWEconomia.CAMPOS.chuveiro_verao;
  const medicao = JSON.stringify(d.chuveiro);
  const atual = eco.valores.chuveiro;
  if (atual && !daMedicao && (atual.fonte === "ajustado" || atual.medicao === medicao)) return;
  const verao = daMedicao ? null : planoPorChave("chuveiro_verao");
  const salvo = daMedicao ? null : (planoPorChave("banho_curto") || verao || {}).parametros;
  const base = salvo || d.chuveiro;
  const c = {
    potencia_w: limitar(base.potencia_w, C.potencia_w),
    banhos_semana: limitar(base.banhos_semana, C.banhos_semana),
    minutos_banho: limitar(base.minutos_banho, C.minutos_banho),
  };
  c.potencia_verao_w = verao ? verao.parametros.potencia_verao_w : estimarVerao(c.potencia_w);
  c.verao_estimado = !verao;
  const igual = ["potencia_w", "banhos_semana", "minutos_banho"].every((k) => Math.abs(c[k] - d.chuveiro[k]) < 1e-6);
  c.fonte = igual ? d.chuveiro.fonte : "plano";
  c.medicao = medicao;
  eco.valores.chuveiro = c;
  const banho = eco.valores.banho_curto;                  // os minutos a menos não podem passar da duração do banho
  if (banho) banho.minutos_a_menos = Math.min(banho.minutos_a_menos, Math.max(0, Math.ceil(c.minutos_banho) - 1));
}

// Sem medição da posição verão: costuma ficar perto de 55% da inverno.
const estimarVerao = (p) => limitar(Math.round((p * 0.55) / 100) * 100, [300, p - 100]);

function grupoChuveiro() {
  const c = eco.valores.chuveiro, C = MWEconomia.CAMPOS.chuveiro_verao;
  const maxMenos = () => Math.max(0, Math.min(10, Math.ceil(c.minutos_banho) - 1));
  const vb = valorDe("banho_curto", () => {
    const s = planoPorChave("banho_curto");
    return { minutos_a_menos: s ? s.parametros.minutos_a_menos : Math.min(2, maxMenos()) };
  });
  const vv = valorDe("chuveiro_verao", () => {
    const s = planoPorChave("chuveiro_verao");
    return { porcentagem: s ? s.parametros.porcentagem : 50 };
  });
  const banho = novaIdeia({ chave: "banho_curto", tipo: "banho_curto", titulo: "Banho mais curto",
    ler: () => ({ minutos_a_menos: vb.minutos_a_menos, potencia_w: c.potencia_w, banhos_semana: c.banhos_semana, minutos_banho: c.minutos_banho }) });
  const verao = novaIdeia({ chave: "chuveiro_verao", tipo: "chuveiro_verao", titulo: "Chuveiro na posição verão",
    ler: () => ({ porcentagem: vv.porcentagem, potencia_w: c.potencia_w, potencia_verao_w: c.potencia_verao_w, banhos_semana: c.banhos_semana, minutos_banho: c.minutos_banho }) });

  const contexto = el("p", { class: "eco-contexto" });
  const medicao = el("p", { class: "eco-nota" });
  const efeitoBanho = el("p", { class: "eco-efeito" });
  const efeitoVerao = el("p", { class: "eco-efeito" });
  const juntas = el("p", { class: "eco-nota" });
  const erroAjuste = el("p", { class: "erro", role: "alert" });
  let caixa = null;

  const atualizar = () => {
    contexto.textContent = `Seu chuveiro: ${fmt.num(c.potencia_w)} W, ${fmt.num(c.banhos_semana, Number.isInteger(c.banhos_semana) ? 0 : 1)} banhos por semana, ${minutos(c.minutos_banho)} cada.`;
    caixa.etiqueta.textContent = ECO_FONTES[c.fonte];
    caixa.etiqueta.className = `etiqueta${c.fonte === "tipico" ? " estimado" : ""}`;
    const b = eco.dados.chuveiro;
    medicao.hidden = !(c.fonte === "plano" && b.fonte === "detetive");
    if (!medicao.hidden) {
      medicao.replaceChildren(`A medição mais recente: ${fmt.num(b.potencia_w)} W, ${fmt.num(b.banhos_semana)} banhos por semana, ${minutos(b.minutos_banho)} cada. `,
        el("button", { type: "button", class: "link", onclick: () => {
          prepararChuveiro(true);
          desenharIdeias();
          atualizarPlacar();
          const alvo = $('[data-chave="banho_curto"] input[type=range]');
          if (alvo) alvo.focus();
        } }, "Usar a medição"));
    }
    const rb = recalcular(banho), rv = recalcular(verao);
    efeitoBanho.textContent = vb.minutos_a_menos > 0
      ? `O banho de ${minutos(c.minutos_banho)} passa a ${minutos(Math.round((c.minutos_banho - vb.minutos_a_menos) * 10) / 10)}.`
      : "Arraste para ver quanto alguns minutos a menos economizam.";
    const n = Math.round((c.banhos_semana * vv.porcentagem) / 100);
    efeitoVerao.textContent = `${fmt.num(n)} de ${fmt.num(Math.round(c.banhos_semana))} banhos por semana na posição verão, que usa cerca de ${fmt.num(c.potencia_verao_w)} W${c.verao_estimado ? " (estimativa)" : ""}.`;
    const soma = rb.kwh + rv.kwh;
    const total = rb.ok && rv.ok ? MWEconomia.totalKwhMes([{ tipo: "banho_curto", parametros: rb.p }, { tipo: "chuveiro_verao", parametros: rv.p }]) : soma;
    juntas.hidden = !(rb.kwh > 0 && rv.kwh > 0 && soma - total > 0.005);
    juntas.textContent = `Juntas, as duas economizam ${emDinheiro(total)} por mês, e não ${emDinheiro(soma)}: um banho mais curto na posição verão economiza menos. O placar já desconta isso.`;
    agendarPlacar();
  };

  const cBanho = controle({ rotulo: "Minutos a menos em cada banho", min: 0, max: maxMenos(), valor: vb.minutos_a_menos,
    texto: (v) => `${fmt.num(v)} min`, aoMudar: (v) => { vb.minutos_a_menos = v; atualizar(); } });
  const cVerao = controle({ rotulo: "Banhos na posição verão", min: 0, max: 100, passo: 10, valor: vv.porcentagem,
    texto: (v) => `${v}%`, aoMudar: (v) => { vv.porcentagem = v; atualizar(); } });

  // Corrigir os dados do chuveiro: vale para as duas ideias.
  const campo = (rotulo, chave, casas) => {
    const entrada = el("input", { inputmode: "decimal", autocomplete: "off" });
    entrada.value = fmt.num(c[chave], Number.isInteger(c[chave]) ? 0 : casas);
    entrada.addEventListener("input", () => {
      const n = numeroDigitado(entrada.value);
      const [min, max] = C[chave];
      if (n == null || Number.isNaN(n) || n < min || n > max) {
        entrada.setAttribute("aria-invalid", "true");
        erroAjuste.textContent = `${rotulo}: use um número de ${fmt.num(min)} a ${fmt.num(max)}.`;
        return;
      }
      entrada.removeAttribute("aria-invalid");
      erroAjuste.textContent = "";
      c[chave] = n;
      c.fonte = "ajustado";
      if (chave === "potencia_verao_w") c.verao_estimado = false;
      if (chave === "potencia_w" && c.verao_estimado) {
        c.potencia_verao_w = estimarVerao(n);
        caixaVerao.value = fmt.num(c.potencia_verao_w);
      }
      cBanho.novoMaximo(maxMenos());
      atualizar();
    });
    return entrada;
  };
  const caixaVerao = campo("Potência na posição verão", "potencia_verao_w", 0);
  const ajustar = el("details", { class: "eco-ajustar", open: eco.ajustarAberto },
    el("summary", {}, "Corrigir os dados do chuveiro"),
    el("div", { class: "eco-campos" },
      el("label", {}, "Potência (W)", campo("Potência", "potencia_w", 0)),
      el("label", {}, "Na posição verão (W)", caixaVerao),
      el("label", {}, "Banhos por semana", campo("Banhos por semana", "banhos_semana", 1)),
      el("label", {}, "Minutos por banho", campo("Minutos por banho", "minutos_banho", 1))),
    erroAjuste,
    el("p", { class: "dica" }, "A potência vem gravada no chuveiro ou na caixa, como 5.500 W. Somando os banhos de todo mundo da casa."));
  ajustar.addEventListener("toggle", () => { eco.ajustarAberto = ajustar.open; });

  caixa = grupo({ id: "chuveiro", titulo: "Chuveiro", fonte: c.fonte, contexto, filhos: [medicao,
    blocoIdeia(banho, { titulo: "Banho mais curto", filhos: [cBanho.raiz, efeitoBanho] }),
    blocoIdeia(verao, { titulo: "Chuveiro na posição verão", filhos: [cVerao.raiz, efeitoVerao] }),
    juntas, ajustar] });
  eco.grupos.push(atualizar);
  return caixa;
}

function grupoFantasma() {
  const f = eco.dados.fantasma;
  const w = Math.round(f.watts);
  const v = valorDe("fantasma", () => {
    const s = planoPorChave("fantasma");
    return s ? { ...s.parametros } : { watts_cortados: Math.round(w * 0.3), horas_dia: 20 };
  });
  const maximo = Math.max(Math.min(3000, Math.max(10, w)), Math.ceil(v.watts_cortados));
  const ideia = novaIdeia({ chave: "fantasma", tipo: "fantasma", titulo: "Cortar o consumo em espera", ler: () => ({ ...v }) });
  const efeito = el("p", { class: "eco-efeito" });
  const atualizar = () => {
    recalcular(ideia);
    efeito.textContent = v.watts_cortados > 0 && v.horas_dia > 0
      ? `Desligar ${fmt.num(v.watts_cortados)} W de aparelhos em espera, ${fmt.num(v.horas_dia)} horas por dia.`
      : "Arraste para ver quanto dá para cortar.";
    agendarPlacar();
  };
  const cw = controle({ rotulo: "Watts em espera para desligar", min: 0, max: maximo, passo: 1, valor: v.watts_cortados,
    texto: (x) => `${fmt.num(x)} W`, aoMudar: (x) => { v.watts_cortados = x; atualizar(); } });
  const ch = controle({ rotulo: "Horas por dia desligados", min: 0, max: 24, valor: v.horas_dia,
    texto: (x) => `${x} h`, aoMudar: (x) => { v.horas_dia = x; atualizar(); } });
  const d = eco.dados;
  const porque = d.consumo_autorizado === false ? "Sem a autorização do consumo, usamos"
    : !d.medidores ? "Sem medidor ainda, usamos" : "Ainda sem madrugadas medidas na sua casa. Usamos";
  const contexto = el("p", { class: "eco-contexto" }, f.fonte === "medido"
    ? `Com a casa parada, ${fmt.num(w)} W ficam ligados o tempo todo: aparelhos em espera, carregadores, roteador.`
    : `${porque} ${fmt.num(w)} W, um valor típico de aparelhos em espera.`);
  eco.grupos.push(atualizar);
  return grupo({ id: "fantasma", titulo: "Consumo em espera", fonte: f.fonte, contexto, filhos: [
    blocoIdeia(ideia, { filhos: [cw.raiz, ch.raiz, efeito,
      el("p", { class: "dica" }, "Um filtro de linha com interruptor para TV, som, videogame e carregadores costuma resolver a maior parte. Roteador e geladeira ficam ligados.")] })] });
}

/* Linhas do "Usar menos": aparelhos do Detetive, os que estão no plano e os que a pessoa acrescentou. */
function linhasUsarMenos() {
  const d = eco.dados, linhas = [], vistas = new Set();
  const por = (l) => { if (!vistas.has(l.chave)) { vistas.add(l.chave); linhas.push(l); } };
  d.aparelhos.forEach((a) => por({ chave: `usar_menos:${a.id}`, nome: a.rotulo, semNome: !a.nome, aparelho_id: a.id, potencia_w: a.potencia_w,
    minutos_dia: a.minutos_dia, fonte: "detetive" }));
  d.plano.filter((a) => a.tipo === "usar_menos").forEach((a) => por(a.aparelho_id
    ? { chave: a.chave, nome: a.nome, aparelho_id: a.aparelho_id, potencia_w: a.parametros.potencia_w, fonte: "detetive" }
    : { chave: a.chave, nome: a.nome, potencia_w: a.parametros.potencia_w, editavel: true }));
  eco.extras.forEach(por);
  return linhas;
}

function acrescentarAparelho(modelo) {
  const id = `x${++eco.nExtras}`;
  const extra = modelo
    ? { id, chave: chaveOutro(modelo.nome), nome: modelo.nome, potencia_w: modelo.potencia_w, editavel: true }
    : { id, chave: `usar_menos:novo:${id}`, nome: "", potencia_w: 1000, editavel: true, temporaria: true };
  eco.extras.push(extra);
  desenharIdeias();
  const caixa = $(`[data-chave="${CSS.escape(extra.chave)}"]`);
  const alvo = caixa && $(modelo ? "input[type=range]" : "input", caixa);
  if (alvo) alvo.focus();
}

function linhaUsarMenos(linha) {
  const v = valorDe(linha.chave, () => {
    const s = planoPorChave(linha.chave);
    return { minutos_dia: s ? s.parametros.minutos_dia : 0, potencia_w: s ? s.parametros.potencia_w : linha.potencia_w, nome: linha.nome };
  });
  if (!linha.editavel) v.potencia_w = linha.potencia_w;
  const ideia = novaIdeia({ chave: linha.chave, tipo: "usar_menos", titulo: "Usar menos", aparelho_id: linha.aparelho_id || null,
    extraId: linha.id, nomeAtual: () => v.nome,
    ler: () => ({ potencia_w: v.potencia_w, minutos_dia: v.minutos_dia }) });
  const medido = linha.minutos_dia != null;
  const maximo = Math.max(medido ? Math.min(240, Math.max(30, Math.ceil(linha.minutos_dia / 5) * 5)) : 180, Math.ceil(v.minutos_dia));
  const efeito = el("p", { class: "eco-efeito" });
  const atualizar = () => {
    recalcular(ideia);
    efeito.textContent = medido ? `Uso medido: cerca de ${minutos(Math.round(linha.minutos_dia))} por dia.` : "";
    efeito.hidden = !medido;
    agendarPlacar();
  };
  const c = controle({ rotulo: "Minutos a menos por dia", min: 0, max: maximo, passo: maximo <= 60 ? 1 : 5, valor: v.minutos_dia,
    texto: (x) => `${fmt.num(x)} min`, aoMudar: (x) => { v.minutos_dia = x; atualizar(); } });

  const potencia = el("input", { inputmode: "numeric", autocomplete: "off", "aria-label": `Potência${v.nome ? ` de ${v.nome}` : ""} em watts` });
  potencia.value = fmt.num(v.potencia_w);
  potencia.addEventListener("input", () => {
    const n = numeroDigitado(potencia.value);
    v.potencia_w = n == null || Number.isNaN(n) ? null : n;
    potencia.toggleAttribute("aria-invalid", !(v.potencia_w >= 1 && v.potencia_w <= 15000));
    atualizar();
  });
  let topo;
  if (linha.temporaria) {
    const nome = el("input", { maxlength: "40", autocomplete: "off", placeholder: "ex.: bomba d'água" });
    nome.value = v.nome;
    nome.addEventListener("input", () => { v.nome = nome.value; ideia.dom.erro.textContent = ""; });
    ideia.dom.nome = nome;
    topo = el("div", { class: "eco-campos" }, el("label", {}, "Aparelho", nome), el("label", {}, "Potência (W)", potencia));
  } else {
    topo = el("div", { class: "eco-linha-topo" }, el("h3", {}, v.nome),
      linha.editavel ? el("label", { class: "eco-potencia" }, potencia, "W")
        : linha.semNome ? null : el("span", { class: "eco-linha-info" }, `${fmt.num(linha.potencia_w)} W`),   // sem nome, o título já diz a potência
      linha.fonte ? el("span", { class: "etiqueta" }, ECO_FONTES[linha.fonte]) : null);
  }
  const tirar = linha.id && !planoPorChave(linha.chave)
    ? el("button", { type: "button", class: "eco-tirar", "aria-label": `Tirar ${v.nome || "este aparelho"} da lista`,
      onclick: () => { eco.extras = eco.extras.filter((x) => x.id !== linha.id); delete eco.valores[linha.chave]; desenharIdeias(); atualizarPlacar(); } }, "×")
    : null;
  eco.grupos.push(atualizar);
  const caixa = blocoIdeia(ideia, { filhos: [topo, c.raiz, efeito] });
  caixa.classList.add("eco-linha");
  if (tirar) caixa.prepend(tirar);
  return caixa;
}

function grupoUsarMenos() {
  const linhas = linhasUsarMenos();
  const presentes = new Set(linhas.map((l) => l.chave));
  const d = eco.dados;
  const semNome = linhas.some((l) => l.semNome);
  const intro = linhas.length
    ? `Menos minutos por dia de um aparelho que puxa bastante energia.${semNome ? " Dê nome aos aparelhos na aba Aparelhos para reconhecer cada um aqui." : ""}`
    : d.detetive_ligado
      ? "O Detetive ainda não separou aparelhos da sua casa. Escolha um para simular:"
      : "Com o Detetive de aparelhos ligado, os aparelhos medidos na sua casa aparecem aqui. Por enquanto, escolha um para simular:";
  const chips = el("div", { class: "eco-chips", role: "group", "aria-label": "Acrescentar aparelho" },
    ...ECO_APARELHOS.filter((a) => !presentes.has(chaveOutro(a.nome))).map((a) =>
      el("button", { type: "button", class: "chip", "aria-label": `Acrescentar ${a.nome}`, onclick: () => acrescentarAparelho(a) }, `+ ${a.nome}`)),
    el("button", { type: "button", class: "chip", "aria-label": "Acrescentar outro aparelho", onclick: () => acrescentarAparelho(null) }, "+ Outro aparelho"));
  return grupo({ id: "usar-menos", titulo: "Usar menos um aparelho", contexto: el("p", { class: "eco-contexto" }, intro),
    filhos: [el("div", { class: "eco-linhas" }, ...linhas.map(linhaUsarMenos)), chips] });
}

function grupoGeladeira() {
  const g = eco.dados.geladeira;
  const s = planoPorChave("geladeira");
  const atual = limitar(Math.round(g.kwh_mes * 10) / 10, [5, 400]);
  const v = valorDe("geladeira", () => (s
    ? { ligada: true, kwh_mes_atual: s.parametros.kwh_mes_atual, kwh_mes_nova: s.parametros.kwh_mes_nova, preco: s.parametros.preco }
    : { ligada: false, kwh_mes_atual: atual, kwh_mes_nova: Math.max(5, Math.min(35, Math.round(atual * 0.7))), preco: null }));
  const ideia = novaIdeia({ chave: "geladeira", tipo: "geladeira", titulo: "Trocar a geladeira", aparelho_id: g.aparelho_id,
    ler: () => (v.ligada ? { kwh_mes_atual: v.kwh_mes_atual, kwh_mes_nova: v.kwh_mes_nova, preco: v.preco } : null) });
  const efeito = el("p", { class: "eco-efeito" });
  let corpo = null;
  const atualizar = () => {
    const r = recalcular(ideia);
    corpo.hidden = !v.ligada;
    const tarifa = eco.dados.tarifa_kwh;
    const meses = r.ok ? MWEconomia.mesesParaPagar(v.preco, r.kwh, tarifa) : null;
    if (!r.ok || r.kwh <= 0) efeito.textContent = "A nova precisa gastar menos que a atual para haver economia.";
    else if (v.preco == null) efeito.textContent = tarifa != null ? "Informe o preço para ver em quanto tempo a troca se paga." : "";
    else if (meses == null) efeito.textContent = "Informe a tarifa para ver em quanto tempo a troca se paga.";
    else if (meses > 25 * 12) efeito.textContent = "Só pela conta de luz, a troca levaria mais de 25 anos para se pagar. Compensa quando a geladeira já precisa ser trocada de qualquer jeito.";
    else {
      const prazo = meses < 24 ? `cerca de ${Math.ceil(meses)} meses` : `cerca de ${fmt.num(meses / 12, meses < 120 ? 1 : 0)} anos`;
      efeito.textContent = `Com ${fmt.reais(v.preco)}, a troca se paga em ${prazo}, só com a conta de luz.`
        + (meses > 120 ? " Compensa mais quando a geladeira já precisa ser trocada de qualquer jeito." : "");
    }
    agendarPlacar();
  };
  const chave = el("button", { type: "button", class: "chave", role: "switch", "aria-checked": String(v.ligada), "aria-label": "Simular a troca da geladeira",
    onclick: () => { v.ligada = !v.ligada; chave.setAttribute("aria-checked", String(v.ligada)); atualizar(); anunciarPlacar(); } });
  const cNova = controle({ rotulo: "Consumo da nova, na etiqueta do Inmetro", min: 5, max: Math.max(6, Math.round(v.kwh_mes_atual)), valor: v.kwh_mes_nova,
    texto: (x) => `${fmt.num(x)} kWh por mês`, aoMudar: (x) => { v.kwh_mes_nova = x; atualizar(); } });
  const preco = el("input", { inputmode: "decimal", autocomplete: "off", placeholder: "ex.: 3.200" });
  preco.value = v.preco != null ? fmt.num(v.preco, 2) : "";
  preco.addEventListener("input", () => {
    const n = numeroDigitado(preco.value);
    v.preco = n == null ? null : n;
    preco.toggleAttribute("aria-invalid", Number.isNaN(n));
    atualizar();
  });
  corpo = el("div", { class: "eco-geladeira" }, cNova.raiz, el("label", { class: "eco-preco" }, "Preço da nova (R$, opcional)", preco), efeito);
  const contexto = el("div", { class: "eco-chave-linha" },
    el("p", { class: "eco-contexto" }, `Sua geladeira gasta cerca de ${fmt.num(v.kwh_mes_atual, 1)} kWh por mês.${g.fonte === "tipico" ? " Valor típico de uma geladeira com alguns anos de uso." : ""}`),
    el("label", { class: "eco-chave" }, "Simular a troca", chave));
  eco.grupos.push(atualizar);
  return grupo({ id: "geladeira", titulo: "Trocar a geladeira", fonte: g.fonte, contexto, filhos: [blocoIdeia(ideia, { filhos: [corpo] })] });
}

/* ---------- o placar, a tarifa e o plano */

function totalDaTela() {
  return MWEconomia.totalKwhMes(eco.ideias.filter((i) => i.r && i.r.ok && i.r.kwh > 0).map((i) => ({ tipo: i.tipo, parametros: i.r.p })));
}

function agendarPlacar() {
  if (eco.timer) return;
  eco.timer = setTimeout(() => { eco.timer = 0; atualizarPlacar(); }, 90);
}

function atualizarPlacar() {
  clearTimeout(eco.timer);
  eco.timer = 0;
  if (!eco.dados) return;
  const kwh = totalDaTela(), tarifa = eco.dados.tarifa_kwh;
  $("#visor-economia").toggleAttribute("data-zero", !(kwh >= 0.05));
  if (tarifa != null) eco.visor.mostrar(Math.round(kwh * 12 * tarifa).toLocaleString("pt-BR"), "por ano", "R$");
  else eco.visor.mostrar(Math.round(kwh * 12).toLocaleString("pt-BR"), "kWh por ano");
  const sub = $("#eco-placar-sub");
  if (kwh >= 0.05) {
    const dia = eco.dados.consumo_kwh_dia;
    const dias = dia ? (kwh * 12) / dia : null;
    sub.replaceChildren(...(tarifa != null
      ? [`${fmt.reais(kwh * tarifa)} por mês`, el("span", { class: "eco-kwh" }, `, ou ${fmt.kwh(kwh)}`), "."]
      : [`${fmt.kwh(kwh)} por mês.`]),
    dias == null ? "" : el("span", { class: "eco-equivalencia" }, dias < 1
        ? " Num ano, quase um dia inteiro do que a casa gasta."
        : ` Num ano, é o que a casa inteira gasta em ${fmt.num(dias, dias < 10 ? 1 : 0)} dias.`));
  } else {
    sub.textContent = "Mexa nos controles para ver quanto dá para economizar.";
  }
}

function anunciarPlacar() {
  clearTimeout(eco.anuncio);
  eco.anuncio = setTimeout(() => {
    $("#eco-anuncio").textContent = `Economia simulada: ${$("#visor-economia").getAttribute("aria-label")}.`;
  }, 600);
}

function desenharTarifaEconomia() {
  const d = eco.dados, propria = estado.eu.tarifa_kwh != null;
  const entrada = el("input", { name: "tarifa_kwh", inputmode: "decimal", placeholder: "ex.: 0,92", autocomplete: "off" });
  entrada.value = propria ? fmt.num(estado.eu.tarifa_kwh, 4) : "";
  const form = el("form", { class: "linha-form", novalidate: true, hidden: d.tarifa_kwh != null },
    el("label", {}, "Tarifa (R$ por kWh)", entrada),
    el("button", { class: "secundario", type: "submit" }, "Salvar"),
    el("p", { class: "erro", role: "alert" }));
  formulario(form, async (dados) => {
    const t = numeroDigitado(dados.tarifa_kwh);
    if (t == null || Number.isNaN(t)) throw new Error("Use só números, como 0,92.");
    await api("PUT", "/api/conta/preferencias", { meta_mensal_reais: estado.eu.meta_mensal_reais, tarifa_kwh: t });
    estado.eu.tarifa_kwh = t;
    avisar("Tarifa salva.");
    aplicarEconomia(await api("GET", "/api/economia"));
  });
  const linha = d.tarifa_kwh != null
    ? el("p", {}, `Tarifa de ${fmt.reais(d.tarifa_kwh)} por kWh${propria ? "" : ", a padrão deste servidor"}. `,
      el("button", { type: "button", class: "link", onclick: () => { form.hidden = !form.hidden; if (!form.hidden) entrada.focus(); } }, "Mudar"))
    : el("p", {}, "Sem tarifa, os valores ficam em kWh. Informe a da sua conta de luz, com impostos:");
  $("#eco-tarifa").replaceChildren(linha, form);
  $("#eco-tarifa").toggleAttribute("data-sem-tarifa", d.tarifa_kwh == null);   // no celular, sobe para perto do placar
}

/* "Deu certo?": o texto da conferência. `curto` = uma frase, para o painel. */
function textoConferencia(v, curto = false) {
  const desde = diaMes(v.desde);
  if (!v.pronto) return `Conferência: ${Math.min(v.dias_depois, v.minimo)} de ${v.minimo} dias medidos desde ${desde}.`;
  const t = v.total;
  if (!t || t.variacao == null) return "Ainda não dá para comparar.";
  const pct = Math.round(Math.abs(t.variacao) * 100);
  const valores = curto ? "" : `: ${fmt.kwh(t.depois_kwh_dia)} contra ${fmt.kwh(t.antes_kwh_dia)} nas duas semanas antes`;
  if (t.variacao <= -0.02) {
    return `Desde ${desde}, a casa gastou ${pct}% menos por dia${valores}.${t.reais_mes > 0 ? ` Cerca de ${fmt.reais(t.reais_mes)} por mês.` : ""}`;
  }
  if (t.variacao < 0.02) return `Desde ${desde}, o consumo por dia ficou praticamente igual${valores}.`;
  return `Desde ${desde}, a casa gastou ${pct}% mais por dia${valores}.${curto ? "" : " Calor, visitas e aparelhos novos também pesam."}`;
}

function conferencia(v, semMedidor = false) {
  if (!v) return [el("p", { class: "eco-nota" }, "A conferência precisa da autorização para tratar o consumo, em ", el("a", { href: "#privacidade" }, "Privacidade"), ".")];
  if (semMedidor) return [el("p", {}, "A conferência começa quando houver um medidor pareado: ele mede a casa antes e depois das mudanças.")];
  if (!v.pronto) {
    const barra = el("i");
    const feitos = Math.min(v.dias_depois, v.minimo);
    requestAnimationFrame(() => { barra.style.width = `${(feitos / v.minimo) * 100}%`; });
    return [
      el("p", {}, textoConferencia(v)),
      el("div", { class: "eco-progresso", role: "progressbar", "aria-label": "Dias medidos desde o início do plano",
        "aria-valuemin": "0", "aria-valuemax": String(v.minimo), "aria-valuenow": String(feitos) }, barra),
      el("p", { class: "eco-nota" }, v.dias_antes < v.minimo
        ? `Para comparar, também são precisos ${v.minimo} dias medidos nas duas semanas antes de ${diaMes(v.desde)}, e há ${v.dias_antes}. Se o medidor começou a medir há pouco, tire as ações do plano e ponha de novo daqui a alguns dias: a contagem recomeça.`
        : "Só entram dias medidos quase por inteiro. O dia em que a ação entrou no plano e o dia de hoje ficam de fora."),
    ];
  }
  const t = v.total;
  const sinal = !t || t.variacao == null ? "igual" : t.variacao <= -0.02 ? "menos" : t.variacao < 0.02 ? "igual" : "mais";
  const pct = t && t.variacao != null ? Math.round(Math.abs(t.variacao) * 100) : 0;
  return [
    el("div", { class: "eco-veredito", "data-sinal": sinal },
      el("p", { class: "eco-veredito-numero" }, sinal === "igual" ? "=" : `${sinal === "menos" ? "−" : "+"}${pct}%`),
      el("p", {}, textoConferencia(v))),
    ...v.itens.map(barrasAntesDepois),
    el("p", { class: "eco-nota" }, `Comparação de ${v.dias_antes} dias medidos antes com ${v.dias_depois} depois.`),
  ];
}

function barrasAntesDepois(item) {
  const watts = item.unidade === "W";
  const max = Math.max(item.antes || 0, item.depois || 0, 0.001);
  const linha = (rotulo, valor, classe) => {
    const barra = el("i");
    requestAnimationFrame(() => { barra.style.width = `${((valor || 0) / max) * 100}%`; });
    return el("div", { class: `eco-barra ${classe}` }, el("span", {}, rotulo), el("span", { class: "eco-barra-trilho" }, barra),
      el("span", { class: "eco-barra-valor" }, watts ? `${fmt.num(valor)} W` : fmt.kwh(valor)));
  };
  return el("div", { class: "eco-item" },
    el("p", {}, item.rotulo, watts ? null : el("small", {}, " por dia")),
    linha("Antes", item.antes, "antes"),
    linha("Depois", item.depois, item.depois <= item.antes ? "melhor" : "pior"));
}

function desenharPlanoEconomia() {
  const d = eco.dados, caixa = $("#eco-plano");
  const notas = [];
  if (d.consumo_autorizado === false) {
    notas.push(el("p", { class: "eco-nota" }, "Sem a autorização para tratar o consumo, as contas usam valores típicos e a conferência fica desligada. Dá para mudar em ",
      el("a", { href: "#privacidade" }, "Privacidade"), "."));
  } else if (!d.medidores) {
    notas.push(el("p", { class: "eco-nota" }, "Ainda sem medidor pareado: as contas usam valores típicos. Com o MeterWatt medindo, passam a usar os números da sua casa."));
  }
  caixa.toggleAttribute("data-vazio", !d.plano.length);
  if (!d.plano.length) {
    caixa.replaceChildren(el("h2", {}, "Seu plano"),
      el("p", { class: "eco-plano-vazio" }, "Marque “Vou tentar” nas ideias que quiser pôr em prática. O MeterWatt continua medindo e, depois de alguns dias, mostra aqui se a economia apareceu."),
      ...notas);
    return;
  }
  const soma = d.plano.reduce((s, a) => s + a.kwh_mes, 0);
  caixa.replaceChildren(...[
    el("div", { class: "cabecalho-bloco" }, el("h2", {}, "Seu plano"),
      el("p", { class: "eco-plano-total" }, el("strong", {}, emDinheiro(d.plano_total.kwh_mes)), " por mês, pela estimativa")),
    el("ul", { class: "eco-plano-lista" }, ...d.plano.map((a) => el("li", {},
      el("span", {}, a.tipo === "usar_menos" ? `Usar menos (${a.nome})` : a.titulo, el("small", {}, `desde ${diaMes(a.desde)}`)),
      el("span", { class: "eco-plano-valor" }, emDinheiro(a.kwh_mes))))),
    soma - d.plano_total.kwh_mes > 0.01 ? el("p", { class: "eco-nota" }, "O total é menor que a soma porque banho mais curto e posição verão, juntos, economizam menos que separados.") : null,
    el("div", { class: "eco-conferencia" }, el("h3", {}, "Deu certo?"), ...conferencia(d.verificacao, !d.medidores)),
    ...notas].filter(Boolean));
}

/* ---------- o resumo no painel */

async function atualizarEconomiaPainel() {
  const bloco = $("#bloco-economia");
  if ($(".grade-painel").hidden) return;
  const r = await api("GET", "/api/economia/resumo");
  const tarifa = estado.eu.tarifa_kwh ?? estado.eu.tarifa_padrao;
  let titulo, texto, botao;
  if (!r.acoes) {
    titulo = "E se eu…?";
    const f = estado.fantasma;
    if (f && f.disponivel && !f.estimado && f.watts >= 4) {
      const w = Math.round(f.watts / 2);
      const kwh = MWEconomia.kwhMes("fantasma", { watts_cortados: w, horas_dia: 20 });
      texto = `Desligar metade do que fica em espera (${fmt.num(w)} W) por 20 horas ao dia economizaria ${tarifa != null ? `cerca de ${fmt.reais(kwh * 12 * tarifa)}` : fmt.kwh(kwh * 12)} por ano. No simulador dá para testar também banho, chuveiro e geladeira.`;
    } else {
      texto = "Banho mais curto, chuveiro na posição verão, aparelhos em espera: veja quanto cada hábito pesa na conta, com os números da sua casa.";
    }
    botao = "Abrir o simulador";
  } else {
    titulo = "Plano de economia";
    const estimativa = r.reais_mes != null ? fmt.reais(r.reais_mes) : fmt.kwh(r.kwh_mes);
    texto = `${r.acoes} ${r.acoes === 1 ? "ação" : "ações"} no plano, estimativa de ${estimativa} por mês.${r.verificacao ? ` ${textoConferencia(r.verificacao, true)}` : ""}`;
    botao = "Ver o plano";
  }
  bloco.toggleAttribute("data-plano", !!r.acoes);
  bloco.replaceChildren(el("div", { class: "eco-painel-texto" }, el("h2", {}, titulo), el("p", {}, texto)),
    el("a", { class: "botao secundario", href: "#economia" }, botao));
  bloco.hidden = false;
}

/* ------------------------------------------------------------------ app instalado (PWA) e notificações */

const app = {
  pedido: null,       // o pedido de instalação do Chrome e do Edge, guardado para o botão "Instalar"
  ios: /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1),
  instalado: matchMedia("(display-mode: standalone)").matches || navigator.standalone === true,   // rodando como app
  jaInstalou: false,  // instalou agora, por esta aba
  ativo: null,        // o service worker pronto: sem ele não dá para ligar as notificações
  // Aberto pelo app da Play Store? Ele abre com ?app=android (android/gerar-projeto.mjs), e o Android
  // informa a origem android-app://. Lá dentro, a assinatura não é vendida: a Play exige o sistema de
  // cobrança dela para assinaturas vendidas dentro de apps.
  daPlayStore: (() => {
    let sim = /[?&]app=android(&|$)/.test(location.search) || document.referrer.startsWith("android-app://");
    try {
      if (sim) sessionStorage.setItem("mw-play", "1");
      sim = sim || sessionStorage.getItem("mw-play") === "1";
    } catch { /* sem armazenamento: vale o que a URL diz */ }
    return sim;
  })(),
};

const push = {
  suportado: /^https?:$/.test(location.protocol) && window.isSecureContext && "serviceWorker" in navigator
    && "PushManager" in window && "Notification" in window,
  servidor: null,     // GET /api/notificacoes: se o servidor manda notificações, a chave dele e os aparelhos ligados
  inscricao: null,    // a inscrição deste navegador, quando vale para esta conta
  id: null,           // o número dela no servidor (para marcar "Este aparelho")
};

const b64u = (bytes) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const deB64u = (texto) => Uint8Array.from(atob(texto.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));

/* Preferência só deste navegador, como fechar um convite. Pode não haver armazenamento (aba anônima). */
function lembrar(chave, valor) {
  try {
    if (valor === undefined) return localStorage.getItem(chave);
    localStorage.setItem(chave, valor);
  } catch { /* segue sem lembrar */ }
  return null;
}

function registrarServiceWorker() {
  if (!/^https?:$/.test(location.protocol) || !("serviceWorker" in navigator)) return;
  let tinhaDono = !!navigator.serviceWorker.controller;
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    // Na primeira instalação nada muda na tela. Depois, é versão nova: a pessoa escolhe a hora de recarregar.
    if (tinhaDono) $("#aviso-versao").hidden = false;
    tinhaDono = true;
  });
  navigator.serviceWorker.addEventListener("message", (ev) => {
    const d = ev.data || {};
    if (d.tipo === "abrir" && typeof d.rota === "string" && /^[a-z0-9-]+$/.test(d.rota)) ir(d.rota);
    if (d.tipo === "aviso" && estado.eu && Number.isInteger(d.nao_lidos)) {
      estado.eu.avisos_nao_lidos = d.nao_lidos;
      atualizarSino(d.nao_lidos);
      if (estado.rota === "avisos") mostrar();
    }
  });
  try {
    navigator.serviceWorker.register(enderecoDeScript("/sw.js")).catch(() => {});
  } catch { /* sem service worker: o app funciona, só não fica instalável */ }
  navigator.serviceWorker.ready.then((r) => { app.ativo = r; }).catch(() => {});
  // No celular, o app fica aberto por dias: ao voltar para ele, confere se saiu versão nova.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && app.ativo) app.ativo.update().catch(() => {});
  });
}

function ligarAppInstalado() {
  addEventListener("beforeinstallprompt", (ev) => {
    ev.preventDefault();          // o convite aparece no painel e na Conta, na hora que a pessoa escolher
    app.pedido = ev;
    atualizarConvites();
  });
  addEventListener("appinstalled", () => {
    app.pedido = null;
    app.jaInstalou = true;
    atualizarConvites();
    avisar("Pronto: o MeterWatt foi instalado. Abra pelo ícone novo.");
  });
  $("#conta-instalar").addEventListener("click", instalarApp);
  $("#botao-atualizar").addEventListener("click", () => location.reload());
  $("#botao-reconectar").addEventListener("click", reconectar);
  addEventListener("offline", () => { $("#faixa-offline").hidden = false; });
  addEventListener("online", () => {
    $("#faixa-offline").hidden = true;
    if (estado.semConexao) reconectar();
    else if (estado.eu) mostrar();     // os números voltam na hora, sem esperar o próximo ciclo
  });
}

function podeInstalar() {
  return !app.instalado && !app.jaInstalou && (!!app.pedido || app.ios);
}

async function instalarApp() {
  if (!app.pedido) {                // iPhone e iPad: não há botão do sistema, só o passo a passo
    $("#dialogo-instalar").showModal();
    return;
  }
  const pedido = app.pedido;
  app.pedido = null;                // cada pedido só serve uma vez
  try {
    await pedido.prompt();
    const escolha = await pedido.userChoice;
    if (escolha.outcome !== "accepted") avisar("Tudo bem. Dá para instalar depois pelo menu do navegador.");
  } catch { /* o navegador não deixou mostrar de novo */ }
  atualizarConvites();
}

function atualizarConvites() {
  $("#conta-instalar").hidden = !podeInstalar();
  if (estado.rota === "painel") desenharConviteApp();
}

function redesenharNotificacoes() {
  if (estado.rota === "avisos") desenharNotificacoes();
  else if (estado.rota === "painel") desenharConviteApp();
  else if (estado.rota === "conta") telaConta();
}

/* No painel: um convite só, para instalar ou para ligar as notificações. "Agora não" vale para este navegador. */
function desenharConviteApp() {
  const bloco = $("#bloco-app");
  const instalar = podeInstalar();
  const notificar = push.suportado && !!push.servidor && push.servidor.disponivel && !push.inscricao
    && Notification.permission === "default";
  if ($(".grade-painel").hidden || lembrar("mw-convite-app") || (!instalar && !notificar)) {
    bloco.hidden = true;
    return;
  }
  const texto = instalar
    ? "Instale o MeterWatt: ele ganha um ícone próprio, abre em tela cheia e avisa por notificação mesmo fechado."
    : "Ligue as notificações para saber na hora quando um medidor ficar sem sinal, a meta apertar ou o consumo fugir do normal.";
  bloco.replaceChildren(
    el("div", { class: "eco-painel-texto" }, el("h2", {}, instalar ? "Instale o app" : "Avisos na hora"), el("p", {}, texto)),
    el("div", { class: "botoes" },
      instalar
        ? el("button", { type: "button", class: "primario", onclick: instalarApp }, app.pedido ? "Instalar o app" : "Como instalar")
        : el("button", { type: "button", class: "primario", onclick: (ev) => ligarNotificacoes(ev.currentTarget) }, "Ligar notificações"),
      el("button", { type: "button", class: "discreto", onclick: () => { lembrar("mw-convite-app", "1"); bloco.hidden = true; } }, "Agora não")));
  bloco.hidden = false;
}

async function carregarNotificacoes() {
  if (!estado.eu) return;
  try {
    push.servidor = await api("GET", "/api/notificacoes");
  } catch { /* sem conexão ou sem permissão: fica como estava */ }
}

function mesmaChave(inscricao, chave) {
  const atual = inscricao.options && inscricao.options.applicationServerKey;
  return !atual || !chave || b64u(new Uint8Array(atual)) === chave;
}

/* Ao abrir o app, com a conta carregada: a inscrição que este navegador tem ainda vale para esta conta?
 * Não vale quando o aparelho foi removido em outro lugar, quando a senha foi trocada, quando a chave
 * do servidor mudou ou quando a inscrição era de outra conta. Nesses casos, desfaz aqui também. */
async function conferirNotificacoes() {
  push.inscricao = null;
  push.id = null;
  if (!push.suportado || !estado.eu || window.MW_DEMONSTRACAO) return;
  await carregarNotificacoes();
  const registro = await Promise.race([navigator.serviceWorker.ready, new Promise((r) => setTimeout(() => r(null), 5000))]);
  if (!registro) return;
  const inscricao = await registro.pushManager.getSubscription().catch(() => null);
  if (!inscricao) return;
  const s = push.servidor;
  if (s && (!s.disponivel || !mesmaChave(inscricao, s.chave))) {
    await api("POST", "/api/notificacoes/desligar", { endpoint: inscricao.endpoint }).catch(() => {});
    await inscricao.unsubscribe().catch(() => {});
    return;
  }
  try {
    const r = await api("POST", "/api/notificacoes/conferir", { ...inscricao.toJSON(), instalado: app.instalado });
    if (r.ligado) {
      push.inscricao = inscricao;
      push.id = r.id;
    } else {
      await inscricao.unsubscribe().catch(() => {});
    }
  } catch { /* sem conexão agora: confere na próxima vez que o app abrir */ }
}

/* Chamada direto do toque no botão: o Safari só pede a permissão dentro do gesto, então nada de
 * esperar outra coisa antes do subscribe(). */
async function ligarNotificacoes(botao) {
  const s = push.servidor;
  if (!push.suportado || !s || !s.disponivel) {
    avisar("As notificações não estão disponíveis neste aparelho.", true);
    return;
  }
  if (!app.ativo) {
    avisar("O app ainda está se preparando. Espere alguns segundos e tente de novo.", true);
    return;
  }
  if (botao) botao.disabled = true;
  try {
    const inscricao = await app.ativo.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: deB64u(s.chave) });
    const r = await api("PUT", "/api/notificacoes/inscricao", { ...inscricao.toJSON(), instalado: app.instalado });
    push.inscricao = inscricao;
    push.id = r.id;
    push.servidor = { ...s, aparelhos: r.aparelhos };
    avisar("Notificações ligadas neste aparelho.");
  } catch (e) {
    if (e instanceof ErroApi) avisar(e.message, true);
    else if (Notification.permission === "denied") avisar("As notificações ficaram bloqueadas. Dá para liberar nas permissões do site.", true);
    else if (e && e.name === "InvalidStateError") {
      // Inscrição antiga, feita com outra chave do servidor: desfaz para a próxima tentativa dar certo.
      const velha = await app.ativo.pushManager.getSubscription().catch(() => null);
      if (velha) await velha.unsubscribe().catch(() => {});
      avisar("Era preciso refazer a inscrição deste aparelho. Toque de novo em Ligar notificações.", true);
    } else avisar("Não deu para ligar as notificações agora. Tente de novo em instantes.", true);
  } finally {
    if (botao) botao.disabled = false;
    redesenharNotificacoes();
  }
}

async function desligarNotificacoes(botao) {
  const inscricao = push.inscricao;
  if (!inscricao) return;
  if (botao) botao.disabled = true;
  try {
    const r = await api("POST", "/api/notificacoes/desligar", { endpoint: inscricao.endpoint });
    if (push.servidor) push.servidor = { ...push.servidor, aparelhos: r.aparelhos };
    await inscricao.unsubscribe().catch(() => {});
    push.inscricao = null;
    push.id = null;
    avisar("Notificações desligadas neste aparelho.");
  } catch (e) {
    avisar(e.message, true);
  } finally {
    if (botao) botao.disabled = false;
    redesenharNotificacoes();
  }
}

async function testarNotificacao(botao) {
  if (!push.inscricao) return;
  botao.disabled = true;
  try {
    await api("POST", "/api/notificacoes/teste", { endpoint: push.inscricao.endpoint });
    avisar("Teste enviado. A notificação chega em alguns segundos.");
  } catch (e) {
    avisar(e.message, true);
  } finally {
    botao.disabled = false;
  }
}

async function removerAparelho(a) {
  const ok = await confirmar({ titulo: "Desligar as notificações nesse aparelho?", semSenha: true, botao: "Desligar",
    texto: `${a.aparelho || "Esse aparelho"} deixa de receber os avisos do MeterWatt. Para voltar, é só ligar de novo por lá.` });
  if (!ok) return;
  try {
    const r = await api("DELETE", `/api/notificacoes/aparelhos/${a.id}`);
    push.servidor = { ...push.servidor, aparelhos: r.aparelhos };
    avisar("Pronto: esse aparelho não recebe mais notificações.");
  } catch (e) {
    avisar(e.message, true);
  }
  desenharNotificacoes();
}

/* Sair da conta neste aparelho desliga as notificações dela aqui (o servidor também apaga, por garantia). */
async function desligarNotificacoesAoSair() {
  const inscricao = push.inscricao;
  push.inscricao = null;
  push.id = null;
  push.servidor = null;
  if (!inscricao) return;
  await api("POST", "/api/notificacoes/desligar", { endpoint: inscricao.endpoint }).catch(() => {});
  await inscricao.unsubscribe().catch(() => {});
}

/* ------------------------------------------------------------------ demonstração (casa simulada) */

/* "Ver o app funcionando": o app inteiro com uma casa inventada, sem conta e sem o medidor. As
 * respostas vêm de demonstracao.js, carregado só aqui, que responde às chamadas /api/ dentro do
 * navegador. Serve a quem ainda não tem o medidor, e a quem revisa e testa o app na Play Store. */
const DEMONSTRACAO = "mw-demonstracao";

function modoDemonstracao() {
  try { return sessionStorage.getItem(DEMONSTRACAO) === "1"; } catch { return false; }
}

function entrarNaDemonstracao() {
  try {
    sessionStorage.setItem(DEMONSTRACAO, "1");
  } catch {
    avisar("Este navegador não deixou abrir a demonstração (o armazenamento do site está bloqueado).", true);
    return;
  }
  location.hash = "painel";
  location.reload();
}

function sairDaDemonstracao() {
  try { sessionStorage.removeItem(DEMONSTRACAO); } catch { /* recarregar já basta */ }
  location.hash = "entrar";
  location.reload();
}

function carregarScript(endereco) {
  return new Promise((pronto, falhou) => {
    const script = document.createElement("script");
    script.addEventListener("load", pronto);
    script.addEventListener("error", falhou);
    try { script.src = enderecoDeScript(endereco); } catch (e) { falhou(e); return; }
    document.head.append(script);
  });
}

async function prepararDemonstracao() {
  if (modoDemonstracao() && !window.MW_DEMONSTRACAO) {
    try {
      await carregarScript("/estatico/demonstracao.js");
    } catch {
      try { sessionStorage.removeItem(DEMONSTRACAO); } catch { /* segue no app de verdade */ }
      avisar("Não deu para abrir a demonstração agora. Confira a conexão e tente de novo.", true);
    }
  }
  const ligada = !!window.MW_DEMONSTRACAO;
  $("#faixa-demonstracao").hidden = !ligada;
  $("#sair-demonstracao").hidden = !!window.MW_DEMONSTRACAO_ARQUIVO;     // no arquivo único, não há "fora"
  $$(".convite-demo, .convite-demo-inicio").forEach((e) => { e.hidden = ligada; });
}

/* ------------------------------------------------------------------ sem conexão */

async function entrarNoApp() {
  estado.semConexao = false;
  try {
    estado.info = await api("GET", "/api/publico/info");
    $("#aviso-teste").hidden = !estado.info.email_de_teste;
    $("#link-plano").hidden = !estado.info.plano.disponivel;
  } catch { /* segue sem as informações públicas */ }
  try {
    await carregarEu();
  } catch (e) {
    estado.eu = null;
    if (e.status === 0) estado.semConexao = true;          // não deu nem para saber se a conta está aberta
    else if (e.codigo === "etapa_aguardando_2fa" && !location.hash) location.hash = "2fa";
  }
  await mostrar();
  if (estado.eu) conferirNotificacoes().then(redesenharNotificacoes).catch(() => {});
}

let reconectando = false;
async function reconectar() {
  if (reconectando) return;
  reconectando = true;
  const botao = $("#botao-reconectar");
  botao.disabled = true;
  botao.textContent = "Tentando…";
  try {
    await entrarNoApp();
  } finally {
    reconectando = false;
    botao.disabled = false;
    botao.textContent = "Tentar de novo";
  }
}

/* ------------------------------------------------------------------ conta (no celular) */

function telaConta() {
  const eu = estado.eu;
  $("#conta-quem").textContent = `Você entrou como ${eu.nome} (${eu.email}).`;
  $("#conta-instalar").hidden = !podeInstalar();
  const naoLidos = eu.avisos_nao_lidos ? `${eu.avisos_nao_lidos} não lido(s)` : "nenhum novo";
  $("#conta-avisos").textContent = push.suportado && push.servidor && push.servidor.disponivel
    ? `${naoLidos}, notificações ${push.inscricao ? "ligadas" : "desligadas"}` : naoLidos;
  const cobranca = estado.info && estado.info.plano;
  $("#conta-plano-atual").textContent = cobranca && !cobranca.disponivel ? "sem cobrança por enquanto" : eu.plano === "casa" ? "plano Casa" : "plano grátis";
  const casas = (eu.casas || []).length;
  $("#conta-operacao").hidden = !eu.admin;
  $("#conta-compartilhar").textContent = casas ? `você vê ${casas === 1 ? "1 outra casa" : `${casas} outras casas`}` : "alguém da família vê o painel";
}

/* ------------------------------------------------------------------ qualidade da energia */

const FAIXA_NOME = { adequada: "Adequada", precaria: "Precária", critica: "Crítica" };
const EVENTO_NOME = {
  falta_energia: () => "Falta de energia",
  falta_fase: (e) => `Fase ${e.fase} sem energia ou sem sinal`,
  tensao_critica: (e) => `Tensão crítica: ${e.min_v < e.nominal ? `${fmt.num(e.min_v, 1)} V` : `${fmt.num(e.max_v, 1)} V`}${e.fase > 1 ? ` (fase ${e.fase})` : ""}`,
};

function quandoEvento(e) {
  const ini = new Date(e.inicio), fim = new Date(e.fim);
  const dia = (d) => d.toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit" });
  const hora = (d) => d.toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
  return dia(ini) === dia(fim) ? `${dia(ini)}, das ${hora(ini)} às ${hora(fim)}` : `${dia(ini)} ${hora(ini)} a ${dia(fim)} ${hora(fim)}`;
}

function duracao(min) {
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60), r = min % 60;
  return r ? `${h} h ${r} min` : `${h} h`;
}

async function desenharQualidade() {
  const r = await api("GET", "/api/qualidade?dias=30");
  const bloco = $("#bloco-qualidade");
  bloco.hidden = !r.disponivel && !r.eventos.length;
  if (bloco.hidden) return;
  const varias = new Set(r.medidores.map((q) => q.id)).size > 1;
  $("#qe-fases").replaceChildren(...r.medidores.map((q) => {
    const fases = r.medidores.filter((x) => x.id === q.id).length > 1;
    const titulo = [varias ? q.apelido : null, fases ? `Fase ${q.fase}` : null].filter(Boolean).join(", ") || "Tensão";
    const barra = el("div", { class: "qe-barra", role: "img",
      "aria-label": Object.entries(q.fracao).map(([k, v]) => `${FAIXA_NOME[k]}: ${fmt.num(v * 100, 1)}%`).join(", ") });
    const legenda = el("ul", { class: "qe-legenda" });
    for (const k of ["adequada", "precaria", "critica"]) {
      const parte = el("span", { class: `qe-${k}` });
      parte.style.flexGrow = String(q.fracao[k]);
      if (q.fracao[k] > 0) barra.append(parte);
      legenda.append(el("li", { class: `qe-${k}` }, el("strong", {}, `${FAIXA_NOME[k]} `),
        `${fmt.num(q.fracao[k] * 100, q.fracao[k] && q.fracao[k] < 0.01 ? 1 : 0)}% do tempo`));
    }
    const quando = (x) => new Date(x.quando).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
    const grafico = el("div", { class: "qe-grafico", role: "img" });
    const caixa = el("section", { class: "qe-fase" },
      el("h3", {}, `${titulo} (${q.nominal} V)`), barra, legenda,
      el("p", { class: "dica" }, `Menor: ${fmt.num(q.menor.v, 1)} V em ${quando(q.menor)}. Maior: ${fmt.num(q.maior.v, 1)} V em ${quando(q.maior)}. `
        + `${q.intervalos} intervalos de 10 minutos medidos.`),
      grafico);
    requestAnimationFrame(() => MWGraficos.desenharTensao(grafico, q));
    return caixa;
  }));
  const eventos = r.eventos.slice(0, 20);
  $("#qe-eventos").replaceChildren(eventos.length
    ? el("table", {}, el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Quando"), el("th", { scope: "col" }, "O quê"),
      el("th", { scope: "col" }, "Duração"))),
    el("tbody", {}, ...eventos.map((e) => el("tr", {}, el("td", {}, quandoEvento(e)),
      el("td", {}, EVENTO_NOME[e.tipo](e), varias ? ` em ${e.medidor}` : "", e.simulado ? el("span", { class: "etiqueta simulado" }, "simulado") : null),
      el("td", {}, duracao(e.duracao_min))))))
    : el("p", { class: "dica" }, `Nenhuma falta de energia (de ${r.falta_minima_min} minutos ou mais) nem tensão crítica nos últimos ${r.dias} dias.`));
  $("#qe-planilha").onclick = () => baixarQualidade(r);
}

function baixarQualidade(r) {
  const linhas = [["tipo", "medidor", "fase", "inicio", "fim", "duracao_min", "tensao_min_v", "tensao_media_v", "tensao_max_v"]];
  for (const e of r.eventos) linhas.push([e.tipo, e.medidor, e.fase ?? "", e.inicio, e.fim, e.duracao_min, e.min_v ?? "", "", e.max_v ?? ""]);
  for (const q of r.medidores) {
    for (const d of q.dias) linhas.push(["tensao_do_dia", q.apelido, q.fase, d.dia, d.dia, "", d.min, d.media, d.max]);
  }
  const celula = (c) => {
    const t = typeof c === "number" ? String(c).replace(".", ",") : String(c);
    return /[;"\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
  };
  const csv = linhas.map((l) => l.map(celula).join(";")).join("\r\n");
  const arquivo = new Blob(["﻿" + csv], { type: "text/csv;charset=utf-8" });
  const a = el("a", { href: URL.createObjectURL(arquivo), download: `meterwatt-qualidade-${new Date().toISOString().slice(0, 10)}.csv` });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

/* ------------------------------------------------------------------ Home Assistant */

/* ------------------------------------------------------------------ operação do servidor (só administradores) */

function duracao(segundos) {
  if (segundos === null || segundos === undefined) return "nunca";
  if (segundos < 90) return `${Math.round(segundos)} s`;
  if (segundos < 5400) return `${Math.round(segundos / 60)} min`;
  if (segundos < 172800) return `${fmt.num(segundos / 3600, segundos < 36000 ? 1 : 0)} h`;
  return `${Math.round(segundos / 86400)} dias`;
}

async function telaOperacao() {
  let d;
  try {
    d = await api("GET", "/api/operacao");
  } catch (e) {
    if (e.codigo !== "precisa_passkey") throw e;
    $("#op-conteudo").hidden = true;
    $("#op-precisa").hidden = false;
    $("#op-precisa-texto").textContent = e.message;
    return;
  }
  $("#op-precisa").hidden = true;
  $("#op-conteudo").hidden = false;
  desenharOperacao(d);
}

function desenharOperacao(d) {
  const m = d.medidores, f = d.firmware, c = d.copias, b = d.banco;
  // Cada número diz em palavras se está bem: a cor só acompanha.
  const tile = (titulo, valor, detalhe, bem) => el("li", { class: `op-numero ${bem ? "op-bem" : "op-atencao"}` },
    el("span", { class: "op-titulo" }, titulo), el("strong", {}, valor),
    el("span", { class: "op-detalhe" }, (bem ? "" : "Atenção: ") + detalhe));
  const copiaH = c.mais_nova_horas;
  $("#op-numeros").replaceChildren(
    tile("Medidores online", `${m.online} de ${m.total}`,
      !m.total ? "nenhum medidor pareado" : m.offline ? `${m.offline} sem contato` : "todos conectados", m.offline === 0),
    tile("Firmware", f.mais_nova ? `${f.atualizados} de ${m.total}` : "—",
      f.mais_nova ? `na versão ${f.mais_nova}` : "nenhuma versão publicada", !f.mais_nova || f.atualizados === m.total),
    tile("Cópia mais nova", !c.automaticas ? "desligada" : copiaH === null ? "nenhuma" : `há ${duracao(copiaH * 3600)}`,
      c.automaticas ? `${c.quantidade} guardada(s), limite ${c.limite_horas} h` : "ligue MW_BACKUP_AUTOMATICO",
      c.automaticas && copiaH !== null && copiaH <= c.limite_horas),
    tile("Banco", `${fmt.num(b.tamanho_mb, 1)} MB`, `aviso em ${b.alerta_mb} MB`, b.tamanho_mb < b.alerta_mb));

  $("#op-avisos-titulo").textContent = `Avisos do vigia (últimos ${d.avisos_dias} dias)`;
  const quando = (iso) => new Date(iso).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  $("#op-avisos").replaceChildren(...(d.avisos.length
    ? d.avisos.map((a) => el("li", {}, el("span", {}, a.assunto), el("span", { class: "dica" }, quando(a.quando))))
    : [el("li", { class: "dica" }, "Nenhum aviso. Cada um também vai por e-mail para MW_EMAIL_SEGURANCA.")]));

  const ea = d.erros_app;
  $("#op-erros-titulo").textContent = `Erros no app (últimos ${ea.dias} dias${ea.total ? `, ${ea.total} no total` : ""})`;
  $("#op-erros").replaceChildren(...(ea.erros.length
    ? ea.erros.map((e) => el("li", {}, el("span", {}, el("strong", {}, `${e.vezes}×`), " ", e.mensagem),
      el("span", { class: "dica" }, `${e.onde}, tela ${e.tela || "?"}, ${e.navegador}${e.versao ? `, app ${e.versao}` : ""}, último ${quando(e.ultima)}`)))
    : [el("li", { class: "dica" }, "Nenhum erro de JavaScript no navegador das pessoas.")]));

  $("#op-offline").replaceChildren(...(m.offline_lista.length
    ? m.offline_lista.map((o) => el("li", {}, el("code", {}, o.id),
      el("span", { class: "dica" }, `${o.sem_contato_s === null ? "nunca mandou leitura" : `sem contato há ${duracao(o.sem_contato_s)}`}${o.fw ? `, firmware ${o.fw}` : ""}`)))
    : [el("li", { class: "dica" }, m.total ? "Todos os medidores mandaram leitura nos últimos segundos." : "Nenhum medidor pareado.")]));
  if (m.offline > m.offline_lista.length) $("#op-offline").append(el("li", { class: "dica" }, `e mais ${m.offline - m.offline_lista.length}`));

  $("#op-versoes tbody").replaceChildren(...(f.versoes.length
    ? f.versoes.map((v) => el("tr", {}, el("td", {}, el("code", {}, v.versao === "?" ? "desconhecida" : v.versao)), el("td", {}, String(v.medidores))))
    : [el("tr", {}, el("td", { colspan: "2", class: "dica" }, "Nenhum medidor."))]));
  $("#op-publicadas").replaceChildren(...(f.publicadas.length
    ? f.publicadas.map((p) => el("li", {}, el("span", {}, "Publicada ", el("code", {}, p.versao)),
      el("span", { class: "dica" }, p.retirado ? "retirada" : `oferecida a ${p.percentual}% dos medidores, ${p.medidores_com_ela} já nela`)))
    : [el("li", { class: "dica" }, "Nenhuma versão publicada pela internet (python -m meterwatt --publicar-firmware).")]));

  const linha = (termo, valor) => [el("dt", {}, termo), el("dd", {}, valor)];
  const conf = b.conferencia, ext = c.externa, s = d.servidor;
  $("#op-banco").replaceChildren(
    ...linha("Conferência diária", conf ? `${conf.integro ? "banco inteiro" : "DEFEITO encontrado"}, há ${duracao(b.conferido_ha_h * 3600)}` : "ainda não rodou"),
    ...linha("Cópia externa", !ext ? "não configurada (MW_BACKUP_S3_*)"
      : ext.envio_horas === null ? "nenhuma enviada ainda" : `enviada há ${duracao(ext.envio_horas * 3600)}`),
    ...(ext ? linha("Teste de restauração", ext.conferencia_horas === null ? "ainda não rodou" : `há ${duracao(ext.conferencia_horas * 3600)}`) : []),
    ...(ext && ext.ultimo_erro ? linha("Último erro", ext.ultimo_erro) : []));
  $("#op-servidor").replaceChildren(
    ...linha("Versão", `${s.versao} (${s.modo})`),
    ...linha("Ligado há", duracao(s.ligado_ha_s)),
    ...linha("MQTT", s.mqtt),
    ...linha("E-mails na fila", String(s.emails_na_fila)),
    ...linha("Aviso de fora do ar", !s.pulso ? "não configurado (MW_PULSO_URL)"
      : s.pulso.ha_min === null ? `para ${s.pulso.site}, ainda nenhum sinal (sai a cada 5 min)`
      : s.pulso.enviado ? `último sinal para ${s.pulso.site} há ${duracao(s.pulso.ha_min * 60)}`
      : `NÃO enviado há ${duracao(s.pulso.ha_min * 60)}: ${s.pulso.motivo}`),
    ...linha("Contas", `${d.contas.total} (${d.contas.com_medidor} com medidor)`));
  $("#op-quando").textContent = `Atualizado às ${new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`;
}

async function telaIntegracao() {
  $("#ha-nova").hidden = true;
  desenharChaves(await api("GET", "/api/integracao"));
}

function desenharChaves(r) {
  const quando = (iso) => new Date(iso).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
  $("#ha-chaves").replaceChildren(...(r.chaves.length ? r.chaves.map((c) => el("li", {},
    el("span", {}, el("strong", {}, c.nome), `, criada em ${quando(c.criada_em)}`, c.ultimo_uso ? `, usada por último em ${quando(c.ultimo_uso)}` : ", ainda não usada"),
    el("button", { type: "button", class: "discreto perigo", onclick: async () => {
      try { desenharChaves(await api("DELETE", `/api/integracao/${c.id}`)); $("#ha-nova").hidden = true; avisar(`Chave "${c.nome}" cancelada.`); }
      catch (e) { avisar(e.message, true); }
    } }, "Cancelar")))
    : [el("li", { class: "dica" }, "Nenhuma chave ainda.")]));
  $("#form-ha button").disabled = r.chaves.length >= r.maximo;
}

function yamlHomeAssistant(chave) {
  const sensor = (nome, id, campo, unidade, classe, estado) => [
    `      - name: "${nome}"`, `        unique_id: ${id}`, `        value_template: "{{ value_json.${campo} }}"`,
    `        unit_of_measurement: "${unidade}"`, `        device_class: ${classe}`, `        state_class: ${estado}`];
  return ["rest:", `  - resource: ${location.origin}/api/integracao/estado`, "    headers:", `      Authorization: "Bearer ${chave}"`,
    "    scan_interval: 30", "    sensor:",
    ...sensor("MeterWatt potência", "meterwatt_potencia", "potencia_w", "W", "power", "measurement"),
    ...sensor("MeterWatt energia", "meterwatt_energia", "energia_total_kwh", "kWh", "energy", "total_increasing"),
    ...sensor("MeterWatt consumo de hoje", "meterwatt_kwh_hoje", "kwh_hoje", "kWh", "energy", "total_increasing"),
    ...sensor("MeterWatt tensão", "meterwatt_tensao", "tensao_v", "V", "voltage", "measurement")].join("\n");
}

function ligarIntegracao() {
  formulario($("#form-ha"), async (d, form) => {
    // A chave vale até ser cancelada, mesmo depois de trocar a senha: por isso a senha de novo.
    let r = null;
    await confirmar({ titulo: "Criar chave de integração", texto: "Quem tiver a chave vê o consumo da casa até você cancelá-la.",
      botao: "Criar chave", pedirCodigo: !!(estado.eu && estado.eu.dois_fatores),
      enviar: async (c) => { r = await api("POST", "/api/integracao", { nome: d.nome, ...c }); } });
    if (!r) return;
    form.reset();
    desenharChaves(r);
    $("#ha-yaml").textContent = yamlHomeAssistant(r.chave);
    $("#ha-nova").hidden = false;
    $("#ha-nova").scrollIntoView({ behavior: "smooth", block: "start" });
  });
  $("#ha-copiar").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("#ha-yaml").textContent);
      avisar("Copiado.");
    } catch {
      const faixa = document.createRange();
      faixa.selectNodeContents($("#ha-yaml"));
      getSelection().removeAllRanges();
      getSelection().addRange(faixa);
      avisar("Selecionei o texto: copie com Ctrl+C (ou segure o dedo no celular).");
    }
  });
}

/* ------------------------------------------------------------------ compartilhar a casa */

/* O link do convite, guardado só nesta aba enquanto a pessoa entra ou cria a conta. */
function conviteGuardado(token) {
  try {
    if (token === undefined) return sessionStorage.getItem("mw-convite-casa");
    if (token === null) sessionStorage.removeItem("mw-convite-casa");
    else sessionStorage.setItem("mw-convite-casa", token);
  } catch { /* sem armazenamento: a pessoa abre o link de novo */ }
  return null;
}

const nomeDaCasa = () => {
  const c = estado.casa && ((estado.eu && estado.eu.casas) || []).find((x) => x.dono_id === estado.casa);
  return c ? c.nome : null;
};

async function telaCompartilhar(token) {
  const cartao = $("#cp-convite");
  cartao.hidden = !token;
  if (token) {
    $("#cp-convite-texto").textContent = `Alguém convidou ${estado.eu.email} para ver o painel de uma casa no MeterWatt. Você só vê: não muda nada na casa de quem convidou, e ninguém vê a sua.`;
    $("#cp-convite-erro").textContent = "";
    $("#cp-aceitar").onclick = async () => {
      try {
        const r = await api("POST", "/api/casa/aceitar", { token });
        await carregarEu();
        estado.casa = r.dono_id;
        lembrar("mw-casa", String(r.dono_id));
        avisar(`Pronto: você vê a casa de ${r.nome}. Troque de casa no alto do Painel.`);
        ir("painel");
      } catch (e) { $("#cp-convite-erro").textContent = e.message; }
    };
  }
  desenharCompartilhar(await api("GET", "/api/casa"));
}

function desenharCompartilhar(r) {
  const quando = (iso) => new Date(iso).toLocaleDateString("pt-BR");
  const pessoas = r.pessoas.map((p) => el("li", {}, el("span", {}, el("strong", {}, p.nome), ` (${p.email}), desde ${quando(p.desde)}`),
    el("button", { type: "button", class: "discreto perigo", onclick: async () => {
      try { desenharCompartilhar(await api("DELETE", `/api/casa/pessoas/${p.id}`)); avisar(`${p.nome} não vê mais a sua casa.`); }
      catch (e) { avisar(e.message, true); }
    } }, "Tirar o acesso")));
  const convites = r.convites.map((c) => el("li", {}, el("span", {}, `${c.email}: convite enviado, vale até ${quando(c.expira_em)}`),
    el("button", { type: "button", class: "discreto", onclick: async () => {
      try { desenharCompartilhar(await api("DELETE", `/api/casa/convites/${c.id}`)); avisar("Convite cancelado."); }
      catch (e) { avisar(e.message, true); }
    } }, "Cancelar")));
  $("#cp-pessoas").replaceChildren(...pessoas, ...convites);
  if (!pessoas.length && !convites.length) $("#cp-pessoas").replaceChildren(el("li", { class: "dica" }, "Ninguém além de você vê a sua casa."));
  $("#cp-casas-bloco").hidden = !r.casas.length;
  $("#cp-casas").replaceChildren(...r.casas.map((c) => el("li", {}, el("span", {}, el("strong", {}, `Casa de ${c.nome}`), `, desde ${quando(c.desde)}`),
    el("button", { type: "button", class: "discreto perigo", onclick: async () => {
      try {
        desenharCompartilhar(await api("DELETE", `/api/casa/casas/${c.dono_id}`));
        if (estado.casa === c.dono_id) { estado.casa = null; lembrar("mw-casa", ""); }
        await carregarEu();
        avisar(`Você não vê mais a casa de ${c.nome}.`);
      } catch (e) { avisar(e.message, true); }
    } }, "Deixar de ver"))));
}

function ligarCompartilhar() {
  formulario($("#form-convidar"), async (d, form) => {
    // A senha de novo: o acesso continua depois de trocar a senha, então quem roubou só a sessão não se convida.
    let r = null;
    await confirmar({ titulo: "Convidar para ver a casa", texto: `${d.email} vai ver o consumo da sua casa até você tirar o acesso.`,
      botao: "Enviar convite", pedirCodigo: !!(estado.eu && estado.eu.dois_fatores),
      enviar: async (c) => { r = await api("POST", "/api/casa/convites", { email: d.email, ...c }); } });
    if (!r) return;
    desenharCompartilhar(r);
    form.reset();
    avisar(r.aviso || "Convite enviado por e-mail.");
  });
}

/* ------------------------------------------------------------------ plano e cobrança */

async function telaPlano() {
  let r = await api("GET", "/api/plano");
  if (r.assinatura && r.assinatura.status === "pendente") r = await api("POST", "/api/plano/atualizar");   // voltando da página de pagamento
  desenharPlano(r);
}

function desenharPlano(r) {
  $("#plano-teste").hidden = !r.modo_teste || app.daPlayStore;
  estado.eu.plano = r.plano;
  const caixa = $("#plano-conteudo");
  if (!r.disponivel) {
    caixa.replaceChildren(el("div", { class: "vazio" }, el("h2", {}, "Sem cobrança por enquanto"),
      el("p", {}, `O MeterWatt está em fase de testes e a assinatura ainda não foi ligada. ${r.limite_pago == null ? "Cada conta pode ter quantos medidores quiser." : `Cada conta pode ter até ${r.limite_pago} medidores.`}`)));
    return;
  }
  const a = r.assinatura;
  const ativa = r.plano === "casa";
  const medidores = (n) => n == null ? "medidores sem limite" : `${n} medidor${n === 1 ? "" : "es"}`;
  const acao = () => {
    if (a && a.status === "ativa") {
      return [el("p", { class: "valor-sub" }, a.proxima_cobranca ? `Próxima cobrança em ${fmt.quando(a.proxima_cobranca).split(",")[0]}.` : "Assinatura ativa."),
        el("button", { class: "secundario perigo", type: "button", onclick: cancelarPlano }, "Cancelar assinatura")];
    }
    if (a && a.status === "cancelada" && ativa) {
      return [el("p", { class: "valor-sub" }, `Assinatura cancelada. O plano Casa continua valendo até ${fmt.quando(a.valida_ate).split(",")[0]}, sem novas cobranças.`)];
    }
    if (app.daPlayStore) return [el("p", { class: "valor-sub" }, "A assinatura não está disponível no app da Play Store.")];
    return [a && a.status === "pendente" ? el("p", { class: "valor-sub" }, "Há um pagamento esperando você terminar.") : null,
      el("button", { class: "primario", type: "button", onclick: assinarPlano }, a && a.status === "pendente" ? "Continuar o pagamento" : "Assinar o plano Casa")];
  };
  caixa.replaceChildren(el("div", { class: "planos" },
    el("article", { class: `bloco plano${ativa ? "" : " vigente"}` },
      el("h2", {}, "Grátis"), el("p", { class: "valor-grande" }, "R$ 0"),
      el("ul", {}, el("li", {}, medidores(r.limite_gratis)), el("li", {}, "Painel, meta do mês, consumo fantasma, avisos e o simulador E se eu…?"), el("li", {}, "Privacidade completa: cópia, exclusão e duas etapas")),
      ativa ? null : el("p", { class: "atual-marca" }, "Seu plano atual")),
    el("article", { class: `bloco plano destaque${ativa ? " vigente" : ""}` },
      el("h2", {}, "Casa"), app.daPlayStore ? null : el("p", { class: "valor-grande" }, `${fmt.reais(r.preco_mensal)} `, el("small", {}, "por mês")),
      el("ul", {}, el("li", {}, `${r.limite_pago == null ? "Medidores sem limite" : `Até ${medidores(r.limite_pago)}`}: casa, edícula, ar-condicionado em circuito separado`), el("li", {}, "Tudo do plano grátis"), el("li", {}, "Cancele quando quiser, aqui mesmo")),
      ativa ? el("p", { class: "atual-marca" }, "Seu plano atual") : null,
      ...acao())),
  el("p", { class: "dica" }, `Você tem ${medidores(r.medidores)} na conta. `
    + (app.daPlayStore ? "" : "O pagamento é feito na página do Mercado Pago: o MeterWatt nunca vê o número do cartão. ")
    + "Se cancelar, nada é apagado: os medidores e o histórico continuam, só não dá para parear além do limite do plano grátis."));
}

async function assinarPlano(ev) {
  ev.target.disabled = true;
  try {
    const r = await api("POST", "/api/plano/assinar");
    const destino = new URL(r.link, location.href);
    if (destino.origin === location.origin) location.hash = destino.hash;      // página de pagamento de teste
    else if (destino.protocol === "https:") location.href = destino.href;      // página do Mercado Pago
    else throw new Error("O endereço de pagamento veio em formato inesperado.");
  } catch (e) {
    avisar(e.message, true);
    ev.target.disabled = false;
  }
}

async function cancelarPlano() {
  const ok = await confirmar({ titulo: "Cancelar a assinatura?", semSenha: true, botao: "Cancelar assinatura",
    texto: "Não haverá novas cobranças. O plano Casa continua até o fim do período já pago. Nenhum medidor e nenhum dado são apagados." });
  if (!ok) return;
  try {
    desenharPlano(await api("POST", "/api/plano/cancelar"));
    avisar("Assinatura cancelada.");
  } catch (e) { avisar(e.message, true); }
}

function telaPagamentoTeste(referencia) {
  estado.referenciaTeste = referencia;
  $("#teste-valor").textContent = estado.info ? `${fmt.reais(estado.info.plano.preco_mensal)} por mês (de mentira)` : "";
}

function ligarPagamentoTeste() {
  const decidir = async (aprovado) => {
    try {
      const r = await api("POST", "/api/plano/pagamento-teste", { referencia: estado.referenciaTeste, aprovado });
      avisar(r.plano === "casa" ? "Pagamento de teste aprovado: plano Casa ativo." : "Pagamento de teste recusado.");
      ir("plano");
    } catch (e) { avisar(e.message, true); ir("plano"); }
  };
  $("#teste-aprovar").addEventListener("click", () => decidir(true));
  $("#teste-recusar").addEventListener("click", () => decidir(false));
}

/* ------------------------------------------------------------------ página inicial */

/* Valores típicos de consumo em espera, em watts. São referências arredondadas (etiquetas de
 * fabricantes e medições públicas); cada casa é diferente, e é por isso que a página deixa corrigir. */
const APARELHOS_EM_ESPERA = [
  ["Roteador Wi-Fi e modem (sempre ligados)", 10, 1],
  ["TV na tomada, desligada no controle", 1, 1],
  ["Decodificador de TV ou TV box", 8, 0],
  ["Videogame em modo de espera", 8, 0],
  ["Micro-ondas com relógio", 2, 1],
  ["Computador em suspensão, com monitor", 4, 0],
  ["Caixa de som, soundbar ou home theater", 4, 0],
  ["Assistente de voz ou caixinha inteligente", 3, 0],
  ["Ar-condicionado split em espera", 2, 0],
  ["Carregador na tomada, sem o celular", 0.3, 2],
  ["Impressora ligada sem imprimir", 3, 0],
  ["Cafeteira, air fryer ou forno com painel aceso", 1, 0],
];

const demo = (() => {
  let timer = 0, valor = 412;
  const visorDemo = criarVisor($("#visor-demo"));
  const mostrarDemo = (texto) => visorDemo.mostrar(texto, "W");
  const roteiro = [[412, "geladeira e luzes"], [1712, "micro-ondas ligou"], [1698, "micro-ondas ligou"], [398, "micro-ondas desligou"], [5810, "alguém entrou no banho"],
    [5795, "alguém entrou no banho"], [405, "banho acabou"], [262, "geladeira desligou"], [74, "madrugada: só o consumo fantasma"], [71, "madrugada: só o consumo fantasma"]];
  let passo = 0;
  function andar() {
    const [w, legenda] = roteiro[passo % roteiro.length];
    passo++;
    valor = w + Math.round((Math.random() - 0.5) * 6);
    mostrarDemo(String(valor));
    $("#demo-legenda").textContent = `${legenda} (demonstração com dados simulados)`;
  }
  return {
    ligar(sim) {
      clearInterval(timer);
      timer = 0;
      if (!sim) return;
      andar();
      timer = setInterval(() => { if (!document.hidden) andar(); }, 2600);
    },
  };
})();

function calcular() {
  let watts = 0;
  $$("#calc-lista .calc-item").forEach((item) => {
    watts += Number(item.dataset.qtd) * (numeroDigitado($("input", item).value) || 0);
  });
  const tarifa = numeroDigitado($("#calc-tarifa").value);
  const kwhMes = watts * 24 * 365 / 12 / 1000;          // mês médio: um ano dividido por 12
  const valido = Number.isFinite(tarifa) && tarifa > 0 && tarifa <= 10;
  $("#calc-watts").textContent = `${fmt.num(watts, watts % 1 ? 1 : 0)} W`;
  $("#calc-ano").textContent = valido ? `${fmt.reais(kwhMes * 12 * tarifa)} por ano` : "Informe a tarifa";
  $("#calc-detalhe").textContent = `${fmt.num(kwhMes, 1)} kWh por mês${valido ? `, ou ${fmt.reais(kwhMes * tarifa)} em cada conta de luz` : ""}.`;
  estado.calculo = { watts, ano: valido ? kwhMes * 12 * tarifa : null };
}

function ligarInicio() {
  $("#calc-lista").replaceChildren(...APARELHOS_EM_ESPERA.map(([nome, w, qtd]) => {
    const conta = el("output", {}, String(qtd));
    const item = el("div", { class: "calc-item", "data-qtd": String(qtd) });
    const mudar = (d) => {
      const n = Math.max(0, Math.min(9, Number(item.dataset.qtd) + d));
      item.dataset.qtd = String(n);
      conta.textContent = String(n);
      calcular();
    };
    item.append(el("span", { class: "calc-nome" }, nome),
      el("label", { class: "calc-w" }, el("input", { inputmode: "decimal", value: String(w).replace(".", ","), "aria-label": `Watts em espera: ${nome}`, oninput: calcular }), " W"),
      el("div", { class: "calc-qtd" },
        el("button", { type: "button", class: "discreto", "aria-label": `Menos um: ${nome}`, onclick: () => mudar(-1) }, "−"), conta,
        el("button", { type: "button", class: "discreto", "aria-label": `Mais um: ${nome}`, onclick: () => mudar(1) }, "+")));
    return item;
  }));
  $("#calc-tarifa").addEventListener("input", calcular);
  calcular();
  $$("[data-rolar]").forEach((a) => a.addEventListener("click", (ev) => {
    ev.preventDefault();
    const alvo = document.getElementById(a.dataset.rolar);
    alvo.scrollIntoView({ behavior: semMovimento ? "auto" : "smooth", block: "start" });
    if (a.dataset.rolar === "fila") setTimeout(() => $("#form-fila [name=email]").focus({ preventScroll: true }), 400);
  }));
  $("#calc-compartilhar").addEventListener("click", async () => {
    const c = estado.calculo;
    const texto = `Fiz a conta do consumo fantasma lá de casa: ${fmt.num(c.watts, c.watts % 1 ? 1 : 0)} W ligados o dia inteiro sem ninguém usar`
      + `${c.ano != null ? `, uns ${fmt.reais(c.ano)} por ano` : ""}. Faça a sua:`;
    const url = `${location.origin}/?o=calculadora`;
    try {
      if (navigator.share) await navigator.share({ title: "Consumo fantasma", text: texto, url });
      else { await navigator.clipboard.writeText(`${texto} ${url}`); avisar("Texto copiado. É só colar onde quiser."); }
    } catch { /* a pessoa fechou a janela de compartilhar */ }
  });
  formulario($("#form-fila"), async (d, form) => {
    const origem = new URLSearchParams(location.search).get("o");
    const r = await api("POST", "/api/espera", { email: d.email, aceite: !!d.aceite, convite: estado.convite || null, origem });
    form.reset();
    $("#fila-sucesso").textContent = r.mensagem;
    $("#fila-sucesso").hidden = false;
  });
  $("#botao-sair-fila").addEventListener("click", async () => {
    try {
      const r = await api("POST", "/api/espera/sair", { token: estado.tokenFila });
      $("#sair-estado").replaceChildren(el("p", { class: "texto-grande" }, r.mensagem), el("p", {}, el("a", { href: "#inicio" }, "Voltar ao início")));
    } catch (e) {
      $("#sair-estado").replaceChildren(el("p", { class: "texto-grande" }, e.message), el("p", {}, el("a", { href: "#inicio" }, "Voltar ao início")));
    }
  });
}

function telaInicio() {
  $("#inicio-entrar").textContent = estado.eu ? "Abrir o painel" : "Entrar";
  $("#inicio-entrar").setAttribute("href", estado.eu ? "#painel" : "#entrar");
  $("#convite-aviso").hidden = !estado.convite;
  const n = estado.info ? estado.info.na_lista_de_espera : 0;
  $("#fila-total").hidden = n < 10;                       // fila vazia não ajuda ninguém a decidir
  $("#fila-total").textContent = `${n} pessoas já confirmaram o lugar na fila.`;
}

async function telaFila(token) {
  const titulo = $("#fila-estado-titulo"), caixa = $("#fila-estado");
  titulo.textContent = "Confirmando o seu lugar…";
  caixa.replaceChildren();
  try {
    const r = await api("POST", "/api/espera/confirmar", { token });
    titulo.textContent = `Você é o número ${r.posicao} da fila`;
    const campo = el("input", { value: r.link_de_convite, readonly: true, "aria-label": "Seu link de convite" });
    caixa.replaceChildren(
      el("p", { class: "texto-grande" }, `E-mail confirmado. São ${r.total} pessoa(s) na lista${r.indicados ? `, e ${r.indicados} veio(vieram) pelo seu convite` : ""}.`),
      el("p", { class: "texto" }, "Quer subir na fila? Cada pessoa que entrar pelo seu link e confirmar o e-mail passa você para a frente de quem convidou menos."),
      el("div", { class: "renomear" }, campo, el("button", { class: "primario", type: "button", onclick: async () => {
        try { await navigator.clipboard.writeText(r.link_de_convite); avisar("Link copiado."); } catch { campo.select(); }
      } }, "Copiar link")),
      el("p", { class: "dica" }, "Guarde o e-mail que você recebeu: o link dele mostra a sua posição atualizada e também serve para sair da lista."),
      el("p", {}, el("a", { href: "#inicio" }, "Voltar ao início")));
  } catch (e) {
    titulo.textContent = "Não deu para confirmar";
    caixa.replaceChildren(el("p", { class: "texto-grande" }, e.message), el("p", {}, el("a", { href: "#inicio" }, "Voltar ao início")));
  }
}

/* ------------------------------------------------------------------ diálogos */

function fecharDialogos() {
  $$("dialog[open]").forEach((d) => d.close());
}

/* Pede confirmação (e, se for o caso, senha e código). Devolve os dados ou null. */
function confirmar({ titulo, texto, botao, semSenha = false, pedirCodigo = false, frase = false, enviar = null }) {
  const d = $("#dialogo-confirmar");
  const form = $("#form-confirmar");
  form.reset();
  $(".erro", form).textContent = "";
  $("#confirmar-titulo").textContent = titulo;
  $("#confirmar-texto").textContent = texto;
  $("#confirmar-botao").textContent = botao;
  $("#confirmar-botao").classList.toggle("perigo", /Excluir|Apagar|Remover|Desativar|Desligar|Parar/.test(botao));
  $('[data-campo="senha"]', form).hidden = semSenha;
  $('[data-campo="codigo"]', form).hidden = !pedirCodigo;
  $('[data-campo="frase"]', form).hidden = !frase;
  d.showModal();
  (frase ? form.elements.frase : semSenha ? $("#confirmar-botao") : form.elements.senha).focus();
  return new Promise((resolver) => {
    let resultado = null;
    const aoEnviar = async (ev) => {
      ev.preventDefault();
      const erro = $(".erro", form);
      erro.textContent = "";
      if (frase && form.elements.frase.value.trim().toUpperCase() !== "EXCLUIR") { erro.textContent = "Digite EXCLUIR para confirmar."; return; }
      const dados = semSenha ? {} : { senha: form.elements.senha.value, codigo: pedirCodigo ? form.elements.codigo.value : undefined };
      if (!semSenha && !dados.senha) { erro.textContent = "Digite a sua senha."; return; }
      if (pedirCodigo && !dados.codigo) { erro.textContent = "Digite o código do autenticador."; return; }
      $("#confirmar-botao").disabled = true;
      try {
        if (enviar) await enviar(dados);
        resultado = dados;
        d.close();
      } catch (e) {
        erro.textContent = e.message;
      } finally {
        $("#confirmar-botao").disabled = false;
      }
    };
    const cancelar = () => d.close();
    form.addEventListener("submit", aoEnviar);
    $('[data-acao="cancelar"]', form).addEventListener("click", cancelar);
    d.addEventListener("close", () => {
      form.removeEventListener("submit", aoEnviar);
      $('[data-acao="cancelar"]', form).removeEventListener("click", cancelar);
      form.reset();
      resolver(resultado);
    }, { once: true });
  });
}

/* ------------------------------------------------------------------ partículas (telas de entrada) */

const particulas = (() => {
  const canvas = $("#particulas");
  const c = canvas.getContext("2d");
  let pontos = [], ligado = false, quadro = 0, larg = 0, alt = 0;
  const mouse = { x: -9999, y: -9999 };
  const cores = ["255,176,32", "54,227,255", "255,79,216", "167,139,250"];

  const leve = () => document.documentElement.classList.contains("fx-leve");
  let ultimo = 0;

  function medir() {
    const dpr = leve() ? 1 : Math.min(2, window.devicePixelRatio || 1);
    larg = innerWidth; alt = innerHeight;
    canvas.width = larg * dpr; canvas.height = alt * dpr;
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    // As linhas entre partículas crescem com o quadrado da quantidade: no modo leve, metade delas.
    const n = Math.round(Math.min(110, (larg * alt) / 14000) / (leve() ? 2 : 1));
    pontos = Array.from({ length: n }, () => ({
      x: Math.random() * larg, y: Math.random() * alt, vx: (Math.random() - .5) * .3, vy: (Math.random() - .5) * .3,
      r: Math.random() * 1.6 + .6, cor: cores[Math.floor(Math.random() * cores.length)],
    }));
  }

  function passo(t) {
    if (leve() && t - ultimo < 31) { if (ligado) quadro = requestAnimationFrame(passo); return; }   // ~30 quadros/s
    ultimo = t;
    c.clearRect(0, 0, larg, alt);
    for (const p of pontos) {
      const dx = p.x - mouse.x, dy = p.y - mouse.y, d2 = dx * dx + dy * dy;
      if (d2 < 22000) {   // o ponteiro empurra as partículas, como um campo
        const f = (22000 - d2) / 22000 * .9;
        const d = Math.sqrt(d2) || 1;
        p.vx += (dx / d) * f; p.vy += (dy / d) * f;
      }
      p.vx *= .96; p.vy *= .96;
      p.vx += (Math.random() - .5) * .02; p.vy += (Math.random() - .5) * .02;
      p.x += p.vx; p.y += p.vy;
      if (p.x < -10) p.x = larg + 10; if (p.x > larg + 10) p.x = -10;
      if (p.y < -10) p.y = alt + 10; if (p.y > alt + 10) p.y = -10;
    }
    for (let i = 0; i < pontos.length; i++) {
      for (let j = i + 1; j < pontos.length; j++) {
        const a = pontos[i], b = pontos[j], dx = a.x - b.x, dy = a.y - b.y, d2 = dx * dx + dy * dy;
        if (d2 < 9000) {
          c.strokeStyle = `rgba(${a.cor},${(1 - d2 / 9000) * .18})`;
          c.lineWidth = 1;
          c.beginPath(); c.moveTo(a.x, a.y); c.lineTo(b.x, b.y); c.stroke();
        }
      }
    }
    for (const p of pontos) {
      c.fillStyle = `rgba(${p.cor},.85)`;
      c.beginPath(); c.arc(p.x, p.y, p.r, 0, Math.PI * 2); c.fill();
    }
    if (ligado) quadro = requestAnimationFrame(passo);
  }

  addEventListener("pointermove", (e) => { mouse.x = e.clientX; mouse.y = e.clientY; }, { passive: true });
  addEventListener("pointerleave", () => { mouse.x = mouse.y = -9999; });
  addEventListener("resize", () => { if (ligado) medir(); });
  addEventListener("mw-leve", () => { if (ligado) medir(); });
  document.addEventListener("visibilitychange", () => {
    if (!ligado) return;
    cancelAnimationFrame(quadro);
    if (!document.hidden) quadro = requestAnimationFrame(passo);
  });

  return {
    ligar(sim) {
      if (sim === ligado) return;
      ligado = sim && !semMovimento;
      cancelAnimationFrame(quadro);
      if (ligado) { medir(); quadro = requestAnimationFrame(passo); }
      else c.clearRect(0, 0, larg, alt);
    },
  };
})();

/* ------------------------------------------------------------------ início */

async function iniciar() {
  await prepararDemonstracao();
  $$('[data-acao="demonstracao"]').forEach((b) => b.addEventListener("click", entrarNaDemonstracao));
  $("#sair-demonstracao").addEventListener("click", sairDaDemonstracao);
  ligarFormulariosPublicos();
  ligarPreferencias();
  ligarTarifaBranca();
  ligarContasLuz();
  ligarCompartilhar();
  ligarIntegracao();
  $("#op-atualizar").addEventListener("click", () => telaOperacao().catch((e) => avisar(e.message, true)));
  ligarSeguranca();
  ligarPrivacidade();
  ligarInicio();
  ligarPagamentoTeste();
  $("#botao-parear").addEventListener("click", abrirPareamento);
  $$('[data-acao="sair"]').forEach((b) => b.addEventListener("click", sair));
  addEventListener("hashchange", mostrar);
  ligarAppInstalado();
  registrarServiceWorker();
  await entrarNoApp();
}

document.addEventListener("DOMContentLoaded", iniciar);
