"use strict";
/* ==========================================================================
   Plataforma 3D Inteligente — Motor Offline-First (IndexedDB + Fila Sync)
   - Armazena snapshots reais no dispositivo (PC ou celular) via IndexedDB.
   - Em queda de energia ou PC servidor desligado, grava novos produtos, vendas
     e aprendizados na fila persistente local (outbox) com ID único idempotente.
   - Assim que o computador servidor religa, transfere automaticamente tudo
     para o banco SQLite via POST /api/sync/lote (zero duplicação).
   ========================================================================== */

(function (global) {
  const DB_NAME = "Plataforma3DOfflineDB";
  const DB_VER = 1;
  const STORE_SNAP = "snapshots";
  const STORE_OUTBOX = "outbox";

  const LS_SERVER = "p3d_server_url";
  const LS_TOKEN = "p3d_session_token";
  const LS_CSRF = "p3d_csrf_token";
  const LS_USER = "p3d_cached_me";

  let _dbPromise = null;
  let _syncing = false;
  let _serverOnline = true;
  let _listeners = [];

  function isGitHubPages() {
    return location.hostname.endsWith(".github.io");
  }

  function getServerUrl() {
    try {
      const qs = new URLSearchParams(location.search);
      const fromQs = (qs.get("servidor") || qs.get("server") || "").trim().replace(/\/+$/, "");
      if (fromQs && /^https?:\/\//i.test(fromQs)) {
        localStorage.setItem(LS_SERVER, fromQs);
        return fromQs;
      }
      const saved = (localStorage.getItem(LS_SERVER) || "").trim().replace(/\/+$/, "");
      if (saved) return saved;
    } catch (_) {}
    return isGitHubPages() ? "" : "";
  }

  function setServerUrl(url) {
    const clean = String(url || "").trim().replace(/\/+$/, "");
    try {
      if (clean) localStorage.setItem(LS_SERVER, clean);
      else localStorage.removeItem(LS_SERVER);
    } catch (_) {}
    emitStatus();
    return clean;
  }

  function getSessionToken() {
    try { return localStorage.getItem(LS_TOKEN) || ""; } catch (_) { return ""; }
  }
  function setSessionAuth(sessionToken, csrfToken, mePayload) {
    try {
      if (sessionToken) localStorage.setItem(LS_TOKEN, sessionToken);
      if (csrfToken) localStorage.setItem(LS_CSRF, csrfToken);
      if (mePayload) localStorage.setItem(LS_USER, JSON.stringify(mePayload));
    } catch (_) {}
  }
  function clearSessionAuth() {
    try {
      localStorage.removeItem(LS_TOKEN);
      localStorage.removeItem(LS_CSRF);
      localStorage.removeItem(LS_USER);
    } catch (_) {}
  }
  function getCachedMe() {
    try {
      const raw = localStorage.getItem(LS_USER);
      return raw ? JSON.parse(raw) : null;
    } catch (_) { return null; }
  }
  function getSavedCsrf() {
    try { return localStorage.getItem(LS_CSRF) || ""; } catch (_) { return ""; }
  }

  function openDB() {
    if (_dbPromise) return _dbPromise;
    _dbPromise = new Promise((resolve, reject) => {
      if (!global.indexedDB) {
        reject(new Error("IndexedDB indisponível neste navegador."));
        return;
      }
      const req = indexedDB.open(DB_NAME, DB_VER);
      req.onupgradeneeded = (ev) => {
        const db = ev.target.result;
        if (!db.objectStoreNames.contains(STORE_SNAP)) {
          db.createObjectStore(STORE_SNAP, { keyPath: "key" });
        }
        if (!db.objectStoreNames.contains(STORE_OUTBOX)) {
          db.createObjectStore(STORE_OUTBOX, { keyPath: "client_tx_id" });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    return _dbPromise;
  }

  async function saveSnapshot(key, data) {
    try {
      const db = await openDB();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_SNAP, "readwrite");
        tx.objectStore(STORE_SNAP).put({ key, data, updated_at: new Date().toISOString() });
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
    } catch (_) {}
  }

  async function loadSnapshot(key) {
    try {
      const db = await openDB();
      return await new Promise((resolve) => {
        const tx = db.transaction(STORE_SNAP, "readonly");
        const req = tx.objectStore(STORE_SNAP).get(key);
        req.onsuccess = () => resolve(req.result ? req.result.data : null);
        req.onerror = () => resolve(null);
      });
    } catch (_) { return null; }
  }

  function genTxId() {
    if (global.crypto && global.crypto.randomUUID) return global.crypto.randomUUID();
    return "tx_" + Date.now() + "_" + Math.random().toString(36).slice(2, 10);
  }

  async function enqueueOp(tipo, payload, resumo) {
    const item = {
      client_tx_id: genTxId(),
      tipo,
      payload,
      resumo: resumo || tipo,
      criado_em: new Date().toISOString(),
      tentativas: 0,
      ultimo_erro: "",
    };
    const db = await openDB();
    await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_OUTBOX, "readwrite");
      tx.objectStore(STORE_OUTBOX).put(item);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
    await emitStatus();
    return item;
  }

  async function listOutbox() {
    try {
      const db = await openDB();
      return await new Promise((resolve) => {
        const tx = db.transaction(STORE_OUTBOX, "readonly");
        const req = tx.objectStore(STORE_OUTBOX).getAll();
        req.onsuccess = () => {
          const arr = req.result || [];
          arr.sort((a, b) => String(a.criado_em).localeCompare(String(b.criado_em)));
          resolve(arr);
        };
        req.onerror = () => resolve([]);
      });
    } catch (_) { return []; }
  }

  async function removeOutboxIds(ids) {
    if (!ids || !ids.length) return;
    try {
      const db = await openDB();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE_OUTBOX, "readwrite");
        const st = tx.objectStore(STORE_OUTBOX);
        ids.forEach((id) => st.delete(id));
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
    } catch (_) {}
  }

  function fullUrl(path) {
    const base = getServerUrl();
    if (!base) return path;
    return base + (path.startsWith("/") ? path : "/" + path);
  }

  async function pingServer(timeoutMs = 3500) {
    const base = getServerUrl();
    if (isGitHubPages() && !base) {
      _serverOnline = false;
      await emitStatus();
      return { online: false, motivo: "Endereço do PC servidor não configurado" };
    }
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const resp = await fetch(fullUrl("/api/sync/ping"), {
        method: "GET",
        signal: ctrl.signal,
        cache: "no-store",
      });
      clearTimeout(timer);
      if (resp.ok) {
        const data = await resp.json().catch(() => ({}));
        _serverOnline = true;
        await emitStatus();
        return { online: true, ...data };
      }
      _serverOnline = false;
      await emitStatus();
      return { online: false };
    } catch (_) {
      clearTimeout(timer);
      _serverOnline = false;
      await emitStatus();
      return { online: false };
    }
  }

  async function syncNow(csrfToken) {
    if (_syncing) return { ok: false, motivo: "em_andamento" };
    const fila = await listOutbox();
    const ping = await pingServer();
    if (!ping.online) return { ok: false, offline: true, pendentes: fila.length };
    if (!fila.length) return { ok: true, sincronizados: 0, pendentes: 0 };

    _syncing = true;
    await emitStatus();
    try {
      const headers = { "Content-Type": "application/json", "Accept": "application/json" };
      const csrf = csrfToken || getSavedCsrf();
      const tok = getSessionToken();
      if (csrf) headers["X-CSRF-Token"] = csrf;
      if (tok) headers["X-Session-Token"] = tok;

      const resp = await fetch(fullUrl("/api/sync/lote"), {
        method: "POST",
        credentials: isGitHubPages() ? "omit" : "same-origin",
        headers,
        body: JSON.stringify({ operacoes: fila }),
      });
      if (resp.status === 401 || resp.status === 403) {
        return { ok: false, precisa_login: true, pendentes: fila.length };
      }
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        return { ok: false, erro: data.erro || `HTTP ${resp.status}`, pendentes: fila.length };
      }
      const removiveis = (data.resultados || [])
        .filter((r) => r.status === "sincronizado" || r.status === "ja_sincronizado")
        .map((r) => r.client_tx_id);
      await removeOutboxIds(removiveis);
      const rest = await listOutbox();
      return {
        ok: true,
        sincronizados: data.sincronizados || 0,
        duplicados: data.duplicados || 0,
        erros: data.erros || 0,
        pendentes: rest.length,
      };
    } catch (exc) {
      _serverOnline = false;
      return { ok: false, offline: true, erro: String(exc), pendentes: fila.length };
    } finally {
      _syncing = false;
      await emitStatus();
    }
  }

  // Calculadora local offline de emergência (espelho das regras 2026 Shopee/TikTok/ML + Kobra X/Ender 3)
  function calcularOfflineLocal(p) {
    const preco = Number(p.preco || 0);
    const gramas = Number(p.gramas || 0);
    const horas = Number(p.tempo_horas || 0);
    const precoKg = Number(p.preco_kg || 95);
    const watts = p.impressora === "creality_ender_3" ? 125 : 110;
    const tarifa = Number(p.tarifa_base_kwh || 0.95);
    const fil = (gramas / 1000) * precoKg;
    const energia = (watts / 1000) * horas * tarifa;
    const emb = Number(p.embalagem || 0);
    const dep = Number(p.depreciacao || 0);
    const man = Number(p.manutencao || 0);
    const mo = Number(p.mao_de_obra || 0);
    const perdas = Number(p.perdas || 0);
    const impPct = Number(p.imposto_pct || 10);

    let comPct = 20, taxaFixa = 4, freteTiktok = 0, afiPct = 0, faixa = "Offline local";
    if (p.preset === "shopee_2026") {
      if (preco < 80) { comPct = 20; taxaFixa = 4; faixa = "Shopee até R$ 79,99 (offline)"; }
      else if (preco < 100) { comPct = 14; taxaFixa = 16; faixa = "Shopee R$ 80–99,99 (offline)"; }
      else if (preco < 200) { comPct = 14; taxaFixa = 20; faixa = "Shopee R$ 100–199,99 (offline)"; }
      else { comPct = 14; taxaFixa = 26; faixa = "Shopee R$ 200+ (offline)"; }
    } else if (p.preset === "tiktok_shop_2026") {
      comPct = 6; taxaFixa = preco < 79 ? 2 : 0;
      freteTiktok = Math.min(50, preco * 0.06);
      afiPct = Number(p.tiktok_afiliado_pct || 0);
      faixa = "TikTok Shop 2026 (offline)";
    } else if (p.preset === "ml_classico_2026") {
      comPct = 14; taxaFixa = preco < 79 ? 6 : 0; faixa = "ML Clássico (offline)";
    } else if (p.preset === "ml_premium_2026") {
      comPct = 19; taxaFixa = preco < 79 ? 6 : 0; faixa = "ML Sem Juros (offline)";
    } else {
      comPct = 0; taxaFixa = 0; faixa = "Venda Direta Pix (offline)";
    }

    const vCom = preco * (comPct / 100);
    const vAfi = preco * (afiPct / 100);
    const vImp = preco * (impPct / 100);
    const taxasMkt = taxaFixa + vCom + freteTiktok + vAfi;
    const custosBase = fil + energia + emb + dep + man + mo + perdas;
    const custos = custosBase + taxasMkt + vImp;
    const lucro = preco - custos;
    const margem = preco > 0 ? (lucro / preco) * 100 : 0;
    const qtd = Math.max(1, Number(p.quantidade || 1));

    const alvoM = Number(p.margem_desejada_pct || 30) / 100;
    const denom = 1 - (comPct + impPct + afiPct + (p.preset === "tiktok_shop_2026" ? 6 : 0)) / 100 - alvoM;
    const sug = denom > 0.05 ? (custosBase + taxaFixa) / denom : 0;
    const sugCom = sug > 0 ? Math.floor(sug) + 0.9 : 0;

    return {
      resultado: {
        preco, peso_g: gramas, custo_filamento: fil, energia, tarifa_efetiva_kwh: tarifa,
        embalagem: emb, depreciacao: dep, manutencao: man, mao_de_obra: mo, perdas,
        taxa_fixa: taxaFixa, comissao_pct: comPct, valor_frete_tiktok: freteTiktok,
        valor_afiliado: vAfi, taxas_marketplace_total: taxasMkt, imposto_pct: impPct,
        valor_imposto: vImp, custos, lucro_unitario: lucro, margem_pct: margem,
        rentabilidade_hora: horas > 0 ? lucro / horas : 0,
        roi_pct: custosBase > 0 ? (lucro / custosBase) * 100 : 0,
        lucro_mensal: lucro * qtd,
        preco_equilibrio: denom + alvoM > 0.05 ? (custosBase + taxaFixa) / (denom + alvoM) : null,
        faixa_aplicada: faixa,
      },
      precificacao: {
        atual: { viavel: sug > 0, preco_sugerido: sug, preco_comercial: sugCom, motivo: sug > 0 ? "" : "Margem alvo inviável" },
      },
    };
  }

  function onStatusChange(fn) {
    _listeners.push(fn);
  }

  async function emitStatus() {
    const fila = await listOutbox();
    const st = {
      online: _serverOnline,
      syncing: _syncing,
      pendentes: fila.length,
      serverUrl: getServerUrl(),
      isGitHubPages: isGitHubPages(),
    };
    _listeners.forEach((fn) => { try { fn(st); } catch (_) {} });
    return st;
  }

  function setOnlineFlag(val) {
    if (_serverOnline !== Boolean(val)) {
      _serverOnline = Boolean(val);
      emitStatus();
    }
  }

  // Registra Service Worker para manter o aplicativo disponível offline no PC/celular
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    });
  }

  global.P3D_SYNC = {
    isGitHubPages,
    getServerUrl,
    setServerUrl,
    getSessionToken,
    setSessionAuth,
    clearSessionAuth,
    getCachedMe,
    getSavedCsrf,
    fullUrl,
    saveSnapshot,
    loadSnapshot,
    enqueueOp,
    listOutbox,
    pingServer,
    syncNow,
    calcularOfflineLocal,
    onStatusChange,
    emitStatus,
    setOnlineFlag,
  };
})(window);
