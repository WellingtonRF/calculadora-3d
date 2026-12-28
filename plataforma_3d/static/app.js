"use strict";

const BRL = v => (v == null || !isFinite(Number(v))) ? "—" : Number(v).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
const PCT = v => (v == null || !isFinite(Number(v))) ? "—" : Number(v).toLocaleString("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + "%";
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const CANAIS_LABEL = {
  shopee_2026: "Shopee",
  tiktok_shop_2026: "TikTok Shop",
  ml_classico_2026: "Mercado Livre",
  ml_premium_2026: "ML Sem Juros",
  venda_direta: "Venda Direta (Pix)",
};

const TITLES = {
  dashboard: "Dashboard Executivo",
  calculadora: "Calculadora Inteligente de Rentabilidade",
  produtos: "Produtos & Vendas",
  estudio: "Estúdio 3D — Visualizador, Editor, Conversor & IA",
  garimpo: "Garimpo Inteligente de Filamentos",
  radar: "Radar de Produtos Vencedores",
  agente: "Central do Agente IA (Ollama)",
  notificacoes: "Central de Notificações",
  automacoes: "Automações, Servidor & Backups",
  usuarios: "Usuários & Controle de Permissões",
  admin_central: "Central de Administração & Produção",
  auditoria: "Central de Auditoria e Segurança",
  privacidade: "Privacidade, 2FA, Compartilhamento & LGPD",
};

let APP = {
  user: null,
  csrf: "",
  perms: new Set(),
  perfilIa: null,
  calcMeta: null,
  calcCanal: "shopee_2026",
  calcImp: "anycubic_kobra_x",
  lastCalc: null,
  lastPrec: null,
  produtos: [],
  garimpoSel: new Set(["PLA", "PETG"]),
  radarSel: new Set(["Organizadores", "Suportes para celulares", "Acessórios para escritório", "Decoração"]),
};

function hasPerm(p) { return APP.perms.has(p); }

function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.classList.add("show");
  setTimeout(() => t.classList.remove("show"), 3000);
}

async function mesclarPendenciasOffline(url, data) {
  if (!window.P3D_SYNC || !data) return data;
  const fila = await P3D_SYNC.listOutbox();
  if (!fila.length) return data;
  if (url.startsWith("/api/produtos") && Array.isArray(data.produtos)) {
    const extras = fila.filter(x => x.tipo === "criar_produto").map((x, idx) => Object.assign({
      id: -(idx + 1),
      nome: `[⏳ Cache] ${x.payload.nome || "Produto"}`,
      categoria: x.payload.categoria || "Geral",
      impressora: x.payload.impressora || "anycubic_kobra_x",
      canal: x.payload.canal || "shopee_2026",
      peso_g: Number(x.payload.peso_g || 0),
      custo_total: Number(x.payload.custo_total || 0),
      preco_venda: Number(x.payload.preco_venda || 0),
      lucro_liquido: Number(x.payload.lucro_liquido || 0),
      margem_pct: Number(x.payload.margem_pct || 0),
    }, x.payload, { nome: `[⏳ Cache] ${x.payload.nome || "Produto"}` }));
    return Object.assign({}, data, { produtos: extras.concat(data.produtos) });
  }
  if (url.startsWith("/api/vendas") && Array.isArray(data.vendas)) {
    const extras = fila.filter(x => x.tipo === "registrar_venda").map((x, idx) => {
      const q = Number(x.payload.quantidade || 1);
      const pr = Number(x.payload.preco_unitario || 0);
      const cu = Number(x.payload.custo_unitario || 0);
      const rec = pr * q;
      const luc = (pr - cu) * q;
      return {
        id: -(idx + 1),
        data_venda: (x.criado_em || "").slice(0, 16).replace("T", " "),
        produto_nome: `[⏳ Cache] ${x.payload.produto_nome || "Venda"}`,
        canal: x.payload.canal || "shopee_2026",
        quantidade: q,
        receita_total: rec,
        lucro_total: luc,
        margem_pct: rec > 0 ? (luc / rec) * 100 : 0,
      };
    });
    return Object.assign({}, data, { vendas: extras.concat(data.vendas) });
  }
  return data;
}

async function api(url, opts = {}) {
  const method = (opts.method || "GET").toUpperCase();
  const rawBodyObj = (opts.body && typeof opts.body === "object") ? opts.body : null;
  const headers = Object.assign({ "Accept": "application/json" }, opts.headers || {});
  let bodyStr = opts.body;
  if (rawBodyObj) {
    headers["Content-Type"] = "application/json";
    bodyStr = JSON.stringify(rawBodyObj);
  }
  if (method !== "GET" && APP.csrf) {
    headers["X-CSRF-Token"] = APP.csrf;
  }
  const sync = window.P3D_SYNC;
  const sessTok = sync ? sync.getSessionToken() : "";
  if (sessTok) {
    headers["X-Session-Token"] = sessTok;
  }
  const reqUrl = sync ? sync.fullUrl(url) : url;
  const creds = (sync && sync.isGitHubPages()) ? "omit" : "same-origin";

  try {
    const resp = await fetch(reqUrl, Object.assign({ credentials: creds }, opts, { method, body: bodyStr, headers }));
    const data = await resp.json().catch(() => ({}));
    if (sync) sync.setOnlineFlag(true);
    if (!resp.ok) {
      if (resp.status === 401 && APP.user) {
        if (sync) sync.clearSessionAuth();
        mostrarTelaAuth(false);
      }
      throw new Error(data.erro || `Erro HTTP ${resp.status}`);
    }
    if (method === "GET" && sync && url.startsWith("/api/")) {
      sync.saveSnapshot(url, data);
      return await mesclarPendenciasOffline(url, data);
    }
    return data;
  } catch (err) {
    // Se for erro HTTP real do servidor (ex.: validação 400/403), propaga normalmente
    const ehErroRede = err instanceof TypeError || /Failed to fetch|NetworkError|Load failed|AbortError/i.test(String(err.message || err));
    if (!ehErroRede || !sync) throw err;

    sync.setOnlineFlag(false);

    // 1. GET offline -> devolve snapshot real em cache (IndexedDB) + pendências locais
    if (method === "GET") {
      const cached = await sync.loadSnapshot(url);
      if (cached) {
        return await mesclarPendenciasOffline(url, cached);
      }
      if (url === "/api/calc/meta") {
        return {
          presets: {
            shopee_2026: { nome: "Shopee 2026" },
            tiktok_shop_2026: { nome: "TikTok Shop 2026" },
            ml_classico_2026: { nome: "Mercado Livre Clássico" },
            ml_premium_2026: { nome: "ML Sem Juros" },
            venda_direta: { nome: "Venda Direta (Pix)" },
          },
          impressoras: {
            anycubic_kobra_x: { nome: "Anycubic Kobra X", potencia_watts: 110 },
            creality_ender_3: { nome: "Creality Ender 3", potencia_watts: 125 },
          },
          indicadores: { bandeira_nome: "Cache local", dolar_brl: 5.5 },
          configs: { preco_ref_pla_kg: 95, tarifa_base_kwh: 0.95 },
        };
      }
      throw new Error("PC servidor offline e ainda não há cache local desta tela neste dispositivo.");
    }

    // 2. Calculadora offline -> calcula localmente com regras 2026
    if (url === "/api/calc/calcular" || url === "/api/calc/precificar") {
      const localCalc = sync.calcularOfflineLocal(rawBodyObj || {});
      return url === "/api/calc/calcular"
        ? { resultado: localCalc.resultado, offline: true }
        : { precificacao: localCalc.precificacao, offline: true };
    }

    // 3. Operações de escrita offline -> salva na fila persistente IndexedDB para transferir quando PC religar!
    const mapaFila = {
      "/api/produtos": { tipo: "criar_produto", label: `Produto: ${(rawBodyObj && rawBodyObj.nome) || "Novo"}` },
      "/api/vendas": { tipo: "registrar_venda", label: `Venda: ${(rawBodyObj && rawBodyObj.produto_nome) || "Nova"}` },
      "/api/agente/memoria": { tipo: "ensinar_ia", label: `Aprendizado IA: ${((rawBodyObj && rawBodyObj.conteudo) || "").slice(0, 40)}` },
      "/api/notificacoes/ler": { tipo: "marcar_notif_lida", label: "Notificação lida" },
    };
    if (method === "POST" && mapaFila[url]) {
      const m = mapaFila[url];
      const item = await sync.enqueueOp(m.tipo, rawBodyObj || {}, m.label);
      toast(`⚡ PC servidor offline — salvo no cache deste dispositivo! Será transferido quando religar.`);
      return {
        ok: true,
        offline_queued: true,
        client_tx_id: item.client_tx_id,
        produto: rawBodyObj || {},
        venda: rawBodyObj || {},
        memoria: Object.assign({ status: "pendente_sync" }, rawBodyObj || {}),
      };
    }

    throw new Error("PC servidor está desligado/inacessível no momento. Operações de cadastro (produtos, vendas e aprendizados) funcionam no cache offline.");
  }
}

/* ==================== AUTENTICAÇÃO E RBAC ==================== */

function mostrarTelaAuth(precisaSetup) {
  APP.user = null;
  APP.csrf = "";
  APP.perms = new Set();
  document.getElementById("authScreen").classList.remove("hidden");
  document.getElementById("appShell").classList.add("hidden");
  document.getElementById("chatFab").classList.add("hidden");
  document.getElementById("chatDrawer").classList.add("hidden");
  document.getElementById("authErr").classList.add("hidden");
  document.getElementById("setupForm").classList.toggle("hidden", !precisaSetup);
  document.getElementById("loginForm").classList.toggle("hidden", precisaSetup);
}

function aplicarPermissoesUI() {
  document.querySelectorAll("[data-perm]").forEach(el => {
    const req = el.getAttribute("data-perm");
    el.classList.toggle("hidden", !hasPerm(req));
  });
}

async function iniciarSessaoUI(meData) {
  APP.user = meData.usuario;
  APP.csrf = meData.csrf_token || (window.P3D_SYNC ? P3D_SYNC.getSavedCsrf() : "");
  APP.perms = new Set(meData.permissoes || []);
  APP.perfilIa = meData.perfil_ia || null;
  if (window.P3D_SYNC) {
    P3D_SYNC.setSessionAuth(null, APP.csrf, meData);
  }
  document.getElementById("authScreen").classList.add("hidden");
  document.getElementById("appShell").classList.remove("hidden");
  document.getElementById("chatFab").classList.toggle("hidden", !hasPerm("agente.chat"));
  const pct = APP.perfilIa ? `${APP.perfilIa.nivel_pct}% IA` : "";
  document.getElementById("topUserPill").textContent = `${APP.user.nome_completo} (${APP.user.papel}${pct ? " • " + pct : ""})`;
  aplicarPermissoesUI();
  await carregarView("dashboard");
  if (window.P3D_SYNC) {
    P3D_SYNC.emitStatus();
    tentarSincronizacaoAutomatica(false);
  }
}

function atualizarBarraSyncUI(st) {
  const pill = document.getElementById("topSyncPill");
  const banner = document.getElementById("offlineBanner");
  const bTxt = document.getElementById("offlineBannerTxt");
  if (!pill) return;

  if (st.syncing) {
    pill.className = "pill blue";
    pill.textContent = `🔄 Sincronizando (${st.pendentes})...`;
  } else if (!st.online) {
    pill.className = "pill warn";
    pill.textContent = st.pendentes > 0 ? `⚡ Cache Offline (${st.pendentes})` : "⚡ Modo Cache Offline";
  } else if (st.pendentes > 0) {
    pill.className = "pill warn";
    pill.textContent = `⏳ ${st.pendentes} para enviar`;
  } else {
    pill.className = "pill ok";
    pill.textContent = st.serverUrl ? "🟢 Conectado ao PC" : "🟢 Sincronizado";
  }

  if (banner) {
    const mostrarBanner = (!st.online || st.pendentes > 0) && APP.user;
    banner.classList.toggle("hidden", !mostrarBanner);
    if (bTxt) {
      if (!st.online) {
        bTxt.textContent = `⚡ PC servidor desligado ou sem conexão — seus dados ficam salvos no cache deste dispositivo (${st.pendentes} pendente(s)) e serão transferidos automaticamente quando o PC religar.`;
      } else if (st.pendentes > 0) {
        bTxt.textContent = `🔄 PC servidor voltou! Há ${st.pendentes} registro(s) no cache prontos para transferir.`;
      }
    }
  }
}

async function tentarSincronizacaoAutomatica(mostrarAvisoSemPendencia = false) {
  if (!window.P3D_SYNC || !APP.user) return;
  const res = await P3D_SYNC.syncNow(APP.csrf);
  if (res.ok && (res.sincronizados > 0 || res.duplicados > 0)) {
    toast(`✅ PC servidor reconectado! ${res.sincronizados} registro(s) transferidos do cache para o banco SQLite!`);
    const activeView = document.querySelector(".nav-item.active");
    if (activeView && activeView.dataset.view) {
      carregarView(activeView.dataset.view).catch(() => {});
    }
  } else if (res.precisa_login && res.pendentes > 0) {
    toast(`🔑 PC servidor voltou! Faça login novamente para transferir os ${res.pendentes} registro(s) do cache.`);
  } else if (mostrarAvisoSemPendencia) {
    if (res.offline) toast("⚡ PC servidor ainda está offline. Seus dados continuam protegidos no cache local.");
    else toast("🟢 Tudo sincronizado com o PC servidor!");
  }
}

async function verificarAuthInicial() {
  const sync = window.P3D_SYNC;
  const srvInput = document.getElementById("authServerUrl");
  const srvBox = document.getElementById("serverUrlBox");
  const srvStatus = document.getElementById("authServerStatus");
  const btnOff = document.getElementById("btnEntrarOffline");

  if (sync) {
    sync.onStatusChange(atualizarBarraSyncUI);
    if (srvInput) srvInput.value = sync.getServerUrl();
    if (srvBox && !sync.isGitHubPages() && !sync.getServerUrl()) {
      // No acesso local direto ao servidor, mantém discreto (só mostra se offline)
      srvBox.classList.add("hidden");
    }
  }

  try {
    const me = await api("/api/auth/me");
    if (me.autenticado) {
      await iniciarSessaoUI(me);
      return;
    }
    const st = await api("/api/auth/setup-status");
    document.getElementById("hashAlgoTxt").textContent = st.hash_algoritmo || "Argon2id";
    if (srvStatus) srvStatus.textContent = `🟢 PC servidor online (v${st.versao})`;
    mostrarTelaAuth(!!st.precisa_setup);
  } catch (e) {
    if (srvBox) srvBox.classList.remove("hidden");
    const cachedMe = sync ? sync.getCachedMe() : null;
    if (srvStatus) {
      srvStatus.textContent = sync && sync.isGitHubPages() && !sync.getServerUrl()
        ? "Cole acima o endereço HTTPS do seu PC servidor (ex.: link do Cloudflare Tunnel) e clique em Conectar."
        : "⚡ PC servidor desligado ou inacessível no momento.";
    }
    if (btnOff && cachedMe && cachedMe.autenticado) {
      btnOff.classList.remove("hidden");
      btnOff.onclick = async () => {
        toast("⚡ Entrando em Modo Cache Offline com seus dados salvos neste dispositivo.");
        await iniciarSessaoUI(cachedMe);
      };
    }
    mostrarTelaAuth(false);
  }
}

if (document.getElementById("btnSalvarServerUrl")) {
  document.getElementById("btnSalvarServerUrl").onclick = () => {
    const u = document.getElementById("authServerUrl").value.trim();
    if (window.P3D_SYNC) P3D_SYNC.setServerUrl(u);
    toast(u ? `Endereço do servidor salvo: ${u}` : "Usando servidor local padrão.");
    verificarAuthInicial();
  };
}
if (document.getElementById("btnSyncAgora")) {
  document.getElementById("btnSyncAgora").onclick = () => tentarSincronizacaoAutomatica(true);
}
if (document.getElementById("topSyncPill")) {
  document.getElementById("topSyncPill").onclick = () => tentarSincronizacaoAutomatica(true);
}
if (document.getElementById("btnConfigServidorTop")) {
  document.getElementById("btnConfigServidorTop").onclick = () => {
    const atual = window.P3D_SYNC ? P3D_SYNC.getServerUrl() : "";
    const novo = prompt("Informe o endereço HTTPS do PC servidor (ex.: https://xxxx.trycloudflare.com):", atual);
    if (novo !== null && window.P3D_SYNC) {
      P3D_SYNC.setServerUrl(novo);
      tentarSincronizacaoAutomatica(true);
    }
  };
}

// Re-sincronização automática a cada 15s e ao voltar internet/foco da aba
setInterval(() => { tentarSincronizacaoAutomatica(false); }, 15000);
window.addEventListener("online", () => { tentarSincronizacaoAutomatica(false); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) tentarSincronizacaoAutomatica(false); });

document.getElementById("setupForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = document.getElementById("authErr");
  err.classList.add("hidden");
  try {
    const resSetup = await api("/api/auth/setup-admin", {
      method: "POST",
      body: {
        nome_completo: document.getElementById("setupNome").value,
        username: document.getElementById("setupUser").value,
        email: document.getElementById("setupEmail").value,
        senha: document.getElementById("setupSenha").value,
      },
    });
    if (window.P3D_SYNC && resSetup.session_token) {
      P3D_SYNC.setSessionAuth(resSetup.session_token, resSetup.csrf_token, null);
    }
    const me = await api("/api/auth/me");
    await iniciarSessaoUI(me);
    toast("Administrador criado com sucesso!");
  } catch (ex) {
    err.textContent = ex.message;
    err.classList.remove("hidden");
  }
});

document.getElementById("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = document.getElementById("authErr");
  const wrap2fa = document.getElementById("login2faWrap");
  const inp2fa = document.getElementById("login2faCode");
  err.classList.add("hidden");
  try {
    const resLogin = await api("/api/auth/login", {
      method: "POST",
      body: {
        login: document.getElementById("loginId").value,
        senha: document.getElementById("loginSenha").value,
        totp_codigo: inp2fa ? inp2fa.value.trim() : "",
      },
    });
    if (resLogin.requer_2fa) {
      if (wrap2fa) wrap2fa.classList.remove("hidden");
      if (inp2fa) inp2fa.focus();
      err.textContent = resLogin.mensagem || "Informe o código 2FA de 6 dígitos.";
      err.classList.remove("hidden");
      return;
    }
    if (window.P3D_SYNC && resLogin.session_token) {
      P3D_SYNC.setSessionAuth(resLogin.session_token, resLogin.csrf_token, null);
    }
    document.getElementById("loginSenha").value = "";
    if (inp2fa) inp2fa.value = "";
    if (wrap2fa) wrap2fa.classList.add("hidden");
    const me = await api("/api/auth/me");
    await iniciarSessaoUI(me);
    toast(`Bem-vindo(a), ${me.usuario.nome_completo}!`);
  } catch (ex) {
    err.textContent = ex.message;
    err.classList.remove("hidden");
  }
});

document.getElementById("btnLogout").onclick = async () => {
  try { await api("/api/auth/logout", { method: "POST" }); } catch (_) {}
  if (window.P3D_SYNC) P3D_SYNC.clearSessionAuth();
  mostrarTelaAuth(false);
  toast("Sessão encerrada com segurança.");
};

/* ==================== NAVEGAÇÃO ==================== */

async function carregarView(viewName) {
  document.querySelectorAll(".view").forEach(v => v.classList.toggle("active", v.id === `view-${viewName}`));
  document.querySelectorAll(".nav-item").forEach(b => b.classList.toggle("active", b.dataset.view === viewName));
  document.getElementById("pageTitle").textContent = TITLES[viewName] || viewName;
  document.getElementById("sidebar").classList.remove("open");

  if (viewName === "dashboard") await carregarDashboard();
  else if (viewName === "calculadora") await carregarCalculadora();
  else if (viewName === "produtos") await carregarProdutosEVendas();
  else if (viewName === "estudio") await carregarEstudio3D();
  else if (viewName === "garimpo") await carregarGarimpo();
  else if (viewName === "radar") await carregarRadar();
  else if (viewName === "agente") await carregarCentralAgente();
  else if (viewName === "notificacoes") await carregarNotificacoes();
  else if (viewName === "automacoes") await carregarAutomacoesEServidor();
  else if (viewName === "usuarios") await (window.P3D_SEC ? window.P3D_SEC.carregarUsuarios() : carregarUsuarios());
  else if (viewName === "admin_central" && window.P3D_SEC) await window.P3D_SEC.carregarCentralAdmin();
  else if (viewName === "auditoria" && window.P3D_SEC) await window.P3D_SEC.carregarAuditoriaSeguranca();
  else if (viewName === "privacidade" && window.P3D_SEC) await window.P3D_SEC.carregarPrivacidadeLGPD();
}

document.querySelectorAll(".nav-item").forEach(btn => {
  btn.onclick = () => carregarView(btn.dataset.view);
});
document.querySelectorAll("[data-goto]").forEach(btn => {
  btn.onclick = () => carregarView(btn.dataset.goto);
});
document.getElementById("btnMenuToggle").onclick = () => {
  document.getElementById("sidebar").classList.toggle("open");
};

/* ==================== 1. DASHBOARD ==================== */

function renderTopBadges(ollama, ind, kpis) {
  const op = document.getElementById("topOllamaPill");
  if (ollama && ollama.online) {
    const mod = ollama.modelo_configurado || (ollama.modelos && ollama.modelos[0] ? ollama.modelos[0].name : "sem modelo");
    op.className = "pill " + (ollama.modelos && ollama.modelos.length ? "ok" : "warn");
    op.innerHTML = `<span class="dot"></span> Ollama: ${esc(mod)}`;
  } else {
    op.className = "pill err";
    op.innerHTML = `<span class="dot"></span> Ollama: Offline`;
  }
  if (ind) {
    document.getElementById("topMarketPill").textContent =
      `Luz: ${ind.bandeira_nome || "Verde"} • USD ${BRL(ind.dolar_brl)}`;
  }
  const nb = document.getElementById("sideNotifBadge");
  const nl = kpis ? Number(kpis.notificacoes_nao_lidas || 0) : 0;
  nb.textContent = nl;
  nb.classList.toggle("hidden", nl <= 0);

  const pb = document.getElementById("sidePendBadge");
  const pd = kpis ? Number(kpis.recomendacoes_pendentes || 0) : 0;
  pb.textContent = pd;
  pb.classList.toggle("hidden", pd <= 0);
}

function renderSvgChart(series) {
  const box = document.getElementById("dashChart");
  if (!series || !series.length) {
    box.innerHTML = `<div class="muted" style="padding:40px 10px; text-align:center;">Nenhuma venda registrada ainda. Cadastre produtos e registre vendas em <strong>Produtos &amp; Vendas</strong> para acompanhar o gráfico real de faturamento e lucro.</div>`;
    return;
  }
  const maxVal = Math.max(...series.map(s => Math.max(s.receita, s.lucro, 1)));
  const W = 560, H = 190, padL = 12, padB = 26, usableH = H - padB - 18;
  const colW = (W - padL * 2) / series.length;
  let bars = "";
  series.forEach((s, i) => {
    const x = padL + i * colW;
    const bw = Math.max(10, Math.min(24, colW * 0.34));
    const hRec = (s.receita / maxVal) * usableH;
    const hLuc = (Math.max(0, s.lucro) / maxVal) * usableH;
    bars += `<rect x="${x + 4}" y="${H - padB - hRec}" width="${bw}" height="${hRec}" rx="4" fill="#3b82f6"><title>Receita ${esc(s.dia)}: ${BRL(s.receita)}</title></rect>`;
    bars += `<rect x="${x + bw + 7}" y="${H - padB - hLuc}" width="${bw}" height="${hLuc}" rx="4" fill="#16a34a"><title>Lucro ${esc(s.dia)}: ${BRL(s.lucro)}</title></rect>`;
    bars += `<text x="${x + bw + 4}" y="${H - 8}" text-anchor="middle" font-size="10" fill="#64748b">${esc(s.dia.slice(5))}</text>`;
  });
  box.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" style="width:100%; height:190px; display:block;">${bars}</svg>
    <div class="muted" style="display:flex; gap:14px; font-size:0.78rem;">
      <span><span style="display:inline-block;width:10px;height:10px;background:#3b82f6;border-radius:3px;"></span> Receita</span>
      <span><span style="display:inline-block;width:10px;height:10px;background:#16a34a;border-radius:3px;"></span> Lucro Líquido</span>
    </div>
  `;
}

async function carregarDashboard() {
  const d = await api("/api/dashboard");
  const k = d.kpis;
  renderTopBadges(d.ollama, d.indicadores, k);

  document.getElementById("kpiFat").textContent = BRL(k.faturamento);
  document.getElementById("kpiVendasSub").textContent = `${k.total_vendas} venda(s) • ${k.total_unidades} unid.`;
  document.getElementById("kpiLucro").textContent = BRL(k.lucro_liquido);
  document.getElementById("kpiMargemSub").textContent = `Margem média real: ${PCT(k.margem_media_pct)}`;
  document.getElementById("kpiCusto").textContent = BRL(k.custo_producao);
  document.getElementById("kpiProdsSub").textContent = `${k.total_produtos} produto(s) ativo(s)`;
  document.getElementById("kpiAlertas").textContent = k.notificacoes_nao_lidas;
  document.getElementById("kpiPendSub").textContent = `${k.recomendacoes_pendentes} recomendação(ões) pendente(s)`;

  renderSvgChart(d.vendas_por_dia);

  document.getElementById("dashNotifs").innerHTML = d.notificacoes_recentes.length
    ? d.notificacoes_recentes.slice(0, 4).map(n => `
      <div class="notif-item ${n.lida ? "" : "unread"} ${esc(n.prioridade)}" style="padding:9px 11px;">
        <div>
          <strong style="font-size:0.86rem;">${esc(n.titulo)}</strong>
          <div class="muted" style="font-size:0.79rem;">${esc(n.descricao)}</div>
        </div>
        <span class="pill ${n.prioridade === "alta" ? "err" : (n.prioridade === "media" ? "warn" : "")}">${esc(n.prioridade)}</span>
      </div>
    `).join("")
    : `<div class="muted">Nenhuma notificação registrada ainda.</div>`;

  document.getElementById("dashTopProds").innerHTML = d.top_produtos.length
    ? d.top_produtos.map(p => `
      <tr>
        <td><strong>${esc(p.nome)}</strong></td>
        <td>${esc(CANAIS_LABEL[p.canal] || p.canal)}</td>
        <td class="num">${BRL(p.preco_venda)}</td>
        <td class="num ${p.lucro_liquido >= 0 ? "txt-green" : "txt-red"}">${BRL(p.lucro_liquido)}</td>
        <td class="num">${PCT(p.margem_pct)}</td>
      </tr>`).join("")
    : `<tr><td colspan="5" class="muted">Sem produtos cadastrados ainda.</td></tr>`;

  document.getElementById("dashTopFils").innerHTML = d.top_filamentos.length
    ? d.top_filamentos.map(f => `
      <tr>
        <td><strong>${esc(f.tipo_material)}</strong> <span class="muted">${esc(f.marca)}</span></td>
        <td><a href="${esc(f.link_compra)}" target="_blank" rel="noopener">${esc(f.fornecedor)}</a></td>
        <td class="num txt-green">${BRL(f.preco_por_kg)}</td>
        <td class="num">${f.economia_estimada != null ? (f.economia_estimada >= 0 ? "+" : "") + BRL(f.economia_estimada) : "—"}</td>
      </tr>`).join("")
    : `<tr><td colspan="4" class="muted">Execute o Garimpo Inteligente para listar ofertas reais.</td></tr>`;

  document.getElementById("dashOportunidades").innerHTML = d.oportunidades.length
    ? d.oportunidades.map(o => `
      <tr>
        <td><strong>${esc(o.nome)}</strong><div class="muted" style="font-size:0.75rem;">${esc(o.categoria)}</div></td>
        <td><span class="pill ${o.classificacao.includes("Excelente") ? "ok" : (o.classificacao.includes("Boa") ? "blue" : "warn")}">${esc(o.classificacao)}</span></td>
        <td class="num">${BRL(o.preco_sugerido)}</td>
        <td class="num">${PCT(o.margem_estimada)}</td>
      </tr>`).join("")
    : `<tr><td colspan="4" class="muted">Execute o Radar 3D para analisar categorias reais.</td></tr>`;

  document.getElementById("dashAtividades").innerHTML = d.atividades_agente.length
    ? d.atividades_agente.map(a => `
      <tr>
        <td><strong>${esc(a.tipo_tarefa)}</strong></td>
        <td>${esc(a.resumo)}</td>
        <td class="muted">${esc((a.criado_em || "").slice(5, 16))}</td>
      </tr>`).join("")
    : `<tr><td colspan="3" class="muted">Nenhuma atividade registrada ainda.</td></tr>`;
}

document.getElementById("btnRefreshDash").onclick = () => carregarDashboard();

/* ==================== 2. CALCULADORA INTELIGENTE ==================== */

function lerParamsCalc() {
  const p = (APP.calcMeta && APP.calcMeta.presets[APP.calcCanal]) || {};
  const imp = (APP.calcMeta && APP.calcMeta.impressoras[APP.calcImp]) || { potencia_watts: 110 };
  return {
    nome: document.getElementById("cNome").value.trim() || "Produto 3D",
    categoria: document.getElementById("cCategoria").value.trim() || "Geral",
    preset: APP.calcCanal,
    impressora: APP.calcImp,
    modo_shopee_auto: !!p.modo_shopee_auto,
    shopee_cpf_alto_volume: false,
    modo_tiktok_auto: !!p.modo_tiktok_auto,
    tiktok_programa_frete: APP.calcCanal === "tiktok_shop_2026",
    tiktok_afiliado_pct: parseFloat(document.getElementById("cAfiliado").value) || 0,
    comissao_pct: p.comissao_pct || 0,
    taxa_fixa: p.taxa_fixa || 0,
    gramas: parseFloat(document.getElementById("cPeso").value) || 0,
    tempo_horas: parseFloat(document.getElementById("cTempo").value) || 0,
    preco_kg: parseFloat(document.getElementById("cPrecoKg").value) || 95,
    preco: parseFloat(document.getElementById("cPrecoVenda").value) || 0,
    modo_alvo_preco: "margem",
    margem_desejada_pct: parseFloat(document.getElementById("cMargemAlvo").value) || 30,
    mao_de_obra: parseFloat(document.getElementById("cMaoObra").value) || 0,
    embalagem: parseFloat(document.getElementById("cEmbalagem").value) || 0,
    depreciacao: parseFloat(document.getElementById("cDeprec").value) || 0,
    manutencao: parseFloat(document.getElementById("cManut").value) || 0,
    perdas: parseFloat(document.getElementById("cPerdas").value) || 0,
    outros: 0,
    imposto_pct: parseFloat(document.getElementById("cImposto").value) || 0,
    energia_auto: true,
    potencia_watts: imp.potencia_watts || 110,
    tarifa_base_kwh: parseFloat(document.getElementById("cTarifaKwh").value) || 0.95,
    quantidade: Math.max(1, parseInt(document.getElementById("cQtd").value || "50", 10)),
  };
}

function renderCalcChips() {
  const cb = document.getElementById("calcCanais");
  cb.innerHTML = Object.entries(CANAIS_LABEL).map(([id, lbl]) =>
    `<button type="button" class="chip ${APP.calcCanal === id ? "active" : ""}" data-c="${id}">${esc(lbl)}</button>`
  ).join("");
  cb.querySelectorAll("button").forEach(b => b.onclick = () => {
    APP.calcCanal = b.dataset.c;
    renderCalcChips();
    executarCalculo();
  });

  const ib = document.getElementById("calcImpressoras");
  const imps = [
    ["anycubic_kobra_x", "Anycubic Kobra X (110 W)"],
    ["creality_ender_3", "Creality Ender 3 (125 W)"],
    ["personalizada", "Outra (150 W)"],
  ];
  ib.innerHTML = imps.map(([id, lbl]) =>
    `<button type="button" class="chip ${APP.calcImp === id ? "active" : ""}" data-i="${id}">${esc(lbl)}</button>`
  ).join("");
  ib.querySelectorAll("button").forEach(b => b.onclick = () => {
    APP.calcImp = b.dataset.i;
    renderCalcChips();
    executarCalculo();
  });
}

async function carregarCalculadora() {
  if (!APP.calcMeta) {
    APP.calcMeta = await api("/api/calc/meta");
    const c = APP.calcMeta.configs || {};
    document.getElementById("cPrecoKg").value = c.preco_ref_pla_kg ?? 95;
    document.getElementById("cTarifaKwh").value = c.tarifa_base_kwh ?? 0.95;
    document.getElementById("cImposto").value = c.imposto_padrao_pct ?? 10;
    document.getElementById("cEmbalagem").value = c.embalagem_padrao ?? 1;
    document.getElementById("cDeprec").value = c.depreciacao_padrao ?? 0.5;
    document.getElementById("cManut").value = c.manutencao_padrao ?? 0.3;
    document.getElementById("cPerdas").value = c.perdas_padrao ?? 0.2;
  }
  renderCalcChips();
  await executarCalculo();
}

async function executarCalculo() {
  const params = lerParamsCalc();
  try {
    const [cRes, pRes] = await Promise.all([
      api("/api/calc/calcular", { method: "POST", body: params }),
      api("/api/calc/precificar", { method: "POST", body: params }),
    ]);
    const r = cRes.resultado;
    const pr = pRes.precificacao;
    APP.lastCalc = r;
    APP.lastPrec = pr;

    document.getElementById("cFaixaBadge").textContent = r.faixa_marketplace_desc || (CANAIS_LABEL[APP.calcCanal] || APP.calcCanal);
    document.getElementById("crLucro").textContent = BRL(r.lucro_unitario);
    document.getElementById("crLucro").className = "kpi-val " + (r.lucro_unitario >= 0 ? "txt-green" : "txt-red");
    document.getElementById("crMargem").textContent = `Margem líquida: ${PCT(r.margem_pct)}`;
    document.getElementById("crSugerido").textContent = pr.atual.viavel ? BRL(pr.atual.preco_comercial) : "Inviável";
    document.getElementById("crMinimo").textContent = pr.atual.viavel ? `Mínimo exato: ${BRL(pr.atual.preco_sugerido)}` : (pr.atual.motivo || "");
    document.getElementById("crHora").textContent = `${BRL(r.rentabilidade_hora)}/h`;
    document.getElementById("crRoi").textContent = `ROI sobre custo: ${PCT(r.roi_pct)}`;
    document.getElementById("crMensal").textContent = BRL(r.lucro_mensal);
    document.getElementById("crEquilibrio").textContent = `Empate: ${r.preco_equilibrio != null ? BRL(r.preco_equilibrio) : "—"}`;
    document.getElementById("calcImpInfo").textContent =
      `Consumo: ${params.potencia_watts} W × ${params.tempo_horas} h × R$ ${r.tarifa_efetiva_kwh.toFixed(3).replace(".", ",")}/kWh = ${BRL(r.energia)} nesta peça`;

    document.getElementById("crDetalhes").innerHTML = `
      <tbody>
        <tr><td>Filamento (${r.peso_g} g)</td><td class="num">${BRL(r.custo_filamento)}</td></tr>
        <tr><td>Energia elétrica</td><td class="num">${BRL(r.energia)}</td></tr>
        <tr><td>Mão de obra</td><td class="num">${BRL(r.mao_de_obra)}</td></tr>
        <tr><td>Embalagem + Depreciação + Manutenção + Perdas</td><td class="num">${BRL(r.embalagem + r.depreciacao + r.manutencao + r.perdas)}</td></tr>
        <tr><td>Taxas do marketplace (Fixa + Comissão${r.valor_frete_tiktok > 0 ? " + Frete TikTok" : ""}${r.valor_afiliado > 0 ? " + Afiliado" : ""})</td><td class="num">${BRL(r.taxas_marketplace_total)}</td></tr>
        <tr><td>Impostos (${PCT(r.imposto_pct)})</td><td class="num">${BRL(r.valor_imposto)}</td></tr>
        <tr><td><strong>Custo Total por Peça</strong></td><td class="num"><strong>${BRL(r.custos)}</strong></td></tr>
      </tbody>
    `;
  } catch (e) {
    toast(e.message);
  }
}

document.querySelectorAll("#view-calculadora input").forEach(el => {
  if (el.id === "cNome" || el.id === "cCategoria") return;
  el.addEventListener("input", () => executarCalculo());
});

document.getElementById("btnAplicarSugerido").onclick = () => {
  if (APP.lastPrec && APP.lastPrec.atual && APP.lastPrec.atual.viavel) {
    document.getElementById("cPrecoVenda").value = APP.lastPrec.atual.preco_comercial.toFixed(2);
    executarCalculo();
    toast("Preço sugerido aplicado!");
  }
};

document.getElementById("btnSalvarProdutoCalc").onclick = async () => {
  if (!APP.lastCalc) await executarCalculo();
  const p = lerParamsCalc();
  const r = APP.lastCalc;
  try {
    await api("/api/produtos", {
      method: "POST",
      body: {
        nome: p.nome, categoria: p.categoria, peso_g: p.gramas, tempo_horas: p.tempo_horas,
        impressora: p.impressora, canal: p.preset, preco_kg: p.preco_kg,
        custo_filamento: r.custo_filamento, custo_energia: r.energia, depreciacao: r.depreciacao,
        manutencao: r.manutencao, embalagem: r.embalagem, mao_de_obra: r.mao_de_obra,
        outros_custos: r.perdas, taxa_fixa: r.taxa_fixa, comissao_pct: r.comissao_pct,
        imposto_pct: r.imposto_pct, custo_total: r.custos, preco_venda: r.preco,
        lucro_liquido: r.lucro_unitario, margem_pct: r.margem_pct || 0,
        rentabilidade_hora: r.rentabilidade_hora,
      },
    });
    toast(`Produto '${p.nome}' salvo no banco SQLite!`);
  } catch (e) {
    toast(e.message);
  }
};

document.getElementById("btnSimularMatriz").onclick = async () => {
  const p = lerParamsCalc();
  const pKg = p.preco_kg || 95;
  const pV = p.preco || 40;
  try {
    const data = await api("/api/calc/simular", {
      method: "POST",
      body: {
        params: p,
        precos_kg: [Math.max(50, pKg - 20), pKg, pKg + 20],
        precos_venda: [Math.max(10, Number((pV * 0.85).toFixed(2))), pV, Number((pV * 1.15).toFixed(2))],
      },
    });
    document.getElementById("cardMatriz").classList.remove("hidden");
    document.getElementById("matrizBody").innerHTML = data.cenarios.map(c => `
      <tr>
        <td>${BRL(c.preco_kg)}/kg</td>
        <td><strong>${BRL(c.preco_venda)}</strong></td>
        <td class="num">${BRL(c.custo_total)}</td>
        <td class="num ${c.lucro_liquido >= 0 ? "txt-green" : "txt-red"}">${BRL(c.lucro_liquido)}</td>
        <td class="num">${PCT(c.margem_pct)}</td>
        <td class="num">${BRL(c.rentabilidade_hora)}/h</td>
      </tr>`).join("");
  } catch (e) {
    toast(e.message);
  }
};

/* ==================== 3. PRODUTOS & VENDAS ==================== */

async function carregarProdutosEVendas() {
  const [pData, vData] = await Promise.all([api("/api/produtos"), api("/api/vendas")]);
  APP.produtos = pData.produtos || [];

  const sel = document.getElementById("vProdSel");
  sel.innerHTML = `<option value="">— Digitar manualmente —</option>` +
    APP.produtos.map(p => `<option value="${p.id}">${esc(p.nome)} (${BRL(p.preco_venda)})</option>`).join("");

  document.getElementById("prodsBody").innerHTML = APP.produtos.length
    ? APP.produtos.map(p => `
      <tr>
        <td><strong>${esc(p.nome)}</strong><div class="muted" style="font-size:0.75rem;">${esc(p.categoria)} • ${esc(p.impressora)}</div></td>
        <td>${esc(CANAIS_LABEL[p.canal] || p.canal)}</td>
        <td class="num">${p.peso_g} g</td>
        <td class="num">${BRL(p.custo_total)}</td>
        <td class="num"><strong>${BRL(p.preco_venda)}</strong></td>
        <td class="num ${p.lucro_liquido >= 0 ? "txt-green" : "txt-red"}">${BRL(p.lucro_liquido)}</td>
        <td class="num">${PCT(p.margem_pct)}</td>
        <td>${hasPerm("produtos.editar") ? `<button class="btn sm danger" data-del-prod="${p.id}">Excluir</button>` : ""}</td>
      </tr>`).join("")
    : `<tr><td colspan="8" class="muted">Nenhum produto cadastrado. Salve a partir da Calculadora 3D.</td></tr>`;

  document.querySelectorAll("[data-del-prod]").forEach(b => b.onclick = async () => {
    await api(`/api/produtos/${b.dataset.delProd}`, { method: "DELETE" });
    toast("Produto removido.");
    carregarProdutosEVendas();
  });

  const vendas = vData.vendas || [];
  document.getElementById("vendasBody").innerHTML = vendas.length
    ? vendas.map(v => `
      <tr>
        <td class="muted">${esc((v.data_venda || "").slice(0, 16))}</td>
        <td><strong>${esc(v.produto_nome)}</strong></td>
        <td>${esc(CANAIS_LABEL[v.canal] || v.canal)}</td>
        <td class="num">${v.quantidade}</td>
        <td class="num">${BRL(v.receita_total)}</td>
        <td class="num ${v.lucro_total >= 0 ? "txt-green" : "txt-red"}">${BRL(v.lucro_total)}</td>
        <td class="num">${PCT(v.margem_pct)}</td>
      </tr>`).join("")
    : `<tr><td colspan="7" class="muted">Nenhuma venda registrada ainda.</td></tr>`;
}

document.getElementById("vProdSel").onchange = (e) => {
  const p = APP.produtos.find(x => String(x.id) === e.target.value);
  if (!p) return;
  document.getElementById("vNome").value = p.nome;
  document.getElementById("vCanal").value = p.canal;
  document.getElementById("vPreco").value = Number(p.preco_venda).toFixed(2);
  document.getElementById("vCusto").value = Number(p.custo_total).toFixed(2);
};

document.getElementById("vendaForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/vendas", {
      method: "POST",
      body: {
        produto_id: document.getElementById("vProdSel").value ? Number(document.getElementById("vProdSel").value) : null,
        produto_nome: document.getElementById("vNome").value,
        canal: document.getElementById("vCanal").value,
        quantidade: Number(document.getElementById("vQtd").value),
        preco_unitario: Number(document.getElementById("vPreco").value),
        custo_unitario: Number(document.getElementById("vCusto").value),
        observacao: document.getElementById("vObs").value,
      },
    });
    e.target.reset();
    document.getElementById("vQtd").value = "1";
    toast("Venda registrada no banco!");
    await carregarProdutosEVendas();
  } catch (ex) {
    toast(ex.message);
  }
});

/* ==================== 4. GARIMPO DE FILAMENTOS ==================== */

async function carregarGarimpo() {
  const filtro = document.getElementById("garimpoFiltro").value;
  const data = await api(`/api/filamentos?material=${encodeURIComponent(filtro)}`);
  const box = document.getElementById("garimpoMats");
  box.innerHTML = (data.materiais || []).map(m =>
    `<button type="button" class="chip ${APP.garimpoSel.has(m) ? "active" : ""}" data-mat="${esc(m)}">${esc(m)}</button>`
  ).join("");
  box.querySelectorAll("button").forEach(b => b.onclick = () => {
    const m = b.dataset.mat;
    if (APP.garimpoSel.has(m)) APP.garimpoSel.delete(m); else APP.garimpoSel.add(m);
    b.classList.toggle("active");
  });

  const rows = data.filamentos || [];
  document.getElementById("garimpoBody").innerHTML = rows.length
    ? rows.map((f, idx) => `
      <tr>
        <td>${idx + 1}</td>
        <td><span class="pill blue">${esc(f.tipo_material)}</span></td>
        <td><strong>${esc(f.nome_produto)}</strong><div class="muted" style="font-size:0.76rem;">Marca: ${esc(f.marca)} • ${esc(f.disponibilidade)}</div></td>
        <td>${f.peso_g >= 1000 ? (f.peso_g / 1000).toFixed(1).replace(".", ",") + " kg" : f.peso_g + " g"}</td>
        <td class="num">${f.preco_anunciado != null ? BRL(f.preco_anunciado) : "Consultar"}</td>
        <td class="num ${f.preco_por_kg != null ? "txt-green" : "muted"}">${f.preco_por_kg != null ? BRL(f.preco_por_kg) : "Indisponível"}</td>
        <td class="muted">${f.frete != null ? BRL(f.frete) : "Não informado"}</td>
        <td class="num">${f.economia_estimada != null ? (f.economia_estimada >= 0 ? `<span class="txt-green">+${BRL(f.economia_estimada)}</span>` : `<span class="txt-red">${BRL(f.economia_estimada)}</span>`) : "—"}</td>
        <td>${esc(f.fornecedor)}</td>
        <td class="muted" style="font-size:0.76rem;">${esc((f.consultado_em || "").slice(5, 16))}</td>
        <td><a class="btn sm" href="${esc(f.link_compra)}" target="_blank" rel="noopener">Abrir</a></td>
      </tr>`).join("")
    : `<tr><td colspan="11" class="muted">Nenhuma pesquisa de filamento salva ainda. Clique em "Pesquisar Preços Reais Agora".</td></tr>`;
}

document.getElementById("garimpoFiltro").onchange = () => carregarGarimpo();
document.getElementById("btnExecGarimpo").onclick = async () => {
  const btn = document.getElementById("btnExecGarimpo");
  const mats = Array.from(APP.garimpoSel);
  if (!mats.length) { toast("Selecione pelo menos um material."); return; }
  btn.disabled = true; btn.textContent = "Pesquisando lojas reais...";
  try {
    const res = await api("/api/filamentos/pesquisar", { method: "POST", body: { materiais: mats } });
    toast(`Garimpo concluído: ${res.resultado.salvas} ofertas reais coletadas!`);
    await carregarGarimpo();
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false; btn.textContent = "Pesquisar Preços Reais Agora";
  }
};

/* ==================== 5. RADAR DE PRODUTOS VENCEDORES ==================== */

async function carregarRadar() {
  const data = await api("/api/radar");
  const cbox = document.getElementById("radarCats");
  cbox.innerHTML = (data.categorias || []).map(c =>
    `<button type="button" class="chip ${APP.radarSel.has(c) ? "active" : ""}" data-cat="${esc(c)}">${esc(c)}</button>`
  ).join("");
  cbox.querySelectorAll("button").forEach(b => b.onclick = () => {
    const c = b.dataset.cat;
    if (APP.radarSel.has(c)) APP.radarSel.delete(c); else APP.radarSel.add(c);
    b.classList.toggle("active");
  });

  const ops = data.oportunidades || [];
  document.getElementById("radarGrid").innerHTML = ops.length
    ? ops.map(o => {
      const cls = o.classificacao.includes("Excelente") ? "ok" : (o.classificacao.includes("Boa") ? "blue" : "warn");
      const faixa = o.faixa_preco_min != null ? `${BRL(o.faixa_preco_min)} a ${BRL(o.faixa_preco_max)}` : "Consultar links";
      const links = (o.links_fontes || []).slice(0, 3).map(l =>
        `<a href="${esc(l.url)}" target="_blank" rel="noopener" style="font-size:0.78rem; color:var(--primary); display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">↗ ${esc(l.titulo)}</a>`
      ).join("");
      return `
        <div class="radar-card">
          <div style="display:flex; justify-content:space-between; gap:8px; align-items:flex-start;">
            <div>
              <span class="pill blue" style="margin-bottom:4px;">${esc(o.categoria)}</span>
              <h3>${esc(o.nome)}</h3>
            </div>
            <span class="pill ${cls}">${esc(o.classificacao)}</span>
          </div>
          <div class="muted" style="font-size:0.82rem;">${esc(o.descricao)}</div>
          <div style="font-size:0.78rem;"><strong>Indícios:</strong> ${esc(o.indicios_procura)}</div>
          <div style="font-size:0.78rem;"><strong>Concorrência:</strong> ${esc(o.concorrencia)} • <strong>Dificuldade:</strong> ${esc(o.dificuldade)}</div>
          <div class="radar-metrics">
            <div><span class="muted">Material / Tempo</span><br><strong>${o.peso_estimado_g}g • ${o.tempo_estimado_h}h</strong></div>
            <div><span class="muted">Faixa observada</span><br><strong>${faixa}</strong></div>
            <div><span class="muted">Custo fab. + Taxas</span><br><strong>${BRL(o.custo_fabricacao)} + ${BRL(o.taxas_marketplace)}</strong></div>
            <div><span class="muted">Sugerido / Lucro</span><br><strong class="txt-green">${BRL(o.preco_sugerido)} (${BRL(o.lucro_estimado)} • ${PCT(o.margem_estimada)})</strong></div>
          </div>
          <div class="muted" style="font-size:0.74rem;"><strong>Base:</strong> ${esc(o.tipo_evidencia)}</div>
          <div>${links}</div>
        </div>
      `;
    }).join("")
    : `<div class="muted">Nenhuma varredura do Radar executada ainda. Selecione categorias acima e clique em "Executar Varredura Real".</div>`;
}

document.getElementById("btnExecRadar").onclick = async () => {
  const btn = document.getElementById("btnExecRadar");
  const cats = Array.from(APP.radarSel);
  if (!cats.length) { toast("Selecione pelo menos uma categoria."); return; }
  btn.disabled = true; btn.textContent = "Analisando mercado real...";
  try {
    const res = await api("/api/radar/pesquisar", { method: "POST", body: { categorias: cats } });
    toast(`Radar concluído: ${res.resultado.salvas} categorias analisadas!`);
    await carregarRadar();
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false; btn.textContent = "Executar Varredura Real";
  }
};

/* ==================== 6. CENTRAL DO AGENTE IA ==================== */

async function carregarCentralAgente() {
  const d = await api("/api/agente/status");
  const ol = d.ollama;
  const cfg = d.config;

  const badge = document.getElementById("agStatusBadge");
  if (ol.online) {
    badge.className = "pill " + (ol.modelos.length ? "ok" : "warn");
    badge.textContent = `ONLINE v${ol.versao || "?"} • ${ol.modelos.length} modelo(s) • ${ol.latencia_ms} ms`;
  } else {
    badge.className = "pill err";
    badge.textContent = "OFFLINE";
  }

  document.getElementById("agUrl").value = cfg.url || "";
  document.getElementById("agTemp").value = cfg.temperatura ?? 0.3;
  document.getElementById("agTokens").value = cfg.max_tokens ?? 900;

  const sel = document.getElementById("agModelo");
  if (ol.modelos && ol.modelos.length) {
    sel.innerHTML = ol.modelos.map(m =>
      `<option value="${esc(m.name)}" ${m.name === cfg.modelo ? "selected" : ""}>${esc(m.name)} (${m.size_gb} GB ${esc(m.parameter_size)})</option>`
    ).join("");
  } else {
    sel.innerHTML = `<option value="">— Nenhum modelo baixado no Ollama ainda —</option>`;
  }

  if (ol.pull_status && ol.pull_status.em_andamento) {
    document.getElementById("agPullStatus").textContent =
      `Baixando ${ol.pull_status.modelo}: ${ol.pull_status.status} (${ol.pull_status.progresso_pct}%)`;
  } else if (ol.erro) {
    document.getElementById("agPullStatus").textContent = ol.erro;
  } else {
    document.getElementById("agPullStatus").textContent = "";
  }

  // Política de acesso IA (100% Admin vs 70% Usuário)
  const pIa = d.perfil_ia || APP.perfilIa || { nivel_pct: 70, rotulo: "70% Usuário", recursos_ativos: [], recursos_restritos: [] };
  const nPill = document.getElementById("agNivelPill");
  if (nPill) {
    nPill.className = "pill " + (pIa.nivel_pct >= 100 ? "ok" : "blue");
    nPill.textContent = pIa.rotulo;
  }
  const pBox = document.getElementById("agPoliticaBox");
  if (pBox) {
    const ativosHtml = (pIa.recursos_ativos || []).map(x => `<div>✅ ${esc(x)}</div>`).join("");
    const restrHtml = (pIa.recursos_restritos || []).map(x => `<div>🔒 ${esc(x)}</div>`).join("");
    pBox.innerHTML = ativosHtml + restrHtml;
  }

  // Base de Memória & Aprendizado Contínuo da IA
  const ms = d.memoria_stats || {};
  const mStatsEl = document.getElementById("agMemStats");
  if (mStatsEl) {
    mStatsEl.textContent =
      `Conhecimentos ativos: ${ms.memorias_ativas || 0}` +
      (ms.memorias_admin_only ? ` (${ms.memorias_admin_only} privados 100% Admin)` : "") +
      (ms.memorias_pendentes ? ` • Pendentes de aprovação: ${ms.memorias_pendentes}` : "") +
      ` • Feedbacks: 👍 ${ms.feedback_positivo || 0} / 👎 ${ms.feedback_negativo || 0}`;
  }
  const mems = d.memorias || [];
  const mBody = document.getElementById("agMemBody");
  if (mBody) {
    mBody.innerHTML = mems.length
      ? mems.map(m => {
        const escBadge = m.escopo === "ADMIN_ONLY"
          ? `<span class="pill warn">100% ADMIN</span>`
          : `<span class="pill blue">COMPARTILHADO</span>`;
        const stBadge = m.status === "ativo"
          ? `<span class="pill ok">ativo</span>`
          : `<span class="pill warn">${esc(m.status)}</span>`;
        let acoes = "";
        if (hasPerm("agente.aprovar")) {
          if (m.status !== "ativo") acoes += `<button class="btn sm success" data-mem-act="aprovar" data-mem-id="${m.id}">Aprovar</button> `;
          if (m.escopo === "COMPARTILHADO") acoes += `<button class="btn sm" data-mem-act="restringir_admin" data-mem-id="${m.id}">Só Admin</button> `;
          else acoes += `<button class="btn sm" data-mem-act="compartilhar" data-mem-id="${m.id}">Compartilhar</button> `;
          acoes += `<button class="btn sm danger" data-mem-act="excluir" data-mem-id="${m.id}">Excluir</button>`;
        }
        return `
          <tr>
            <td><strong>${esc(m.categoria)}</strong><div style="margin-top:3px;">${escBadge}</div></td>
            <td style="font-size:0.83rem;">${esc(m.conteudo)}</td>
            <td>${stBadge}<div class="muted" style="font-size:0.74rem; margin-top:3px;">${esc(m.fonte)} • ${esc(m.criado_por)}</div></td>
            <td class="num">${m.acessos || 0}</td>
            <td style="white-space:nowrap;">${acoes || "<span class='muted'>Somente leitura</span>"}</td>
          </tr>`;
      }).join("")
      : `<tr><td colspan="5" class="muted">Nenhum conhecimento gravado ainda. Ensine uma regra acima, use o chat ou rode o Garimpo/Radar para a IA aprender.</td></tr>`;

    mBody.querySelectorAll("[data-mem-act]").forEach(b => b.onclick = async () => {
      try {
        await api("/api/agente/memoria/gerenciar", {
          method: "POST",
          body: { id: Number(b.dataset.memId), acao: b.dataset.memAct },
        });
        toast("Base de conhecimento da IA atualizada!");
        carregarCentralAgente();
      } catch (e) { toast(e.message); }
    });
  }

  // IAs Colaboradoras (100% Admin)
  const colabs = d.colaboradores || [];
  const cBody = document.getElementById("agColabsBody");
  if (cBody) {
    cBody.innerHTML = colabs.length
      ? colabs.map(c => `
        <tr>
          <td><strong>${esc(c.nome)}</strong></td>
          <td><code>${esc(c.provedor)}</code> • ${esc(c.modelo)}<div class="muted" style="font-size:0.74rem;">${esc(c.base_url)}</div></td>
          <td><span class="pill ${c.ultimo_status === "online_ok" ? "ok" : (c.ultimo_status.startsWith("erro") ? "err" : "")}">${esc(c.ultimo_status)}</span> ${c.ultima_latencia_ms ? `<span class="muted" style="font-size:0.74rem;">${c.ultima_latencia_ms} ms</span>` : ""}</td>
          <td style="white-space:nowrap;">
            <button type="button" class="btn sm" data-col-test="${c.id}">Testar</button>
            <button type="button" class="btn sm danger" data-col-del="${c.id}">Remover</button>
          </td>
        </tr>`).join("")
      : `<tr><td colspan="4" class="muted">Nenhuma IA colaboradora cadastrada ainda (o sistema usa o Ollama local). Use os presets acima para conectar Gemini, Groq, OpenRouter ou outro Ollama na rede.</td></tr>`;

    cBody.querySelectorAll("[data-col-test]").forEach(b => b.onclick = async () => {
      b.disabled = true; b.textContent = "Testando...";
      try {
        const r = await api("/api/agente/colaboradores/testar", { method: "POST", body: { id: Number(b.dataset.colTest) } });
        toast(r.ok ? `✅ ${r.nome} OK (${r.latencia_ms} ms)!` : `❌ ${r.erro}`);
        carregarCentralAgente();
      } catch (e) { toast(e.message); carregarCentralAgente(); }
    });
    cBody.querySelectorAll("[data-col-del]").forEach(b => b.onclick = async () => {
      if (!confirm("Remover esta IA colaboradora?")) return;
      await api(`/api/agente/colaboradores/${b.dataset.colDel}`, { method: "DELETE" });
      toast("IA colaboradora removida.");
      carregarCentralAgente();
    });
  }

  // Histórico recente de pesquisas profundas
  const pps = d.pesquisas_profundas || [];
  const ppHist = document.getElementById("ppHistBox");
  if (ppHist) {
    ppHist.innerHTML = pps.length
      ? `<strong>Últimas pesquisas profundas salvas:</strong> ` + pps.slice(0, 5).map(p =>
        `<span class="pill" style="margin:2px;">${esc(p.consulta)} (${p.total_fontes} fontes • ${p.aprendizados_gerados} aprend.)</span>`
      ).join(" ")
      : "Nenhuma pesquisa profunda executada ainda. Digite qualquer produto, filamento ou peça acima para testar.";
  }

  // Relatórios
  const rels = d.relatorios || [];
  document.getElementById("relatoriosLista").innerHTML = rels.length
    ? rels.slice(0, 6).map((r, i) => `
      <div style="display:flex; justify-content:space-between; align-items:center; padding:7px 0; border-bottom:1px solid var(--border); gap:8px;">
        <div><strong>${esc(r.titulo)}</strong><div class="muted" style="font-size:0.77rem;">${esc(r.criado_em)} • ${esc(r.resumo)}</div></div>
        <button type="button" class="btn sm" data-open-rel="${i}">Ler</button>
      </div>`).join("")
    : `<div class="muted">Nenhum relatório gerado ainda.</div>`;

  document.querySelectorAll("[data-open-rel]").forEach(b => b.onclick = () => {
    const r = rels[Number(b.dataset.openRel)];
    const box = document.getElementById("relatorioConteudo");
    box.textContent = r.conteudo_md;
    box.classList.remove("hidden");
  });

  // Histórico e aprovações do agente
  const hist = d.historico || [];
  document.getElementById("agHistBody").innerHTML = hist.length
    ? hist.map(h => {
      let acaoHtml = `<span class="pill">${esc(h.status_aprovacao)}</span>`;
      if (h.status_aprovacao === "pendente" && hasPerm("agente.aprovar")) {
        acaoHtml = `
          <button class="btn sm success" data-dec="aprovada" data-id="${h.id}">Aprovar</button>
          <button class="btn sm danger" data-dec="rejeitada" data-id="${h.id}">Rejeitar</button>
        `;
      } else if (h.aprovado_por) {
        acaoHtml = `<span class="pill ${h.status_aprovacao === "aprovada" ? "ok" : "err"}">${esc(h.status_aprovacao)} (${esc(h.aprovado_por)})</span>`;
      }
      return `
        <tr>
          <td class="muted">${esc((h.criado_em || "").slice(5, 16))}</td>
          <td><strong>${esc(h.tipo_tarefa)}</strong><div class="muted" style="font-size:0.75rem;">${esc(h.modelo_ia || "")}</div></td>
          <td><span class="pill ${h.status === "concluida" ? "ok" : (h.status === "erro" ? "err" : "warn")}">${esc(h.status)}</span></td>
          <td>${esc(h.resumo)}${h.recomendacao ? `<div class="muted" style="font-size:0.78rem; margin-top:3px;"><strong>Recomendação:</strong> ${esc(h.recomendacao)}</div>` : ""}</td>
          <td>${acaoHtml}</td>
        </tr>`;
    }).join("")
    : `<tr><td colspan="5" class="muted">Sem atividades registradas ainda.</td></tr>`;

  document.querySelectorAll("[data-dec]").forEach(b => b.onclick = async () => {
    try {
      await api("/api/agente/decidir", { method: "POST", body: { id: Number(b.dataset.id), decisao: b.dataset.dec } });
      toast(`Recomendação ${b.dataset.dec}!`);
      carregarCentralAgente();
    } catch (e) { toast(e.message); }
  });
}

document.getElementById("btnSalvarOllama").onclick = async () => {
  try {
    await api("/api/agente/config", {
      method: "POST",
      body: {
        ollama_url: document.getElementById("agUrl").value.trim(),
        ollama_modelo: document.getElementById("agModelo").value,
        ollama_temperatura: Number(document.getElementById("agTemp").value),
        ollama_max_tokens: Number(document.getElementById("agTokens").value),
      },
    });
    toast("Configuração do Ollama salva!");
    carregarCentralAgente();
  } catch (e) { toast(e.message); }
};

document.getElementById("btnTestarOllama").onclick = async () => {
  const out = document.getElementById("agTestOut");
  out.textContent = "Testando comunicação com Ollama...";
  try {
    const res = await api("/api/agente/testar", {
      method: "POST",
      body: { url: document.getElementById("agUrl").value.trim(), modelo: document.getElementById("agModelo").value },
    });
    out.textContent = res.ok
      ? `✅ Sucesso (${res.modelo} em ${res.latencia_ms} ms): ${res.resposta}`
      : `⚠️ ${res.erro}`;
  } catch (e) {
    out.textContent = `❌ ${e.message}`;
  }
};

document.getElementById("btnPullModelo").onclick = async () => {
  const m = document.getElementById("agPullModelo").value.trim();
  if (!m) { toast("Informe o nome do modelo, ex.: llama3.2:3b"); return; }
  try {
    await api("/api/agente/baixar-modelo", { method: "POST", body: { modelo: m } });
    toast(`Download de ${m} iniciado no Ollama em segundo plano!`);
    carregarCentralAgente();
  } catch (e) { toast(e.message); }
};

document.getElementById("btnRelDiario").onclick = async () => {
  const r = await api("/api/relatorios/gerar", { method: "POST", body: { tipo: "diario" } });
  toast("Relatório diário gerado!");
  await carregarCentralAgente();
  const box = document.getElementById("relatorioConteudo");
  box.textContent = r.relatorio.conteudo_md;
  box.classList.remove("hidden");
};
document.getElementById("btnRelSemanal").onclick = async () => {
  const r = await api("/api/relatorios/gerar", { method: "POST", body: { tipo: "semanal" } });
  toast("Relatório semanal gerado!");
  await carregarCentralAgente();
  const box = document.getElementById("relatorioConteudo");
  box.textContent = r.relatorio.conteudo_md;
  box.classList.remove("hidden");
};

document.getElementById("ensinarIaForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const conteudo = document.getElementById("memConteudo").value.trim();
  if (!conteudo) return;
  try {
    const r = await api("/api/agente/memoria", {
      method: "POST",
      body: {
        categoria: document.getElementById("memCat").value,
        conteudo,
        escopo: hasPerm("agente.configurar") ? document.getElementById("memEscopo").value : "COMPARTILHADO",
      },
    });
    document.getElementById("memConteudo").value = "";
    toast(
      r.memoria.status === "ativo"
        ? "Conhecimento aprendido e ativado na IA!"
        : "Sugestão enviada para aprovação do Administrador!"
    );
    carregarCentralAgente();
  } catch (ex) { toast(ex.message); }
});

document.getElementById("btnConsolidarAprend").onclick = async () => {
  const btn = document.getElementById("btnConsolidarAprend");
  btn.disabled = true; btn.textContent = "Consolidando padrões...";
  try {
    const r = await api("/api/agente/consolidar-aprendizado", { method: "POST", body: {} });
    toast(`Auto-aprendizado concluído: ${r.padroes_consolidados} padrão(ões) reais consolidados!`);
    carregarCentralAgente();
  } catch (ex) { toast(ex.message); }
  finally { btn.disabled = false; btn.textContent = "🧠 Consolidar Padrões Reais Agora"; }
};

document.getElementById("pesqProfForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = document.getElementById("pesqProfQuery").value.trim();
  if (!q) return;
  const btn = document.getElementById("btnPesqProf");
  btn.disabled = true; btn.textContent = "Pesquisando lojas + web + IA...";
  try {
    const r = await api("/api/agente/pesquisa-profunda", {
      method: "POST",
      body: { consulta: q, usar_colaboradores: document.getElementById("pesqProfUsarColabs").checked },
    });
    const p = r.pesquisa;
    document.getElementById("pesqProfResult").classList.remove("hidden");
    const mv = p.melhor_valor || {};
    const ma = p.melhor_acessibilidade || {};
    document.getElementById("ppMelhorVal").textContent = mv.preco_por_kg || mv.preco
      ? `${BRL(mv.preco_por_kg || mv.preco)}${mv.preco_por_kg ? "/kg" : ""}`
      : "Consultar links";
    document.getElementById("ppMelhorValSub").textContent = mv.titulo
      ? `${mv.titulo.slice(0, 55)} • ${mv.fornecedor}`
      : "Sem preço explícito nos snippets";
    document.getElementById("ppMelhorAcess").textContent = ma.score_acessibilidade != null
      ? `${ma.score_acessibilidade}/100 (${ma.fornecedor || ""})`
      : "—";
    document.getElementById("ppMelhorAcessSub").textContent = ma.motivos_acessibilidade || "";
    document.getElementById("ppIasUsadas").textContent = p.ias_utilizadas || "Ollama Local";
    document.getElementById("ppAprendSub").textContent =
      `${p.total_fontes} fontes reais • ✨ ${p.aprendizados_gerados} aprendizados salvos (${(p.duracao_ms / 1000).toFixed(1)}s)`;
    document.getElementById("ppSintese").textContent = p.sintese_ia || "";

    const ofs = p.ofertas || [];
    document.getElementById("ppOfertasBody").innerHTML = ofs.length
      ? ofs.map((o, idx) => `
        <tr>
          <td>${idx + 1}</td>
          <td><strong>${esc(o.titulo)}</strong><div class="muted" style="font-size:0.74rem;">${esc(o.disponibilidade)} • ${esc(o.motivos_acessibilidade || "")}</div></td>
          <td>${esc(o.fornecedor)}<div class="muted" style="font-size:0.73rem;">${esc(o.fonte)}</div></td>
          <td class="num ${o.preco_por_kg || o.preco ? "txt-green" : "muted"}">${o.preco_por_kg ? BRL(o.preco_por_kg) + "/kg" : (o.preco ? BRL(o.preco) : "Consultar")}</td>
          <td class="num"><span class="pill ${o.score_acessibilidade >= 70 ? "ok" : "blue"}">${o.score_acessibilidade}/100</span></td>
          <td class="num"><strong>${o.score_geral}</strong></td>
          <td><a class="btn sm" href="${esc(o.link)}" target="_blank" rel="noopener">Abrir</a></td>
        </tr>`).join("")
      : `<tr><td colspan="7" class="muted">Nenhuma oferta retornada para esta consulta.</td></tr>`;

    toast(`Pesquisa concluída com ${p.total_fontes} fontes e ${p.aprendizados_gerados} novos aprendizados!`);
    carregarCentralAgente();
  } catch (ex) { toast(ex.message); }
  finally { btn.disabled = false; btn.textContent = "Pesquisar Valor & Acessibilidade"; }
});

const IA_PRESETS = {
  gemini: { nome: "Google Gemini Flash", prov: "gemini", url: "https://generativelanguage.googleapis.com", modelo: "gemini-2.5-flash" },
  groq: { nome: "Groq Llama 3.3 70B", prov: "openai_compat", url: "https://api.groq.com/openai/v1", modelo: "llama-3.3-70b-versatile" },
  openrouter: { nome: "OpenRouter Free/Pro", prov: "openai_compat", url: "https://openrouter.ai/api/v1", modelo: "meta-llama/llama-3.3-70b-instruct:free" },
  ollama_remoto: { nome: "Ollama Rede Local", prov: "ollama_remoto", url: "http://192.168.1.100:11434", modelo: "qwen2.5:7b" },
};
document.querySelectorAll("[data-preset-ia]").forEach(btn => btn.onclick = () => {
  const p = IA_PRESETS[btn.dataset.presetIa];
  if (!p) return;
  document.getElementById("colNome").value = p.nome;
  document.getElementById("colProv").value = p.prov;
  document.getElementById("colUrl").value = p.url;
  document.getElementById("colModelo").value = p.modelo;
  toast(`Preset ${p.nome} preenchido! Cole sua API Key e clique em Salvar.`);
});

document.getElementById("colabIaForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/agente/colaboradores", {
      method: "POST",
      body: {
        nome: document.getElementById("colNome").value.trim(),
        provedor: document.getElementById("colProv").value,
        base_url: document.getElementById("colUrl").value.trim(),
        modelo: document.getElementById("colModelo").value.trim(),
        api_key: document.getElementById("colKey").value.trim(),
      },
    });
    document.getElementById("colKey").value = "";
    toast("IA Colaboradora salva! Clique em Testar para validar a conexão.");
    carregarCentralAgente();
  } catch (ex) { toast(ex.message); }
});

/* ==================== 7. NOTIFICAÇÕES ==================== */

async function carregarNotificacoes() {
  const cat = document.getElementById("nfCat").value;
  const prio = document.getElementById("nfPrio").value;
  const d = await api(`/api/notificacoes?categoria=${encodeURIComponent(cat)}&prioridade=${encodeURIComponent(prio)}`);
  const list = d.notificacoes || [];
  document.getElementById("notifList").innerHTML = list.length
    ? list.map(n => `
      <div class="notif-item ${n.lida ? "" : "unread"} ${esc(n.prioridade)}">
        <div>
          <div style="display:flex; gap:8px; align-items:center; margin-bottom:4px;">
            <span class="pill ${n.prioridade === "alta" ? "err" : (n.prioridade === "media" ? "warn" : "")}">${esc(n.prioridade.toUpperCase())}</span>
            <span class="pill blue">${esc(n.categoria)}</span>
            <span class="muted" style="font-size:0.78rem;">${esc(n.criado_em)}</span>
          </div>
          <strong>${esc(n.titulo)}</strong>
          <div class="muted" style="margin-top:3px;">${esc(n.descricao)}</div>
        </div>
        <div style="display:flex; gap:6px;">
          ${!n.lida ? `<button class="btn sm" data-read-nf="${n.id}">Marcar lida</button>` : `<span class="muted">Lida</span>`}
          <button class="btn sm primary" data-go-nf="${esc((n.link_detalhe || "#dashboard").replace("#", ""))}">Ver</button>
        </div>
      </div>`).join("")
    : `<div class="muted">Nenhuma notificação encontrada com estes filtros.</div>`;

  document.querySelectorAll("[data-read-nf]").forEach(b => b.onclick = async () => {
    await api("/api/notificacoes/ler", { method: "POST", body: { id: Number(b.dataset.readNf) } });
    carregarNotificacoes();
  });
  document.querySelectorAll("[data-go-nf]").forEach(b => b.onclick = () => carregarView(b.dataset.goNf));
}

document.getElementById("nfCat").onchange = () => carregarNotificacoes();
document.getElementById("nfPrio").onchange = () => carregarNotificacoes();
document.getElementById("btnLerTodas").onclick = async () => {
  await api("/api/notificacoes/ler", { method: "POST", body: {} });
  toast("Todas as notificações marcadas como lidas.");
  carregarNotificacoes();
};

/* ==================== 8. AUTOMAÇÕES, BACKUPS & SERVIDOR ==================== */

async function carregarAutomacoesEServidor() {
  const [sv, aut, bkp, aud, cfg] = await Promise.all([
    api("/api/servidor/status"),
    api("/api/automacoes"),
    api("/api/backups"),
    api("/api/auditoria"),
    api("/api/config"),
  ]);

  document.getElementById("servInfo").innerHTML = `
    <div><strong>Versão:</strong> v${esc(sv.versao)} • <strong>Hash de senhas:</strong> ${esc(sv.hash_algoritmo)}</div>
    <div><strong>Acesso na rede local (LAN):</strong> <code>http://${esc(sv.lan_ip)}:${esc(location.port || "8080")}</code></div>
    <div><strong>Pasta persistente de dados:</strong> <code>${esc(sv.dados_dir || sv.banco_caminho)}</code> (${sv.banco_tamanho_kb} KB)</div>
    <div><strong>Pasta de backups:</strong> <code>${esc(sv.backups_dir || "")}</code> (${sv.backups_qtd} arquivo(s))</div>
    <div><strong>Iniciado em:</strong> ${esc(sv.iniciado_em)} • <strong>Uptime:</strong> ${Math.floor(sv.uptime_segundos / 60)} min</div>
  `;

  const c = cfg.configs || {};
  document.getElementById("cfgPla").value = c.preco_ref_pla_kg ?? 95;
  document.getElementById("cfgPetg").value = c.preco_ref_petg_kg ?? 105;
  document.getElementById("cfgMargemMin").value = c.margem_minima_alerta_pct ?? 20;
  document.getElementById("cfgMaoHora").value = c.mao_de_obra_hora ?? 15;

  document.getElementById("backupsBody").innerHTML = (bkp.backups || []).length
    ? bkp.backups.map(b => `
      <tr>
        <td><code>${esc(b.arquivo)}</code></td>
        <td class="num">${(b.tamanho_bytes / 1024).toFixed(1)} KB</td>
        <td class="muted">${esc(b.criado_em)}</td>
        <td style="display:flex; gap:5px; flex-wrap:wrap;">
          <a class="btn sm" href="/api/backups/download/${encodeURIComponent(b.arquivo)}">Baixar</a>
          ${b.tipo !== "completo_zip" ? `<button class="btn sm" data-restore="${esc(b.arquivo)}">Restaurar</button>` : `<span class="pill blue">ZIP Completo</span>`}
        </td>
      </tr>`).join("")
    : `<tr><td colspan="4" class="muted">Nenhum backup criado ainda.</td></tr>`;

  document.querySelectorAll("[data-restore]").forEach(btn => btn.onclick = async () => {
    if (!confirm(`Restaurar o backup ${btn.dataset.restore}? Um backup de segurança do estado atual será salvo antes.`)) return;
    try {
      const r = await api("/api/backups/restaurar", { method: "POST", body: { arquivo: btn.dataset.restore } });
      toast(`Backup restaurado! Segurança salva em ${r.backup_seguranca}`);
      carregarAutomacoesEServidor();
    } catch (e) { toast(e.message); }
  });

  document.getElementById("autoBody").innerHTML = (aut.automacoes || []).map(a => `
    <tr>
      <td><strong>${esc(a.nome)}</strong><div class="muted" style="font-size:0.75rem;">${esc(a.ultimo_resumo || "")}</div></td>
      <td><input type="checkbox" data-aut-check="${esc(a.chave_tarefa)}" ${a.ativa ? "checked" : ""} /></td>
      <td><input type="number" min="5" max="43200" style="width:92px;" data-aut-min="${esc(a.chave_tarefa)}" value="${a.intervalo_minutos}" /></td>
      <td class="muted" style="font-size:0.78rem;">${esc(a.ultima_execucao || "Nunca")}</td>
      <td><span class="pill ${a.ultimo_status === "ok" ? "ok" : (a.ultimo_status === "erro" ? "err" : "")}">${esc(a.ultimo_status)}</span></td>
      <td style="display:flex; gap:6px;">
        <button class="btn sm" data-aut-save="${esc(a.chave_tarefa)}">Salvar</button>
        <button class="btn sm primary" data-aut-run="${esc(a.chave_tarefa)}">Rodar</button>
      </td>
    </tr>`).join("");

  document.querySelectorAll("[data-aut-save]").forEach(btn => btn.onclick = async () => {
    const k = btn.dataset.autSave;
    const ativa = document.querySelector(`[data-aut-check="${k}"]`).checked;
    const iv = Number(document.querySelector(`[data-aut-min="${k}"]`).value);
    await api("/api/automacoes", { method: "POST", body: { chave_tarefa: k, ativa, intervalo_minutos: iv } });
    toast("Automação atualizada!");
    carregarAutomacoesEServidor();
  });

  document.querySelectorAll("[data-aut-run]").forEach(btn => btn.onclick = async () => {
    const k = btn.dataset.autRun;
    btn.disabled = true; btn.textContent = "...";
    try {
      const r = await api("/api/automacoes/executar", { method: "POST", body: { chave_tarefa: k } });
      toast(r.resumo || "Rotina executada!");
      carregarAutomacoesEServidor();
    } catch (e) { toast(e.message); }
  });

  document.getElementById("auditBody").innerHTML = (aud.logs || []).slice(0, 30).map(l => `
    <tr>
      <td class="muted" style="font-size:0.77rem;">${esc(l.criado_em)}</td>
      <td><strong>${esc(l.username)}</strong></td>
      <td>${esc(l.acao)}</td>
      <td>${esc(l.recurso)}</td>
      <td class="muted">${esc(l.ip)}</td>
      <td class="muted" style="font-size:0.78rem;">${esc(l.detalhes)}</td>
    </tr>`).join("");
}

document.getElementById("btnRefreshServ").onclick = () => carregarAutomacoesEServidor();
document.getElementById("btnCriarBackup").onclick = async () => {
  const r = await api("/api/backups", { method: "POST", body: {} });
  toast(`Backup criado: ${r.backup.arquivo}`);
  carregarAutomacoesEServidor();
};

document.getElementById("btnCheckUpdate").onclick = async () => {
  const box = document.getElementById("updateBox");
  box.textContent = "Consultando repositório GitHub...";
  try {
    const u = await api("/api/sistema/atualizacoes");
    if (!u.ok) {
      box.textContent = `⚠️ ${u.erro}`;
      return;
    }
    const statusTxt = u.ha_atualizacao
      ? `🆕 Nova versão disponível: v${esc(u.versao_disponivel)} (atual: v${esc(u.versao_atual)})`
      : `✅ Sistema atualizado na versão v${esc(u.versao_atual)} (mais recente no GitHub: v${esc(u.versao_disponivel)})`;
    box.innerHTML = `
      <div><strong>${statusTxt}</strong></div>
      <div style="margin-top:4px; white-space:pre-wrap;">${esc(u.novidades || "")}</div>
      <div style="margin-top:6px;"><a class="btn sm" href="${esc(u.link_download)}" target="_blank" rel="noopener">Abrir no GitHub</a></div>
    `;
  } catch (e) { box.textContent = `❌ ${e.message}`; }
};

document.getElementById("btnPrepUpdate").onclick = async () => {
  try {
    const r = await api("/api/sistema/preparar-atualizacao", { method: "POST", body: {} });
    toast(`Backup pré-atualização criado: ${r.backup.arquivo}`);
    carregarAutomacoesEServidor();
  } catch (e) { toast(e.message); }
};
document.getElementById("btnSalvarConfigs").onclick = async () => {
  await api("/api/config", {
    method: "POST",
    body: {
      preco_ref_pla_kg: Number(document.getElementById("cfgPla").value),
      preco_ref_petg_kg: Number(document.getElementById("cfgPetg").value),
      margem_minima_alerta_pct: Number(document.getElementById("cfgMargemMin").value),
      mao_de_obra_hora: Number(document.getElementById("cfgMaoHora").value),
    },
  });
  APP.calcMeta = null;
  toast("Parâmetros salvos!");
};

/* ==================== 9. USUÁRIOS & PERMISSÕES ==================== */

async function carregarUsuarios() {
  const d = await api("/api/usuarios");
  document.getElementById("usersBody").innerHTML = (d.usuarios || []).map(u => `
    <tr>
      <td><strong>${esc(u.username)}</strong></td>
      <td>${esc(u.nome_completo)}<div class="muted" style="font-size:0.76rem;">${esc(u.email)}</div></td>
      <td><span class="pill blue">${esc(u.papel)}</span></td>
      <td><span class="pill ${u.ativo ? "ok" : "err"}">${u.ativo ? "Ativo" : "Inativo"}</span></td>
      <td class="muted" style="font-size:0.77rem;">${esc(u.ultimo_login || "Nunca")}</td>
      <td style="display:flex; gap:5px; flex-wrap:wrap;">
        <button class="btn sm" data-reset-pw="${u.id}" data-uname="${esc(u.username)}">Redefinir senha</button>
        <button class="btn sm ${u.ativo ? "danger" : "success"}" data-toggle-u="${u.id}" data-ativo="${u.ativo ? 0 : 1}">${u.ativo ? "Desativar" : "Ativar"}</button>
      </td>
    </tr>`).join("");

  document.querySelectorAll("[data-reset-pw]").forEach(b => b.onclick = async () => {
    const nova = prompt(`Digite a nova senha administrativa para '${b.dataset.uname}' (mínimo 6 caracteres):`);
    if (!nova) return;
    try {
      await api(`/api/usuarios/${b.dataset.resetPw}`, { method: "PUT", body: { nova_senha: nova, desbloquear: true } });
      toast(`Senha de '${b.dataset.uname}' redefinida e sessões antigas encerradas.`);
    } catch (e) { toast(e.message); }
  });

  document.querySelectorAll("[data-toggle-u]").forEach(b => b.onclick = async () => {
    try {
      await api(`/api/usuarios/${b.dataset.toggleU}`, { method: "PUT", body: { ativo: b.dataset.ativo === "1" } });
      toast("Status do usuário atualizado.");
      carregarUsuarios();
    } catch (e) { toast(e.message); }
  });
}

document.getElementById("novoUserForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/usuarios", {
      method: "POST",
      body: {
        nome_completo: document.getElementById("nuNome").value,
        username: document.getElementById("nuUser").value,
        email: document.getElementById("nuEmail").value,
        papel: document.getElementById("nuPapel").value,
        senha: document.getElementById("nuSenha").value,
      },
    });
    e.target.reset();
    toast("Usuário cadastrado com senha protegida por hash seguro!");
    carregarUsuarios();
  } catch (ex) { toast(ex.message); }
});

/* ==================== CHAT FLUTUANTE COM AGENTE IA REAL ==================== */

function renderMsgAssistantHtml(m) {
  const chatId = m.id || m.chat_id || 0;
  const modelo = m.modelo_ia || m.modelo || "";
  const fontes = m.fontes_web || [];
  const fontesHtml = fontes.length
    ? `<div class="msg-sources"><strong>🌐 Fontes reais pesquisadas:</strong>${fontes.map(f =>
      `<a href="${esc(f.url)}" target="_blank" rel="noopener">↗ ${esc(f.titulo)} (${esc(f.dominio || "")})</a>`
    ).join("")}</div>`
    : "";
  const memHtml = m.memorias_usadas ? `<span>🧠 ${m.memorias_usadas} memória(s)</span>` : "";
  const aprHtml = m.aprendeu_novo
    ? `<span class="txt-green">✨ Aprendido (${esc(m.aprendeu_novo.status)})</span>`
    : "";
  const fbHtml = chatId
    ? `<span style="margin-left:auto; display:inline-flex; gap:4px;">
         <button type="button" class="fb-btn" data-fb-id="${chatId}" data-fb-val="1" title="Resposta útil">👍</button>
         <button type="button" class="fb-btn" data-fb-id="${chatId}" data-fb-val="-1" title="Corrigir e ensinar IA">👎 Corrigir</button>
       </span>`
    : "";
  const metaHtml = (modelo || memHtml || aprHtml || fbHtml)
    ? `<div class="msg-meta">${modelo ? `<span>🤖 ${esc(modelo)}</span>` : ""}${memHtml}${aprHtml}${fbHtml}</div>`
    : "";
  return `<div class="msg assistant"><div style="white-space:pre-wrap;">${esc(m.mensagem || m.resposta || "")}</div>${fontesHtml}${metaHtml}</div>`;
}

function bindChatFeedback(container) {
  container.querySelectorAll("[data-fb-id]").forEach(btn => {
    if (btn.dataset.bound) return;
    btn.dataset.bound = "1";
    btn.onclick = async () => {
      const chatId = Number(btn.dataset.fbId);
      const val = Number(btn.dataset.fbVal);
      let correcao = "";
      if (val < 0) {
        correcao = prompt("Como a IA deveria responder ou qual regra ela deve aprender para as próximas vezes?") || "";
        if (!correcao.trim()) return;
      }
      try {
        const res = await api("/api/agente/feedback", {
          method: "POST",
          body: { chat_id: chatId, avaliacao: val, correcao },
        });
        toast(
          val > 0
            ? "Feedback positivo registrado!"
            : (res.memoria_criada && res.memoria_criada.status === "ativo"
              ? "Correção aprendida e ativada na memória da IA!"
              : "Correção registrada e enviada para aprovação do Administrador!")
        );
      } catch (ex) { toast(ex.message); }
    };
  });
}

async function carregarChat() {
  const d = await api("/api/agente/chat");
  const pIa = d.perfil_ia || APP.perfilIa;
  const ol = d.ollama || {};
  const ms = d.memoria_stats || {};
  const badge = document.getElementById("chatTierBadge");
  if (badge && pIa) {
    badge.textContent = `${pIa.nivel_pct}% ${pIa.is_admin ? "Admin" : "Usuário"}`;
    badge.className = "pill " + (pIa.is_admin ? "ok" : "blue");
  }
  const sub = document.getElementById("chatSub");
  if (sub) {
    const mod = ol.modelo_configurado || (ol.modelos && ol.modelos[0] ? ol.modelos[0].name : "sem modelo");
    sub.textContent = `${ol.online ? "Ollama ONLINE" : "Ollama OFFLINE"} (${mod}) • 🧠 ${ms.memorias_ativas || 0} memórias`;
  }

  const box = document.getElementById("chatMsgs");
  const msgs = d.mensagens || [];
  box.innerHTML = msgs.length
    ? msgs.map(m => m.papel === "user" ? `<div class="msg user">${esc(m.mensagem)}</div>` : renderMsgAssistantHtml(m)).join("")
    : `<div class="msg assistant">Olá! Sou a IA Local Real rodando no seu Ollama (<strong>${esc(pIa ? pIa.rotulo : "")}</strong>). Posso pesquisar na web em tempo real, analisar seus dados autorizados e aprender regras novas com você. Como posso ajudar?</div>`;
  bindChatFeedback(box);
  box.scrollTop = box.scrollHeight;
}

document.getElementById("chatFab").onclick = () => {
  const dr = document.getElementById("chatDrawer");
  dr.classList.toggle("hidden");
  if (!dr.classList.contains("hidden")) carregarChat();
};
document.getElementById("btnCloseChat").onclick = () => document.getElementById("chatDrawer").classList.add("hidden");
document.getElementById("btnLimparChat").onclick = async () => {
  if (!confirm("Limpar o histórico visual desta conversa? As memórias aprendidas pela IA continuarão salvas.")) return;
  try {
    await api("/api/agente/chat/limpar", { method: "POST", body: {} });
    await carregarChat();
    toast("Conversa limpa. Memórias de longo prazo mantidas!");
  } catch (ex) { toast(ex.message); }
};

document.getElementById("chatForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = document.getElementById("chatInput");
  const btn = document.getElementById("btnSendChat");
  const txt = inp.value.trim();
  if (!txt) return;
  const forcarWeb = document.getElementById("chatWebToggle").checked;
  inp.value = "";
  btn.disabled = true;
  const box = document.getElementById("chatMsgs");
  box.insertAdjacentHTML("beforeend", `<div class="msg user">${esc(txt)}</div>`);
  box.insertAdjacentHTML("beforeend", `<div class="msg assistant" id="chatTyping">${forcarWeb ? "🌐 Pesquisando na web e pensando no Ollama local..." : "🤖 Consultando memórias e gerando resposta real no Ollama..."}</div>`);
  box.scrollTop = box.scrollHeight;
  try {
    const r = await api("/api/agente/chat", { method: "POST", body: { mensagem: txt, pesquisar_web: forcarWeb } });
    const typ = document.getElementById("chatTyping");
    if (typ) typ.outerHTML = renderMsgAssistantHtml(r);
    bindChatFeedback(box);
    box.scrollTop = box.scrollHeight;
  } catch (ex) {
    const typ = document.getElementById("chatTyping");
    if (typ) typ.textContent = `⚠️ ${ex.message}`;
  } finally {
    btn.disabled = false;
  }
});

verificarAuthInicial();

/* ==================== 3B. ESTÚDIO 3D (MÓDULO INTERNO) ==================== */

const STUDIO = {
  iniciado: false,
  nome: "",
  stlBase64: "",
  analise: null,
  mesas: {},
  wireframe: false,
  yaw: 0.65,
  pitch: 0.48,
  zoom: 1.0,
  dragging: false,
  lastX: 0,
  lastY: 0,
};

function studioPrepParams() {
  return {
    impressora: document.getElementById("stPrepImp").value,
    material: document.getElementById("stPrepMat").value,
    infill_pct: Number(document.getElementById("stPrepInfill").value) || 20,
    camada_mm: Number(document.getElementById("stPrepCamada").value) || 0.20,
    paredes: Number(document.getElementById("stPrepParedes").value) || 2,
    usar_suporte: document.getElementById("stPrepSuporte").checked,
  };
}

function atualizarPainelEstudio(nome, analise, stlB64) {
  STUDIO.nome = nome || STUDIO.nome || "Peça 3D";
  STUDIO.analise = analise;
  if (stlB64) STUDIO.stlBase64 = stlB64;

  document.getElementById("stModelTitle").textContent = `Visualizador 3D — ${STUDIO.nome}`;
  document.getElementById("stSaveNome").value = STUDIO.nome;
  const mesa = analise.mesa_mm || [250, 250, 250];
  const impNome = (STUDIO.mesas[analise.impressora] && STUDIO.mesas[analise.impressora].nome) || analise.impressora;
  document.getElementById("stMesaSub").textContent = `Mesa ativa: ${impNome} (${mesa[0]} × ${mesa[1]} × ${mesa[2]} mm) • Material: ${analise.material}`;

  const badge = document.getElementById("stFitBadge");
  if (analise.cabe_na_mesa) {
    badge.className = "pill ok";
    badge.textContent = `✓ Cabe na mesa (${impNome})`;
  } else {
    badge.className = "pill err";
    badge.textContent = `⚠ Excede a mesa (${mesa[0]}×${mesa[1]}×${mesa[2]} mm)`;
  }

  document.getElementById("stDims").textContent = `${analise.dim_x_mm} × ${analise.dim_y_mm} × ${analise.dim_z_mm} mm`;
  document.getElementById("stTris").textContent = Number(analise.triangulos).toLocaleString("pt-BR");
  document.getElementById("stVol").textContent = `${analise.volume_solido_cm3} cm³`;
  document.getElementById("stPeso").textContent = `${analise.peso_estimado_g} g`;
  document.getElementById("stTempo").textContent = `${analise.tempo_estimado_h} h`;

  renderCanvas3D();
}

function renderCanvas3D() {
  const canvas = document.getElementById("stCanvas");
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const W = Math.max(300, Math.floor(rect.width || 600));
  const H = Math.max(240, Math.floor(rect.height || 360));
  if (canvas.width !== Math.floor(W * dpr) || canvas.height !== Math.floor(H * dpr)) {
    canvas.width = Math.floor(W * dpr);
    canvas.height = Math.floor(H * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);

  const analise = STUDIO.analise;
  const mesa = (analise && analise.mesa_mm) ? analise.mesa_mm : [250, 250, 250];
  const halfX = mesa[0] / 2, halfY = mesa[1] / 2;
  const maxDim = Math.max(mesa[0], mesa[1], analise ? Math.max(analise.dim_x_mm, analise.dim_y_mm, analise.dim_z_mm) : 120);
  const scale = (Math.min(W, H) * 0.72 * STUDIO.zoom) / maxDim;
  const cy = Math.cos(STUDIO.yaw), sy = Math.sin(STUDIO.yaw);
  const cp = Math.cos(STUDIO.pitch), sp = Math.sin(STUDIO.pitch);
  const centerZ = analise ? analise.dim_z_mm * 0.35 : 20;

  function proj(x, y, z) {
    const zc = z - centerZ;
    const x1 = x * cy - y * sy;
    const y1 = x * sy + y * cy;
    const y2 = y1 * cp - zc * sp;
    const z2 = y1 * sp + zc * cp;
    const dist = maxDim * 2.4;
    const f = dist / Math.max(20, dist - y2);
    return [W / 2 + x1 * scale * f, H * 0.56 - z2 * scale * f, y2];
  }

  // Grade da mesa de impressão (Z = 0)
  ctx.strokeStyle = "rgba(148, 163, 184, 0.22)";
  ctx.lineWidth = 1;
  const step = 25;
  ctx.beginPath();
  for (let gx = -halfX; gx <= halfX + 0.1; gx += step) {
    const a = proj(gx, -halfY, 0), b = proj(gx, halfY, 0);
    ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]);
  }
  for (let gy = -halfY; gy <= halfY + 0.1; gy += step) {
    const a = proj(-halfX, gy, 0), b = proj(halfX, gy, 0);
    ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]);
  }
  ctx.stroke();

  // Borda destacada da mesa
  const c1 = proj(-halfX, -halfY, 0), c2 = proj(halfX, -halfY, 0), c3 = proj(halfX, halfY, 0), c4 = proj(-halfX, halfY, 0);
  ctx.strokeStyle = analise && !analise.cabe_na_mesa ? "rgba(239, 68, 68, 0.85)" : "rgba(56, 189, 248, 0.65)";
  ctx.lineWidth = 1.6;
  ctx.beginPath();
  ctx.moveTo(c1[0], c1[1]); ctx.lineTo(c2[0], c2[1]); ctx.lineTo(c3[0], c3[1]); ctx.lineTo(c4[0], c4[1]); ctx.closePath();
  ctx.stroke();

  if (!analise || !analise.preview_tris || !analise.preview_tris.length) {
    ctx.fillStyle = "#94a3b8";
    ctx.font = "600 14px Segoe UI, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("Abra um arquivo STL/OBJ ou gere uma peça no Configurador ao lado", W / 2, H / 2 - 10);
    return;
  }

  // Renderização com Painter's Algorithm + iluminação difusa Lambert
  const light = [0.45, -0.55, 0.70];
  const lLen = Math.hypot(light[0], light[1], light[2]);
  const lx = light[0] / lLen, ly = light[1] / lLen, lz = light[2] / lLen;

  const drawList = [];
  for (const t of analise.preview_tris) {
    const [a, b, c] = t;
    const ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2];
    const vx = c[0] - a[0], vy = c[1] - a[1], vz = c[2] - a[2];
    const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
    const nm = Math.hypot(nx, ny, nz) || 1;
    const ndl = Math.abs((nx / nm) * lx + (ny / nm) * ly + (nz / nm) * lz);
    const pa = proj(a[0], a[1], a[2]);
    const pb = proj(b[0], b[1], b[2]);
    const pc = proj(c[0], c[1], c[2]);
    drawList.push({ pa, pb, pc, depth: (pa[2] + pb[2] + pc[2]) / 3, shade: 0.35 + 0.65 * ndl });
  }
  drawList.sort((p, q) => p.depth - q.depth);

  for (const f of drawList) {
    ctx.beginPath();
    ctx.moveTo(f.pa[0], f.pa[1]);
    ctx.lineTo(f.pb[0], f.pb[1]);
    ctx.lineTo(f.pc[0], f.pc[1]);
    ctx.closePath();
    if (!STUDIO.wireframe) {
      const r = Math.round(37 + 60 * f.shade);
      const g = Math.round(110 + 100 * f.shade);
      const b = Math.round(215 + 38 * f.shade);
      ctx.fillStyle = `rgb(${r},${g},${b})`;
      ctx.fill();
      ctx.strokeStyle = "rgba(15, 23, 42, 0.25)";
      ctx.lineWidth = 0.5;
      ctx.stroke();
    } else {
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 0.8;
      ctx.stroke();
    }
  }
}

function initStudioCanvasEvents() {
  const canvas = document.getElementById("stCanvas");
  if (!canvas || canvas.dataset.bound) return;
  canvas.dataset.bound = "1";

  const onDown = (x, y) => { STUDIO.dragging = true; STUDIO.lastX = x; STUDIO.lastY = y; };
  const onMove = (x, y) => {
    if (!STUDIO.dragging) return;
    STUDIO.yaw += (x - STUDIO.lastX) * 0.01;
    STUDIO.pitch = Math.max(-1.35, Math.min(1.45, STUDIO.pitch + (y - STUDIO.lastY) * 0.01));
    STUDIO.lastX = x; STUDIO.lastY = y;
    renderCanvas3D();
  };
  const onUp = () => { STUDIO.dragging = false; };

  canvas.addEventListener("mousedown", e => onDown(e.clientX, e.clientY));
  window.addEventListener("mousemove", e => onMove(e.clientX, e.clientY));
  window.addEventListener("mouseup", onUp);
  canvas.addEventListener("wheel", e => {
    e.preventDefault();
    STUDIO.zoom = Math.max(0.45, Math.min(2.8, STUDIO.zoom * (e.deltaY > 0 ? 0.92 : 1.08)));
    renderCanvas3D();
  }, { passive: false });
  canvas.addEventListener("touchstart", e => { if (e.touches[0]) onDown(e.touches[0].clientX, e.touches[0].clientY); }, { passive: true });
  canvas.addEventListener("touchmove", e => { if (e.touches[0]) { e.preventDefault(); onMove(e.touches[0].clientX, e.touches[0].clientY); } }, { passive: false });
  canvas.addEventListener("touchend", onUp);
  window.addEventListener("resize", () => { if (document.getElementById("view-estudio").classList.contains("active")) renderCanvas3D(); });
}

function renderBibliotecaEstudio(modelos) {
  const body = document.getElementById("stLibBody");
  body.innerHTML = (modelos && modelos.length)
    ? modelos.map(m => `
      <tr>
        <td><strong>${esc(m.nome)}</strong><div class="muted" style="font-size:0.75rem;">${esc(m.material)} • ${esc(m.impressora)} • ${(m.tamanho_bytes / 1024).toFixed(1)} KB</div></td>
        <td><span class="pill blue">${esc(m.categoria)}</span></td>
        <td>${m.dim_x_mm} × ${m.dim_y_mm} × ${m.dim_z_mm}</td>
        <td class="num">${Number(m.triangulos).toLocaleString("pt-BR")}</td>
        <td class="num txt-green">${m.peso_estimado_g} g</td>
        <td class="num">${m.tempo_estimado_h} h</td>
        <td style="display:flex; gap:5px; flex-wrap:wrap;">
          <button type="button" class="btn sm primary" data-st-open="${m.id}">Abrir</button>
          <a class="btn sm" href="/api/estudio/modelos/${m.id}/download?formato=stl_bin">STL</a>
          <a class="btn sm" href="/api/estudio/modelos/${m.id}/download?formato=obj">OBJ</a>
          ${hasPerm("estudio.editar") ? `<button type="button" class="btn sm danger" data-st-del="${m.id}">Excluir</button>` : ""}
        </td>
      </tr>`).join("")
    : `<tr><td colspan="7" class="muted">Nenhum modelo salvo na biblioteca ainda. Gere ou envie um STL/OBJ e clique em "Salvar na Biblioteca".</td></tr>`;

  body.querySelectorAll("[data-st-open]").forEach(b => b.onclick = async () => {
    try {
      const p = studioPrepParams();
      const qs = `impressora=${encodeURIComponent(p.impressora)}&material=${encodeURIComponent(p.material)}&infill=${p.infill_pct}&camada=${p.camada_mm}&suporte=${p.usar_suporte ? 1 : 0}`;
      const d = await api(`/api/estudio/modelos/${b.dataset.stOpen}?${qs}`);
      atualizarPainelEstudio(d.modelo.nome, d.analise, d.stl_base64);
      document.getElementById("stSaveCat").value = d.modelo.categoria || "Personalizado";
      toast(`Modelo '${d.modelo.nome}' carregado no visualizador 3D!`);
    } catch (e) { toast(e.message); }
  });

  body.querySelectorAll("[data-st-del]").forEach(b => b.onclick = async () => {
    if (!confirm("Excluir este modelo da biblioteca?")) return;
    try {
      const d = await api(`/api/estudio/modelos/${b.dataset.stDel}`, { method: "DELETE" });
      renderBibliotecaEstudio(d.modelos);
      toast("Modelo removido da biblioteca.");
    } catch (e) { toast(e.message); }
  });
}

async function carregarEstudio3D() {
  initStudioCanvasEvents();
  let meta = { mesas: {}, modelos: [], fatiadores: [], blender: null, bpy_presets: [] };
  try {
    meta = await api("/api/estudio/meta");
  } catch (_) {
    // Modo GitHub Web sem servidor PC conectado
    meta = {
      mesas: { anycubic_kobra_x: { nome: "Anycubic Kobra X", x: 250, y: 250, z: 250 }, creality_ender_3: { nome: "Creality Ender 3", x: 220, y: 220, z: 250 } },
      modelos: [], fatiadores: [], blender: { instalado: false }, bpy_presets: [],
    };
  }
  STUDIO.mesas = meta.mesas || {};
  renderBibliotecaEstudio(meta.modelos || []);
  if (window.P3D_BLENDER) {
    P3D_BLENDER.atualizarBadgeBlender(meta.blender);
    if (meta.bpy_presets && meta.bpy_presets.length) P3D_BLENDER.popularPresetsBpy(meta.bpy_presets);
  }

  // Preenche lista real de fatiadores detectados no servidor Windows
  const fats = meta.fatiadores || [];
  const instalados = fats.filter(f => f.instalado);
  const fSel = document.getElementById("stFatiadorSel");
  const fBtn = document.getElementById("btnStAbrirFatiador");
  const fInfo = document.getElementById("stFatiadorInfo");
  if (instalados.length) {
    fSel.innerHTML = instalados.map(f => `<option value="${esc(f.id)}">${esc(f.nome)}</option>`).join("");
    fBtn.disabled = false;
    fInfo.textContent = `${instalados.length} fatiador(es) detectado(s) no servidor.`;
  } else {
    fSel.innerHTML = `<option value="">Nenhum fatiador detectado automaticamente</option>`;
    fBtn.disabled = true;
    fInfo.textContent = "Nenhum fatiador (OrcaSlicer, Bambu Studio, Anycubic Slicer, Creality Print, PrusaSlicer ou Cura) foi encontrado nas pastas padrão. Use a aba Conversor para baixar o .STL.";
  }

  // Na 1ª abertura sem modelo carregado, gera automaticamente um exemplo paramétrico real para o usuário visualizar o 3D pronto
  if (!STUDIO.iniciado && !STUDIO.stlBase64) {
    STUDIO.iniciado = true;
    await gerarPecaEstudio(false);
  } else {
    renderCanvas3D();
  }
}

async function gerarPecaEstudio(avisar = true) {
  const prep = studioPrepParams();
  const tipo = document.getElementById("stGenTipo").value;
  try {
    const d = await api("/api/estudio/gerar", {
      method: "POST",
      body: Object.assign({
        tipo,
        largura_mm: Number(document.getElementById("stGenW").value) || 100,
        profundidade_mm: Number(document.getElementById("stGenD").value) || 80,
        altura_mm: Number(document.getElementById("stGenH").value) || 55,
        parede_mm: Number(document.getElementById("stGenWall").value) || 3,
        divisoes: Number(document.getElementById("stGenDiv").value) || 2,
        lados: Number(document.getElementById("stGenDiv").value) || 8,
      }, prep),
    });
    atualizarPainelEstudio(d.nome, d.analise, d.stl_base64);
    if (avisar) toast(`Peça '${d.nome}' gerada (${d.analise.triangulos} triângulos)!`);
  } catch (e) { toast(e.message); }
}

document.querySelectorAll("[data-st-tab]").forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll("[data-st-tab]").forEach(b => b.classList.toggle("active", b === btn));
    document.querySelectorAll(".subpanel").forEach(p => p.classList.toggle("active", p.id === `stPanel-${btn.dataset.stTab}`));
  };
});

document.getElementById("btnStWireframe").onclick = () => {
  STUDIO.wireframe = !STUDIO.wireframe;
  document.getElementById("btnStWireframe").classList.toggle("primary", STUDIO.wireframe);
  renderCanvas3D();
};
document.getElementById("btnStResetCam").onclick = () => {
  STUDIO.yaw = 0.65; STUDIO.pitch = 0.48; STUDIO.zoom = 1.0;
  renderCanvas3D();
};

document.getElementById("stFileInput").addEventListener("change", (e) => {
  const file = e.target.files && e.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const bytes = new Uint8Array(reader.result);
      let bin = "";
      for (let i = 0; i < bytes.length; i += 0x8000) {
        bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
      }
      const b64 = btoa(bin);
      const d = await api("/api/estudio/upload", {
        method: "POST",
        body: Object.assign({ nome_arquivo: file.name, conteudo_base64: b64 }, studioPrepParams()),
      });
      atualizarPainelEstudio(file.name.replace(/\.(stl|obj)$/i, ""), d.analise, d.stl_base64);
      toast(`Arquivo '${file.name}' carregado (${d.analise.triangulos} triângulos)!`);
    } catch (ex) { toast(ex.message); }
    e.target.value = "";
  };
  reader.readAsArrayBuffer(file);
});

document.getElementById("btnStGerar").onclick = () => gerarPecaEstudio(true);

document.querySelectorAll("[data-st-rot]").forEach(btn => {
  btn.onclick = () => {
    const map = { x: "stEdRx", y: "stEdRy", z: "stEdRz" };
    const el = document.getElementById(map[btn.dataset.stRot]);
    el.value = (Number(el.value || 0) + 90) % 360;
  };
});

async function aplicarTransformacaoEstudio(somenteRecalcular = false) {
  if (!STUDIO.stlBase64) { toast("Carregue ou gere uma peça 3D primeiro."); return; }
  const body = Object.assign({
    stl_base64: STUDIO.stlBase64,
    escala_x: somenteRecalcular ? 1.0 : (Number(document.getElementById("stEdSx").value) || 100) / 100,
    escala_y: somenteRecalcular ? 1.0 : (Number(document.getElementById("stEdSy").value) || 100) / 100,
    escala_z: somenteRecalcular ? 1.0 : (Number(document.getElementById("stEdSz").value) || 100) / 100,
    rot_x_deg: somenteRecalcular ? 0 : (Number(document.getElementById("stEdRx").value) || 0),
    rot_y_deg: somenteRecalcular ? 0 : (Number(document.getElementById("stEdRy").value) || 0),
    rot_z_deg: somenteRecalcular ? 0 : (Number(document.getElementById("stEdRz").value) || 0),
    espelhar_x: somenteRecalcular ? false : document.getElementById("stEdMirror").checked,
    centralizar_mesa: true,
  }, studioPrepParams());
  try {
    const d = await api("/api/estudio/transformar", { method: "POST", body });
    atualizarPainelEstudio(STUDIO.nome, d.analise, d.stl_base64);
    if (!somenteRecalcular) {
      document.getElementById("stEdSx").value = "100";
      document.getElementById("stEdSy").value = "100";
      document.getElementById("stEdSz").value = "100";
      document.getElementById("stEdRx").value = "0";
      document.getElementById("stEdRy").value = "0";
      document.getElementById("stEdRz").value = "0";
      document.getElementById("stEdMirror").checked = false;
      toast("Transformação aplicada à malha 3D!");
    } else {
      toast("Preparação de impressão recalculada!");
    }
  } catch (e) { toast(e.message); }
}

document.getElementById("btnStAplicarEdit").onclick = () => aplicarTransformacaoEstudio(false);
document.getElementById("btnStRecalcPrep").onclick = () => aplicarTransformacaoEstudio(true);
document.getElementById("btnStAbrirFatiador").onclick = async () => {
  if (!STUDIO.stlBase64) { toast("Carregue ou gere uma peça primeiro."); return; }
  const fid = document.getElementById("stFatiadorSel").value;
  if (!fid) { toast("Nenhum fatiador instalado selecionado."); return; }
  try {
    const r = await api("/api/estudio/abrir-fatiador", {
      method: "POST",
      body: { fatiador_id: fid, stl_base64: STUDIO.stlBase64, nome: STUDIO.nome },
    });
    toast(`Peça enviada para ${r.fatiador}!`);
  } catch (e) { toast(e.message); }
};

document.getElementById("btnStConverter").onclick = async () => {
  if (!STUDIO.stlBase64) { toast("Carregue ou gere uma peça primeiro."); return; }
  const fmt = document.getElementById("stConvFmt").value;
  try {
    const d = await api("/api/estudio/converter", {
      method: "POST",
      body: { stl_base64: STUDIO.stlBase64, nome: STUDIO.nome, formato_destino: fmt },
    });
    const bin = atob(d.conteudo_base64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    const blob = new Blob([arr], { type: "application/octet-stream" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = d.nome_arquivo;
    a.click();
    URL.revokeObjectURL(a.href);
    document.getElementById("stConvOut").textContent = `✅ Convertido e baixado: ${d.nome_arquivo} (${(d.tamanho_bytes / 1024).toFixed(1)} KB)`;
    toast(`Arquivo ${d.nome_arquivo} convertido!`);
  } catch (e) { toast(e.message); }
};

document.getElementById("btnStSalvarLib").onclick = async () => {
  if (!STUDIO.stlBase64) { toast("Carregue ou gere uma peça primeiro."); return; }
  try {
    const d = await api("/api/estudio/salvar", {
      method: "POST",
      body: Object.assign({
        stl_base64: STUDIO.stlBase64,
        nome: document.getElementById("stSaveNome").value.trim() || STUDIO.nome || "Modelo 3D",
        categoria: document.getElementById("stSaveCat").value.trim() || "Personalizado",
      }, studioPrepParams()),
    });
    renderBibliotecaEstudio(d.modelos);
    toast(`Modelo '${d.modelo.nome}' salvo na Biblioteca 3D!`);
  } catch (e) { toast(e.message); }
};

document.getElementById("btnStRefreshLib").onclick = () => carregarEstudio3D();

document.getElementById("btnStEnviarCalc").onclick = async () => {
  if (!STUDIO.analise) { toast("Carregue ou gere uma peça primeiro."); return; }
  const a = STUDIO.analise;
  document.getElementById("cNome").value = STUDIO.nome || "Peça 3D";
  document.getElementById("cCategoria").value = document.getElementById("stSaveCat").value.trim() || "Personalizado";
  document.getElementById("cPeso").value = a.peso_estimado_g;
  document.getElementById("cTempo").value = a.tempo_estimado_h;
  APP.calcImp = a.impressora || "anycubic_kobra_x";
  await carregarView("calculadora");
  if (APP.lastPrec && APP.lastPrec.atual && APP.lastPrec.atual.viavel) {
    document.getElementById("cPrecoVenda").value = APP.lastPrec.atual.preco_comercial.toFixed(2);
    await executarCalculo();
  }
  toast(`Dados de '${STUDIO.nome}' (${a.peso_estimado_g}g • ${a.tempo_estimado_h}h) enviados para a Calculadora 3D!`);
};

document.getElementById("btnStAnalisarIa").onclick = async () => {
  if (!STUDIO.analise) { toast("Carregue ou gere uma peça primeiro."); return; }
  const btn = document.getElementById("btnStAnalisarIa");
  const box = document.getElementById("stIaResp");
  btn.disabled = true; btn.textContent = "Analisando peça...";
  try {
    const d = await api("/api/estudio/analisar-ia", {
      method: "POST",
      body: Object.assign({
        nome: STUDIO.nome,
        analise: STUDIO.analise,
        pergunta: document.getElementById("stIaPergunta").value,
      }, studioPrepParams()),
    });
    box.textContent = d.resposta;
    box.classList.remove("hidden");
  } catch (e) { toast(e.message); }
  finally { btn.disabled = false; btn.textContent = "Analisar Peça com Ollama"; }
};
