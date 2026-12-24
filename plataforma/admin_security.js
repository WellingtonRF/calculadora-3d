"use strict";

/* =========================================================================
 * MÓDULO DE SEGURANÇA AVANÇADA, SUPERADMIN, AUDITORIA, 2FA E LGPD (v3.6.0)
 * ========================================================================= */
(function () {
  let _cacheUsuarios = [];
  let _modulosDisponiveis = [];
  let _permsAdminDelegaveis = [];
  let _editandoUserId = null;

  function badgeStatus(st) {
    const s = String(st || "ativo").toLowerCase();
    if (s === "ativo") return `<span class="pill ok">Ativo</span>`;
    if (s === "suspenso") return `<span class="pill warn">Suspenso</span>`;
    if (s === "bloqueado") return `<span class="pill err">Bloqueado</span>`;
    return `<span class="pill err">${esc(s)}</span>`;
  }

  function badgePapel(p) {
    const up = String(p || "").toUpperCase();
    if (up === "SUPERADMINISTRADOR") return `<span class="pill ok">👑 SUPERADMINISTRADOR</span>`;
    if (up === "ADMINISTRADOR") return `<span class="pill blue">🛡️ ADMINISTRADOR</span>`;
    return `<span class="pill">${esc(up)}</span>`;
  }

  /* ==================== 1. CENTRAL DE ADMINISTRAÇÃO ==================== */
  async function carregarCentralAdmin() {
    try {
      const [central, prod] = await Promise.all([
        api("/api/admin/central"),
        api("/api/admin/producao"),
      ]);
      const ind = central.indicadores || {};
      const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };

      setTxt("admTotalUsers", `${ind.total_usuarios || 0}`);
      setTxt("admUsersSub", `${ind.usuarios_ativos || 0} ativos • ${ind.usuarios_bloqueados || 0} bloq./susp.`);
      setTxt("admConectados", `${ind.usuarios_conectados || 0}`);
      setTxt("admSessoesSub", `${ind.sessoes_ativas || 0} sessão(ões) ativa(s)`);
      setTxt("admProducaoTotal", `${ind.pecas_modeladas || 0}`);
      setTxt("admProducaoSub", `${ind.projetos_em_andamento || 0} em andamento • ${ind.arquivos_3mf_gerados || 0} 3MF • ${ind.conversoes_realizadas || 0} conv.`);
      setTxt("admAlertasSeg", `${ind.alertas_seguranca || 0}`);
      setTxt("admRecursosSub", `${ind.armazenamento_total_mb || 0} MB usados • ${ind.cpu_cores || 1} vCPU • ${ind.atividades_ia || 0} tarefas IA`);

      // Popula filtro de usuários na produção
      const selU = document.getElementById("admProdUser");
      if (selU) {
        const prev = selU.value;
        selU.innerHTML = `<option value="">Todos os usuários</option>` + (prod.usuarios || []).map(
          u => `<option value="${u.id}">${esc(u.nome_completo)} (@${esc(u.username)})</option>`
        ).join("");
        selU.value = prev;
      }

      // Sessões ativas (com encerramento remoto)
      const sBody = document.getElementById("admSessoesBody");
      if (sBody) {
        const sessoes = central.sessoes || [];
        sBody.innerHTML = sessoes.length ? sessoes.map(s => `
          <tr>
            <td><strong>${esc(s.nome_completo)}</strong> <span class="muted">(@${esc(s.username)})</span></td>
            <td>${badgePapel(s.papel)}</td>
            <td><code>${esc(s.ip || "-")}</code></td>
            <td class="muted" style="font-size:0.76rem;">${esc(s.criado_em)} → ${esc(s.expira_em)}</td>
            <td><button type="button" class="btn sm danger" data-kill-sess="${s.id}">Encerrar Sessão</button></td>
          </tr>`).join("") : `<tr><td colspan="5" class="muted">Nenhuma sessão ativa no momento.</td></tr>`;

        sBody.querySelectorAll("[data-kill-sess]").forEach(btn => {
          btn.onclick = async () => {
            if (!confirm("Encerrar esta sessão remotamente?")) return;
            try {
              await api(`/api/admin/sessoes/${btn.dataset.killSess}`, { method: "DELETE" });
              toast("Sessão encerrada remotamente.");
              carregarCentralAdmin();
            } catch (e) { toast(e.message); }
          };
        });
      }

      // Resumo por usuário com botão de inspeção individual
      const uBody = document.getElementById("admUsersResumoBody");
      if (uBody) {
        uBody.innerHTML = (central.usuarios || []).map(u => `
          <tr>
            <td><strong>@${esc(u.username)}</strong><div class="muted" style="font-size:0.75rem;">${esc(u.nome_completo)}</div></td>
            <td>${badgePapel(u.papel)}</td>
            <td>${badgeStatus(u.status_conta)} ${u.totp_ativo ? '<span class="pill ok" title="2FA TOTP ativo">2FA</span>' : ''}</td>
            <td class="muted" style="font-size:0.77rem;">${esc(u.ultimo_login || "Nunca")}</td>
            <td><button type="button" class="btn sm primary" data-inspect-user="${u.id}">Inspecionar Produção</button></td>
          </tr>`).join("");
        uBody.querySelectorAll("[data-inspect-user]").forEach(btn => {
          btn.onclick = () => inspecionarUsuarioAdmin(Number(btn.dataset.inspectUser));
        });
      }

      renderTabelaProducao(prod.eventos || []);

      // Alertas de segurança recentes
      const alBody = document.getElementById("admAlertasBody");
      if (alBody) {
        const als = central.alertas_seguranca_lista || [];
        alBody.innerHTML = als.length ? als.map(a => `
          <tr>
            <td class="muted" style="font-size:0.76rem;">${esc(a.criado_em)}</td>
            <td><strong>${esc(a.username)}</strong></td>
            <td><span class="pill err">${esc(a.acao)}</span></td>
            <td><code>${esc(a.recurso)}</code></td>
            <td class="muted" style="font-size:0.77rem;">${esc(a.detalhes)}</td>
          </tr>`).join("") : `<tr><td colspan="5" class="muted">Nenhum alerta de acesso negado registrado.</td></tr>`;
      }
    } catch (e) {
      toast(e.message);
    }
  }

  function renderTabelaProducao(eventos) {
    const pBody = document.getElementById("admProdBody");
    if (!pBody) return;
    pBody.innerHTML = eventos.length ? eventos.map(ev => `
      <tr>
        <td class="muted" style="font-size:0.76rem;">${esc(ev.criado_em)}</td>
        <td><strong>@${esc(ev.username)}</strong></td>
        <td><span class="pill blue">${esc(ev.categoria)}</span></td>
        <td>${esc(ev.tipo_operacao)}</td>
        <td>${esc(ev.titulo)}<div class="muted" style="font-size:0.74rem;">${esc(ev.detalhes || "")}</div></td>
        <td><span class="pill ok">${esc(ev.status)}</span></td>
      </tr>`).join("") : `<tr><td colspan="6" class="muted">Nenhum evento de produção encontrado com os filtros aplicados.</td></tr>`;
  }

  async function filtrarProducaoAdmin() {
    const uid = document.getElementById("admProdUser")?.value || "";
    const cat = document.getElementById("admProdCat")?.value || "";
    const tipo = document.getElementById("admProdTipo")?.value || "";
    const dIni = document.getElementById("admProdIni")?.value || "";
    const dFim = document.getElementById("admProdFim")?.value || "";
    const q = new URLSearchParams();
    if (uid) q.set("usuario_id", uid);
    if (cat) q.set("categoria", cat);
    if (tipo) q.set("tipo_operacao", tipo);
    if (dIni) q.set("data_inicio", dIni);
    if (dFim) q.set("data_fim", dFim);
    try {
      const d = await api(`/api/admin/producao?${q.toString()}`);
      renderTabelaProducao(d.eventos || []);
    } catch (e) { toast(e.message); }
  }

  async function inspecionarUsuarioAdmin(uid) {
    const card = document.getElementById("admUserDetailCard");
    const box = document.getElementById("admUserDetailBody");
    if (!card || !box) return;
    card.classList.remove("hidden");
    box.innerHTML = `<div class="muted">Carregando visão individual do usuário...</div>`;
    try {
      const d = await api(`/api/admin/usuarios/${uid}/detalhes`);
      const u = d.usuario;
      const lim = u.limites || {};
      box.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:10px;">
          <div>
            <strong>${esc(u.nome_completo)}</strong> (@${esc(u.username)} • ${esc(u.email)}) ${badgePapel(u.papel)} ${badgeStatus(u.status_conta)}
            <div class="muted" style="font-size:0.8rem; margin-top:4px;">
              Armazenamento: <strong>${d.armazenamento_usado_mb} MB</strong> / ${lim.max_armazenamento_mb || 256} MB •
              Tarefas hoje: <strong>${d.tarefas_hoje}</strong> / ${lim.max_tarefas_dia || 30} •
              Sessões ativas: <strong>${(d.sessoes_ativas || []).length}</strong> •
              2FA: <strong>${u.totp_ativo ? "Ativo ✅" : "Inativo"}</strong>
            </div>
          </div>
          <button type="button" class="btn sm" id="btnFecharDetUser">Fechar</button>
        </div>
        <div class="grid-2">
          <div>
            <h3 style="margin:0 0 6px; font-size:0.9rem;">Modelos 3D (${(d.modelos_3d || []).length})</h3>
            ${(d.modelos_3d || []).length ? d.modelos_3d.map(m => `
              <div style="display:flex; justify-content:space-between; align-items:center; padding:5px 0; border-bottom:1px solid var(--border); font-size:0.82rem;">
                <span><strong>${esc(m.nome)}</strong> (${m.dim_x_mm}×${m.dim_y_mm}×${m.dim_z_mm} mm)</span>
                <a class="btn sm" href="/api/estudio/modelos/${m.id}/download?formato=stl_bin">STL</a>
              </div>`).join("") : `<div class="muted" style="font-size:0.8rem;">Nenhum modelo 3D.</div>`}
          </div>
          <div>
            <h3 style="margin:0 0 6px; font-size:0.9rem;">Projetos IA 3D por Imagens (${(d.projetos_recon3d || []).length})</h3>
            ${(d.projetos_recon3d || []).length ? d.projetos_recon3d.map(p => `
              <div style="display:flex; justify-content:space-between; align-items:center; padding:5px 0; border-bottom:1px solid var(--border); font-size:0.82rem;">
                <span><strong>#${p.id} ${esc(p.nome)}</strong> — <span class="pill blue">${esc(p.status)}</span></span>
                ${p.arquivo_3mf ? `<a class="btn sm success" href="/api/estudio/recon/projetos/${p.id}/download-3mf">3MF</a>` : `<span class="muted">Sem 3MF</span>`}
              </div>`).join("") : `<div class="muted" style="font-size:0.8rem;">Nenhum projeto de reconstrução 3D.</div>`}
          </div>
        </div>
        <div style="margin-top:10px;">
          <h3 style="margin:0 0 6px; font-size:0.9rem;">Produtos (${(d.produtos || []).length}) &amp; Vendas (${(d.vendas || []).length})</h3>
          <div class="muted" style="font-size:0.8rem;">
            ${(d.produtos || []).slice(0, 6).map(p => `${esc(p.nome)} (${BRL(p.preco_venda)})`).join(" • ") || "Sem produtos cadastrados."}
          </div>
        </div>
      `;
      document.getElementById("btnFecharDetUser").onclick = () => card.classList.add("hidden");
      card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (e) {
      box.innerHTML = `<div class="muted">Erro: ${esc(e.message)}</div>`;
    }
  }

  /* ==================== 2. CENTRAL DE AUDITORIA E SEGURANÇA ==================== */
  async function carregarAuditoriaSeguranca() {
    const user = document.getElementById("audFilterUser")?.value.trim() || "";
    const acao = document.getElementById("audFilterAcao")?.value.trim() || "";
    const res = document.getElementById("audFilterRes")?.value || "";
    const susp = document.getElementById("audOnlySuspeitos")?.checked ? "1" : "0";
    const q = new URLSearchParams();
    if (user) q.set("username", user);
    if (acao) q.set("acao", acao);
    if (res) q.set("resultado", res);

    try {
      const [aud, acc] = await Promise.all([
        api(`/api/auditoria?${q.toString()}`),
        api(`/api/seguranca/acessos?suspeitos=${susp}`),
      ]);

      const aBody = document.getElementById("secAuditBody");
      if (aBody) {
        const logs = aud.logs || [];
        aBody.innerHTML = logs.length ? logs.map(l => `
          <tr>
            <td class="muted" style="font-size:0.76rem;">${esc(l.criado_em)}</td>
            <td><strong>${esc(l.username)}</strong></td>
            <td>${esc(l.acao)}</td>
            <td><code>${esc(l.recurso)}</code></td>
            <td><span class="pill ${l.resultado === "negado" ? "err" : "ok"}">${esc(l.resultado || "ok")}</span></td>
            <td class="muted">${esc(l.ip)}</td>
            <td class="muted" style="font-size:0.77rem;">${esc(l.detalhes)}</td>
          </tr>`).join("") : `<tr><td colspan="7" class="muted">Nenhum log encontrado.</td></tr>`;
      }

      const hBody = document.getElementById("secAcessosBody");
      if (hBody) {
        const acessos = acc.acessos || [];
        hBody.innerHTML = acessos.length ? acessos.map(a => `
          <tr>
            <td class="muted" style="font-size:0.76rem;">${esc(a.criado_em)}</td>
            <td><strong>${esc(a.username)}</strong></td>
            <td>${esc(a.evento)}</td>
            <td><code>${esc(a.ip)}</code></td>
            <td><span class="pill ${a.resultado === "ok" ? "ok" : "err"}">${esc(a.resultado)}</span> ${a.suspeito ? '<span class="pill warn">⚠️ Suspeito</span>' : ''}</td>
            <td class="muted" style="font-size:0.76rem;">${esc(a.detalhes)}</td>
          </tr>`).join("") : `<tr><td colspan="6" class="muted">Nenhum acesso registrado.</td></tr>`;
      }
    } catch (e) { toast(e.message); }
  }

  /* ==================== 3. PRIVACIDADE, 2FA, COMPARTILHAMENTO & LIXEIRA ==================== */
  async function carregarPrivacidadeLGPD() {
    try {
      const [pol, comps, lix] = await Promise.all([
        api("/api/lgpd/politica"),
        api("/api/compartilhamentos"),
        api("/api/lixeira"),
      ]);

      // Status 2FA
      const st2fa = document.getElementById("priv2faStatus");
      const ativo2fa = !!(APP.user && APP.user.totp_ativo);
      if (st2fa) {
        st2fa.innerHTML = ativo2fa
          ? `<span class="pill ok">✅ 2FA TOTP ATIVO nesta conta</span>`
          : `<span class="pill warn">⚠️ 2FA não ativado (recomendado especialmente para o SUPERADMINISTRADOR)</span>`;
      }
      document.getElementById("btnDesativar2fa")?.classList.toggle("hidden", !ativo2fa);
      document.getElementById("btnIniciar2fa")?.classList.toggle("hidden", ativo2fa);

      // Política LGPD
      const pBox = document.getElementById("lgpdPoliticaBox");
      if (pBox) {
        pBox.innerHTML = `
          <div><strong>${esc(pol.lei)}</strong></div>
          <p style="margin:6px 0;"><strong>Finalidade:</strong> ${esc(pol.finalidade)}</p>
          <p style="margin:6px 0;"><strong>Transparência sobre monitoramento:</strong> ${esc(pol.transparencia_monitoramento)}</p>
          <p style="margin:6px 0;"><strong>Retenção de logs:</strong> ${pol.retencao_logs_dias} dias • <strong>Ciência registrada:</strong> ${pol.aceito_em ? esc(pol.aceito_em) : "Ainda não confirmada"}</p>
        `;
      }

      // Compartilhamentos
      const cBody = document.getElementById("privCompBody");
      if (cBody) {
        const list = comps.compartilhamentos || [];
        cBody.innerHTML = list.length ? list.map(c => `
          <tr>
            <td><span class="pill blue">${esc(c.recurso_tipo)} #${c.recurso_id}</span></td>
            <td>@${esc(c.proprietario_username)} → <strong>@${esc(c.destinatario_username)}</strong></td>
            <td>${esc(c.permissao)}</td>
            <td class="muted" style="font-size:0.76rem;">${esc(c.criado_em)}</td>
            <td><button type="button" class="btn sm danger" data-rev-comp="${c.id}">Revogar</button></td>
          </tr>`).join("") : `<tr><td colspan="5" class="muted">Nenhum item compartilhado. Todos os seus projetos são 100% privados por padrão.</td></tr>`;
        cBody.querySelectorAll("[data-rev-comp]").forEach(btn => {
          btn.onclick = async () => {
            try {
              await api(`/api/compartilhamentos/${btn.dataset.revComp}`, { method: "DELETE" });
              toast("Compartilhamento revogado.");
              carregarPrivacidadeLGPD();
            } catch (e) { toast(e.message); }
          };
        });
      }

      // Lixeira (exclusão reversível)
      const lBody = document.getElementById("privLixeiraBody");
      if (lBody) {
        const itens = [];
        (lix.produtos || []).forEach(p => itens.push({ tipo: "produto", id: p.id, nome: p.nome, dt: p.excluido_em }));
        (lix.modelos_3d || []).forEach(m => itens.push({ tipo: "modelo_3d", id: m.id, nome: m.nome, dt: m.excluido_em }));
        (lix.recon3d || []).forEach(r => itens.push({ tipo: "recon3d", id: r.id, nome: r.nome, dt: r.excluido_em }));
        lBody.innerHTML = itens.length ? itens.map(it => `
          <tr>
            <td><span class="pill">${esc(it.tipo)}</span></td>
            <td><strong>${esc(it.nome)}</strong> (#${it.id})</td>
            <td class="muted" style="font-size:0.76rem;">${esc(it.dt)}</td>
            <td><button type="button" class="btn sm success" data-rest-tipo="${it.tipo}" data-rest-id="${it.id}">Restaurar</button></td>
          </tr>`).join("") : `<tr><td colspan="4" class="muted">Lixeira vazia.</td></tr>`;
        lBody.querySelectorAll("[data-rest-id]").forEach(btn => {
          btn.onclick = async () => {
            try {
              await api("/api/lixeira/restaurar", {
                method: "POST",
                body: { recurso_tipo: btn.dataset.restTipo, recurso_id: Number(btn.dataset.restId) },
              });
              toast("Item restaurado da lixeira!");
              carregarPrivacidadeLGPD();
            } catch (e) { toast(e.message); }
          };
        });
      }
    } catch (e) { toast(e.message); }
  }

  /* ==================== 4. GESTÃO AVANÇADA DE USUÁRIOS & PERMISSÕES ==================== */
  async function carregarUsuariosAvancado() {
    const d = await api("/api/usuarios?incluir_excluidos=1");
    _cacheUsuarios = d.usuarios || [];
    _modulosDisponiveis = d.modulos_disponiveis || [];
    _permsAdminDelegaveis = d.perms_admin_delegaveis || [];

    const souSuperadmin = APP.user && APP.user.papel === "SUPERADMINISTRADOR";
    const body = document.getElementById("usersBody");
    if (!body) return;

    body.innerHTML = _cacheUsuarios.map(u => {
      const ehSa = u.papel === "SUPERADMINISTRADOR";
      const acoes = ehSa
        ? `<span class="muted" style="font-size:0.76rem;">Conta protegida do proprietário</span>`
        : `
          ${souSuperadmin ? `<button type="button" class="btn sm primary" data-u-perms="${u.id}">Permissões &amp; Cotas</button>` : ""}
          <button type="button" class="btn sm" data-reset-pw="${u.id}" data-uname="${esc(u.username)}">Redefinir senha</button>
          ${u.status_conta === "ativo"
            ? `<button type="button" class="btn sm warn" data-u-status="${u.id}" data-st="suspenso">Suspender</button>
               <button type="button" class="btn sm danger" data-u-status="${u.id}" data-st="bloqueado">Bloquear</button>`
            : `<button type="button" class="btn sm success" data-u-status="${u.id}" data-st="ativo">Desbloquear</button>`}
          ${u.status_conta !== "excluido"
            ? `<button type="button" class="btn sm danger" data-u-del="${u.id}" data-uname="${esc(u.username)}">Excluir</button>`
            : ""}
        `;
      return `
        <tr>
          <td><strong>${esc(u.username)}</strong> ${u.totp_ativo ? '<span class="pill ok">2FA</span>' : ''}</td>
          <td>${esc(u.nome_completo)}<div class="muted" style="font-size:0.76rem;">${esc(u.email)}</div></td>
          <td>${badgePapel(u.papel)}</td>
          <td>${badgeStatus(u.status_conta)}</td>
          <td class="muted" style="font-size:0.77rem;">${esc(u.ultimo_login || "Nunca")}</td>
          <td style="display:flex; gap:5px; flex-wrap:wrap;">${acoes}</td>
        </tr>`;
    }).join("");

    body.querySelectorAll("[data-reset-pw]").forEach(b => b.onclick = async () => {
      const nova = prompt(`Digite a nova senha para '${b.dataset.uname}' (mínimo 6 caracteres). A senha anterior nunca pode ser visualizada:`);
      if (!nova) return;
      try {
        await api(`/api/usuarios/${b.dataset.resetPw}`, { method: "PUT", body: { nova_senha: nova, desbloquear: true } });
        toast(`Senha de '${b.dataset.uname}' redefinida e sessões antigas encerradas.`);
      } catch (e) { toast(e.message); }
    });

    body.querySelectorAll("[data-u-status]").forEach(b => b.onclick = async () => {
      const st = b.dataset.st;
      if (st !== "ativo" && !confirm(`Confirmar alteração do status para '${st}'? As sessões ativas serão encerradas imediatamente.`)) return;
      try {
        await api(`/api/usuarios/${b.dataset.uStatus}`, {
          method: "PUT",
          body: { status_conta: st, desbloquear: st === "ativo" },
        });
        toast(`Status atualizado para '${st}'.`);
        carregarUsuariosAvancado();
      } catch (e) { toast(e.message); }
    });

    body.querySelectorAll("[data-u-del]").forEach(b => b.onclick = async () => {
      if (!confirm(`Excluir de forma reversível a conta '${b.dataset.uname}'? Os dados ficam preservados e o acesso é bloqueado.`)) return;
      try {
        await api(`/api/usuarios/${b.dataset.uDel}`, { method: "DELETE" });
        toast(`Conta '${b.dataset.uname}' marcada como excluída (reversível).`);
        carregarUsuariosAvancado();
      } catch (e) { toast(e.message); }
    });

    body.querySelectorAll("[data-u-perms]").forEach(b => b.onclick = () => abrirEditorPermissoes(Number(b.dataset.uPerms)));
  }

  function abrirEditorPermissoes(uid) {
    const u = _cacheUsuarios.find(x => x.id === uid);
    const card = document.getElementById("userPermsEditorCard");
    if (!u || !card) return;
    _editandoUserId = uid;
    card.classList.remove("hidden");
    document.getElementById("uPermTitle").textContent = `Permissões & Cotas de @${u.username} (${u.nome_completo})`;
    document.getElementById("uPermPapel").value = u.papel;
    document.getElementById("uPermMaxMb").value = (u.limites && u.limites.max_armazenamento_mb) || 256;
    document.getElementById("uPermMaxTar").value = (u.limites && u.limites.max_tarefas_dia) || 30;

    const efetivas = new Set(u.permissoes_efetivas || []);
    const box = document.getElementById("uPermModsBox");
    box.innerHTML = _modulosDisponiveis.map(m => {
      const ligado = m.perms.some(p => efetivas.has(p));
      return `<label style="display:flex; align-items:center; gap:6px; font-size:0.84rem; padding:4px 0;">
        <input type="checkbox" data-mod-chk="${esc(m.chave)}" ${ligado ? "checked" : ""} /> ${esc(m.rotulo)}
      </label>`;
    }).join("");

    const admBox = document.getElementById("uPermAdminBox");
    if (admBox) {
      admBox.innerHTML = _permsAdminDelegaveis.map(p => `
        <label style="display:inline-flex; align-items:center; gap:5px; font-size:0.8rem; margin-right:10px;">
          <input type="checkbox" data-adm-chk="${esc(p)}" ${efetivas.has(p) ? "checked" : ""} /> <code>${esc(p)}</code>
        </label>`).join("");
    }
    card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  /* ==================== EVENT LISTENERS ==================== */
  document.addEventListener("DOMContentLoaded", () => {
    const bind = (id, fn) => { const el = document.getElementById(id); if (el) el.onclick = fn; };

    bind("btnRefreshAdmCentral", () => carregarCentralAdmin());
    bind("btnFiltrarProducao", () => filtrarProducaoAdmin());
    bind("btnFiltrarAuditoria", () => carregarAuditoriaSeguranca());
    const chkSusp = document.getElementById("audOnlySuspeitos");
    if (chkSusp) chkSusp.onchange = () => carregarAuditoriaSeguranca();

    // 2FA TOTP Setup
    bind("btnIniciar2fa", async () => {
      try {
        const r = await api("/api/auth/2fa/iniciar", { method: "POST", body: {} });
        const box = document.getElementById("priv2faSetupBox");
        if (box) {
          box.classList.remove("hidden");
          document.getElementById("priv2faSecret").textContent = r.segredo;
          document.getElementById("priv2faUri").textContent = r.otpauth_uri;
          document.getElementById("priv2faRecovery").textContent = (r.codigos_recuperacao || []).join("  |  ");
        }
        toast("Segredo 2FA gerado! Cadastre no app autenticador e confirme o código de 6 dígitos.");
      } catch (e) { toast(e.message); }
    });

    bind("btnConfirmar2fa", async () => {
      const cod = document.getElementById("priv2faCodigo")?.value.trim() || "";
      if (!cod) { toast("Digite o código de 6 dígitos do aplicativo autenticador."); return; }
      try {
        await api("/api/auth/2fa/confirmar", { method: "POST", body: { codigo: cod } });
        if (APP.user) APP.user.totp_ativo = true;
        document.getElementById("priv2faSetupBox")?.classList.add("hidden");
        toast("✅ Autenticação de dois fatores (2FA) ativada com sucesso!");
        carregarPrivacidadeLGPD();
      } catch (e) { toast(e.message); }
    });

    bind("btnDesativar2fa", async () => {
      if (!confirm("Desativar a autenticação de dois fatores (2FA) da sua conta?")) return;
      try {
        await api("/api/auth/2fa/desativar", { method: "POST", body: {} });
        if (APP.user) APP.user.totp_ativo = false;
        toast("2FA desativado.");
        carregarPrivacidadeLGPD();
      } catch (e) { toast(e.message); }
    });

    // LGPD
    bind("btnAceitarLgpd", async () => {
      try {
        await api("/api/lgpd/aceitar", { method: "POST", body: {} });
        toast("Ciência da política LGPD registrada.");
        carregarPrivacidadeLGPD();
      } catch (e) { toast(e.message); }
    });

    bind("btnExportarLgpd", async () => {
      try {
        const d = await api("/api/lgpd/meus-dados");
        const blob = new Blob([JSON.stringify(d, null, 2)], { type: "application/json" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = `meus_dados_lgpd_${(APP.user && APP.user.username) || "usuario"}.json`;
        a.click();
        URL.revokeObjectURL(a.href);
        toast("Cópia dos seus dados LGPD exportada!");
      } catch (e) { toast(e.message); }
    });

    // Compartilhamento
    const compForm = document.getElementById("compartForm");
    if (compForm) {
      compForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await api("/api/compartilhamentos", {
            method: "POST",
            body: {
              recurso_tipo: document.getElementById("compTipo").value,
              recurso_id: Number(document.getElementById("compRecId").value),
              destinatario_username: document.getElementById("compDestUser").value.trim(),
              permissao: document.getElementById("compPerm").value,
            },
          });
          toast("Item compartilhado com sucesso!");
          compForm.reset();
          carregarPrivacidadeLGPD();
        } catch (ex) { toast(ex.message); }
      });
    }

    // Salvar Permissões & Limites
    bind("btnSalvarUserPerms", async () => {
      if (!_editandoUserId) return;
      const perms = {};
      document.querySelectorAll("[data-mod-chk]").forEach(el => {
        perms[el.dataset.modChk] = el.checked;
      });
      document.querySelectorAll("[data-adm-chk]").forEach(el => {
        perms[el.dataset.admChk] = el.checked;
      });
      try {
        await api(`/api/usuarios/${_editandoUserId}`, {
          method: "PUT",
          body: {
            papel: document.getElementById("uPermPapel").value,
            permissoes: perms,
            limites: {
              max_armazenamento_mb: Number(document.getElementById("uPermMaxMb").value) || 256,
              max_tarefas_dia: Number(document.getElementById("uPermMaxTar").value) || 30,
            },
          },
        });
        toast("Permissões e limites atualizados no servidor!");
        document.getElementById("userPermsEditorCard")?.classList.add("hidden");
        carregarUsuariosAvancado();
      } catch (e) { toast(e.message); }
    });
    bind("btnFecharUserPerms", () => document.getElementById("userPermsEditorCard")?.classList.add("hidden"));

    // Backup completo ZIP
    bind("btnCriarBackupZip", async () => {
      try {
        toast("Gerando backup completo ZIP (banco + modelos 3D + projetos)...");
        const r = await api("/api/backups/completo-zip", { method: "POST", body: {} });
        toast(`✅ Backup ZIP criado: ${r.backup.arquivo} (${r.backup.arquivos_incluidos} arquivo(s))`);
        if (typeof carregarAutomacoesEServidor === "function") carregarAutomacoesEServidor();
      } catch (e) { toast(e.message); }
    });
  });

  window.P3D_SEC = {
    carregarCentralAdmin,
    carregarAuditoriaSeguranca,
    carregarPrivacidadeLGPD,
    carregarUsuarios: carregarUsuariosAvancado,
  };
})();
