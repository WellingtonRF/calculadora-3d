"use strict";
/* ==========================================================================
   IA MODELAGEM 3D POR IMAGENS — Frontend da Nova Ferramenta do ESTÚDIO 3D
   Fluxo obrigatório:
   ANALISAR -> MODELAR -> VISUALIZAR -> DIMENSIONAR -> CALCULAR CUSTOS ->
   SOLICITAR APROVAÇÃO -> GERAR 3MF
   ========================================================================== */

(function () {
  const REC = {
    projeto: null,
    stlBase64: "",
    pollTimer: null,
    yaw: 0.65,
    pitch: 0.45,
    zoom: 1.0,
    wireframe: false,
    dragging: false,
    lastX: 0,
    lastY: 0,
  };

  function el(id) { return document.getElementById(id); }

  function setStepper(etapaAtiva) {
    document.querySelectorAll("#reconStepper .rstep").forEach((s) => {
      const n = Number(s.dataset.rstep || 0);
      s.classList.toggle("active", n === etapaAtiva);
      s.classList.toggle("done", n < etapaAtiva);
    });
  }

  function mediaUrl(projId, arqNome) {
    const base = `/api/estudio/recon/projetos/${projId}/arquivo/${encodeURIComponent(arqNome)}`;
    return window.P3D_SYNC ? P3D_SYNC.fullUrl(base) : base;
  }

  function download3mfUrl(projId) {
    const base = `/api/estudio/recon/projetos/${projId}/download-3mf`;
    return window.P3D_SYNC ? P3D_SYNC.fullUrl(base) : base;
  }

  function lerMedidasForm() {
    const m = {};
    const pairs = [
      ["altura_mm", "recAlt"],
      ["largura_mm", "recLar"],
      ["profundidade_mm", "recPro"],
      ["diametro_mm", "recDia"],
      ["espessura_mm", "recEsp"],
      ["distancia_furos_mm", "recDFur"],
    ];
    for (const [k, id] of pairs) {
      const v = el(id) ? el(id).value.trim() : "";
      if (v) m[k] = Number(v);
    }
    return m;
  }

  function lerSimParamsForm() {
    return {
      impressora: el("recSimImp").value,
      material: el("recSimMat").value,
      marca: el("recSimMarca").value.trim() || "Padrão",
      preco_rolo: Number(el("recSimPrecoRolo").value) || 95,
      peso_rolo_g: Number(el("recSimPesoRolo").value) || 1000,
      qualidade: el("recSimQual").value,
      infill_pct: Number(el("recSimInfill").value) || 20,
      paredes: Number(el("recSimParedes").value) || 2,
      usar_suporte: el("recSimSuporte").checked,
      canal: el("recSimCanal").value,
    };
  }

  async function garantirProjetoAtivo() {
    if (REC.projeto && REC.projeto.id) return REC.projeto;
    const d = await api("/api/estudio/recon/projetos", {
      method: "POST",
      body: {
        nome: el("recNome").value.trim() || "Meu Objeto 3D",
        modo_uso: el("recModo").value,
        observacoes: el("recObs").value.trim(),
        medidas: lerMedidasForm(),
      },
    });
    REC.projeto = d.projeto;
    atualizarUIComProjeto(d.projeto);
    carregarListaProjetosRecon();
    return REC.projeto;
  }

  function fileToBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const bytes = new Uint8Array(reader.result);
        let bin = "";
        for (let i = 0; i < bytes.length; i += 0x8000) {
          bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
        }
        resolve(btoa(bin));
      };
      reader.onerror = () => reject(new Error("Falha ao ler arquivo."));
      reader.readAsArrayBuffer(file);
    });
  }

  async function enviarArquivosMidia(files, forcarVideo = false) {
    if (!files || !files.length) return;
    try {
      const angulo = el("recAngulo").value || "frente";
      let proj = null;
      try {
        proj = await garantirProjetoAtivo();
      } catch (errProj) {
        // Modo GitHub Pages sem PC servidor conectado -> reconhecimento automático direto no navegador!
        const ehOffline = /offline|desligado|Failed to fetch|NetworkError/i.test(String(errProj.message || errProj));
        if (!ehOffline || !window.P3D_BLENDER) throw errProj;
        const f0 = files[0];
        toast(`🤖 Reconhecendo e medindo '${f0.name}' automaticamente com IA no navegador...`);
        const autoWeb = await P3D_BLENDER.reconhecerFotoNoNavegador(f0, el("recObs") ? el("recObs").value.trim() : "");
        P3D_BLENDER.renderAutoReconhecimentoCard(autoWeb);
        toast(`✅ IA reconheceu '${autoWeb.objeto_nome}' (${autoWeb.medidas_auto_mm.largura_mm}×${autoWeb.medidas_auto_mm.altura_mm} mm)!`);
        return;
      }

      for (const f of Array.from(files)) {
        const ehVideo = forcarVideo || /\.(mp4|mov|webm|avi|mkv)$/i.test(f.name) || (f.type || "").startsWith("video/");
        toast(ehVideo ? `Extraindo quadros nítidos do vídeo '${f.name}'...` : `🤖 Enviando e reconhecendo '${f.name}' com IA automaticamente...`);
        const b64 = await fileToBase64(f);
        const res = await api(`/api/estudio/recon/projetos/${proj.id}/midia`, {
          method: "POST",
          body: {
            tipo: ehVideo ? "video" : "imagem",
            angulo,
            nome_arquivo: f.name,
            conteudo_base64: b64,
            auto_reconhecer: true,
          },
        });
        REC.projeto = res.projeto;
        atualizarUIComProjeto(res.projeto);
        if (res.auto_reconhecimento && window.P3D_BLENDER) {
          P3D_BLENDER.renderAutoReconhecimentoCard(res.auto_reconhecimento);
          const m = res.auto_reconhecimento.medidas_auto_mm || {};
          toast(`🤖 IA reconheceu '${res.auto_reconhecimento.objeto_nome}' (${m.largura_mm}×${m.profundidade_mm}×${m.altura_mm} mm)!`);
        } else {
          toast(
            ehVideo
              ? `🎬 ${res.adicionados.length} quadro(s) nítido(s) extraído(s) do vídeo!`
              : `🖼️ Foto '${f.name}' salva (${angulo})!`
          );
        }
      }
      carregarListaProjetosRecon();
    } catch (ex) {
      toast(ex.message);
    }
  }

  window.P3D_RECON_REANALISAR = async function () {
    if (!REC.projeto || !REC.projeto.id) { toast("Envie uma foto primeiro."); return; }
    toast("🤖 Re-analisando foto com a IA de visão e medidas...");
    try {
      const r = await api(`/api/estudio/recon/projetos/${REC.projeto.id}/auto-reconhecer`, {
        method: "POST",
        body: { nome: el("recNome") ? el("recNome").value.trim() : "", observacoes: el("recObs") ? el("recObs").value.trim() : "" },
      });
      REC.projeto = r.projeto;
      if (r.auto_reconhecimento && window.P3D_BLENDER) {
        P3D_BLENDER.renderAutoReconhecimentoCard(r.auto_reconhecimento);
        toast(`✅ Foto re-analisada por ${r.auto_reconhecimento.motor_visao}!`);
      }
    } catch (ex) { toast(ex.message); }
  };

  function renderCanvasRecon3D() {
    const canvas = el("recCanvas3D");
    if (!canvas) return;
    const sim = REC.projeto && REC.projeto.simulacao;
    const an = sim && sim.analise_malha;
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const W = Math.max(280, Math.floor(rect.width || 480));
    const H = Math.max(240, Math.floor(rect.height || 320));
    if (canvas.width !== Math.floor(W * dpr) || canvas.height !== Math.floor(H * dpr)) {
      canvas.width = Math.floor(W * dpr);
      canvas.height = Math.floor(H * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);

    const mesa = (an && an.mesa_mm) ? an.mesa_mm : [250, 250, 250];
    const halfX = mesa[0] / 2, halfY = mesa[1] / 2;
    const maxDim = Math.max(mesa[0], mesa[1], an ? Math.max(an.dim_x_mm, an.dim_y_mm, an.dim_z_mm) : 120);
    const scale = (Math.min(W, H) * 0.72 * REC.zoom) / maxDim;
    const cy = Math.cos(REC.yaw), sy = Math.sin(REC.yaw);
    const cp = Math.cos(REC.pitch), sp = Math.sin(REC.pitch);
    const centerZ = an ? an.dim_z_mm * 0.42 : 25;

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

    // Grade da mesa virtual de impressão
    ctx.strokeStyle = "rgba(148, 163, 184, 0.22)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let gx = -halfX; gx <= halfX + 0.1; gx += 25) {
      const a = proj(gx, -halfY, 0), b = proj(gx, halfY, 0);
      ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]);
    }
    for (let gy = -halfY; gy <= halfY + 0.1; gy += 25) {
      const a = proj(-halfX, gy, 0), b = proj(halfX, gy, 0);
      ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]);
    }
    ctx.stroke();

    const c1 = proj(-halfX, -halfY, 0), c2 = proj(halfX, -halfY, 0), c3 = proj(halfX, halfY, 0), c4 = proj(-halfX, halfY, 0);
    ctx.strokeStyle = an && !an.cabe_na_mesa ? "rgba(239, 68, 68, 0.85)" : "rgba(56, 189, 248, 0.65)";
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    ctx.moveTo(c1[0], c1[1]); ctx.lineTo(c2[0], c2[1]); ctx.lineTo(c3[0], c3[1]); ctx.lineTo(c4[0], c4[1]); ctx.closePath();
    ctx.stroke();

    if (!an || !an.preview_tris || !an.preview_tris.length) {
      ctx.fillStyle = "#94a3b8";
      ctx.font = "600 13px Segoe UI, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("Envie fotos e clique em Construir Modelo 3D", W / 2, H / 2);
      return;
    }

    const lx = 0.45, ly = -0.55, lz = 0.70;
    const drawList = [];
    for (const t of an.preview_tris) {
      const [a, b, c] = t;
      const ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2];
      const vx = c[0] - a[0], vy = c[1] - a[1], vz = c[2] - a[2];
      const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
      const nm = Math.hypot(nx, ny, nz) || 1;
      const ndl = Math.abs((nx / nm) * lx + (ny / nm) * ly + (nz / nm) * lz);
      const pa = proj(a[0], a[1], a[2]);
      const pb = proj(b[0], b[1], b[2]);
      const pc = proj(c[0], c[1], c[2]);
      drawList.push({ pa, pb, pc, depth: (pa[2] + pb[2] + pc[2]) / 3, shade: 0.32 + 0.68 * ndl });
    }
    drawList.sort((p, q) => p.depth - q.depth);

    for (const f of drawList) {
      ctx.beginPath();
      ctx.moveTo(f.pa[0], f.pa[1]); ctx.lineTo(f.pb[0], f.pb[1]); ctx.lineTo(f.pc[0], f.pc[1]);
      ctx.closePath();
      if (!REC.wireframe) {
        const r = Math.round(28 + 65 * f.shade);
        const g = Math.round(130 + 95 * f.shade);
        const b = Math.round(195 + 50 * f.shade);
        ctx.fillStyle = `rgb(${r},${g},${b})`;
        ctx.fill();
        ctx.strokeStyle = "rgba(15, 23, 42, 0.22)";
        ctx.lineWidth = 0.45;
        ctx.stroke();
      } else {
        ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = 0.75;
        ctx.stroke();
      }
    }
  }

  function initReconCanvasEvents() {
    const canvas = el("recCanvas3D");
    if (!canvas || canvas.dataset.bound) return;
    canvas.dataset.bound = "1";
    const down = (x, y) => { REC.dragging = true; REC.lastX = x; REC.lastY = y; };
    const move = (x, y) => {
      if (!REC.dragging) return;
      REC.yaw += (x - REC.lastX) * 0.01;
      REC.pitch = Math.max(-1.45, Math.min(1.45, REC.pitch + (y - REC.lastY) * 0.01));
      REC.lastX = x; REC.lastY = y;
      renderCanvasRecon3D();
    };
    const up = () => { REC.dragging = false; };
    canvas.addEventListener("mousedown", (e) => down(e.clientX, e.clientY));
    window.addEventListener("mousemove", (e) => move(e.clientX, e.clientY));
    window.addEventListener("mouseup", up);
    canvas.addEventListener("wheel", (e) => {
      e.preventDefault();
      REC.zoom = Math.max(0.45, Math.min(3.0, REC.zoom * (e.deltaY > 0 ? 0.92 : 1.08)));
      renderCanvasRecon3D();
    }, { passive: false });
    canvas.addEventListener("touchstart", (e) => { if (e.touches[0]) down(e.touches[0].clientX, e.touches[0].clientY); }, { passive: true });
    canvas.addEventListener("touchmove", (e) => { if (e.touches[0]) { e.preventDefault(); move(e.touches[0].clientX, e.touches[0].clientY); } }, { passive: false });
    canvas.addEventListener("touchend", up);
  }

  function renderAnaliseBox(an) {
    const box = el("recAnaliseBox");
    if (!an || !an.dimensoes) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    const d = an.dimensoes;
    const tagOrig = (o) => {
      if (o === "informada") return `<span class="pill ok">Informada</span>`;
      if (o === "calculada") return `<span class="pill blue">Calculada</span>`;
      return `<span class="pill warn">Estimada (confirmar)</span>`;
    };
    box.innerHTML = `
      <div style="margin-bottom:8px;">
        <strong>Análise da IA (${esc(an.tipo_geometria || "")})</strong>
        ${an.precisa_medida_referencia ? `<div style="color:#b45309; margin-top:4px;">⚠️ Nenhuma medida conhecida informada — informe ao menos 1 medida acima (ex.: Altura em mm) para escala exata!</div>` : ""}
      </div>
      <div style="margin-bottom:8px;">
        <div>• <strong>Largura X:</strong> ${d.largura_x.valor_mm} mm ${tagOrig(d.largura_x.origem)} (±${d.largura_x.incerteza_mm} mm)</div>
        <div>• <strong>Profundidade Y:</strong> ${d.profundidade_y.valor_mm} mm ${tagOrig(d.profundidade_y.origem)} (±${d.profundidade_y.incerteza_mm} mm)</div>
        <div>• <strong>Altura Z:</strong> ${d.altura_z.valor_mm} mm ${tagOrig(d.altura_z.origem)} (±${d.altura_z.incerteza_mm} mm)</div>
      </div>
      <div style="margin-bottom:6px;"><strong>Identificado:</strong><br>${(an.identificado || []).map(x => `✅ ${esc(x)}`).join("<br>")}</div>
      ${(an.partes_ocultas && an.partes_ocultas.length) ? `<div class="muted" style="margin-bottom:6px;"><strong>Partes não enviadas:</strong> ${esc(an.partes_ocultas.join(" "))}</div>` : ""}
      ${an.aviso_funcional ? `<div style="color:#b91c1c; margin-bottom:6px;">⚠️ ${esc(an.aviso_funcional)}</div>` : ""}
      ${an.parecer_ia ? `<div style="background:var(--soft); padding:8px; border-radius:8px; border:1px solid var(--border);"><strong>🤖 Parecer Ollama (${esc(an.modelo_ia || "local")}):</strong><div style="white-space:pre-wrap; margin-top:3px;">${esc(an.parecer_ia)}</div></div>` : ""}
    `;
  }

  function atualizarUIComProjeto(p) {
    if (!p) return;
    REC.projeto = p;
    el("reconProjBadge").textContent = `Projeto #${p.id} • ${p.status}`;
    el("recNome").value = p.nome || "";
    el("recModo").value = p.modo_uso || "visual";
    el("recObs").value = p.observacoes || "";

    // Miniaturas das imagens/quadros
    const arqs = p.arquivos || [];
    el("recThumbs").innerHTML = arqs.length
      ? arqs.map((a) => `
          <div class="recon-thumb">
            <img src="${esc(mediaUrl(p.id, a.arquivo))}" alt="${esc(a.angulo)}" />
            <span>${esc(a.angulo)}${a.origem === "video" ? " (vídeo)" : ""}</span>
          </div>`).join("")
      : `<div class="muted" style="grid-column:1/-1; font-size:0.8rem;">Nenhuma foto ou vídeo enviado ainda.</div>`;

    // Progresso
    const emProc = p.status === "processando";
    el("recProgressWrap").classList.toggle("hidden", !emProc && p.status !== "erro" && p.status !== "cancelado");
    el("recEtapaTxt").textContent = p.etapa_atual || "";
    el("recPctTxt").textContent = `${p.progresso_pct || 0}%`;
    el("recProgBar").style.width = `${p.progresso_pct || 0}%`;
    el("btnReconCancelar").classList.toggle("hidden", !emProc);

    renderAnaliseBox(p.analise);

    const temModelo = Boolean(p.modelo_stl_arquivo && p.simulacao && p.simulacao.analise_malha);
    el("reconSecPreview").classList.toggle("hidden", !temModelo);
    el("reconSecSimulacao").classList.toggle("hidden", !temModelo);
    el("reconSecAprovacao").classList.toggle("hidden", !temModelo);
    el("reconSec3mf").classList.toggle("hidden", !(p.status === "concluido_3mf" && p.arquivo_3mf));

    if (p.status === "concluido_3mf") setStepper(8);
    else if (temModelo) setStepper(7);
    else if (emProc) setStepper(4);
    else if (arqs.length) setStepper(2);
    else setStepper(1);

    if (temModelo) {
      const sim = p.simulacao;
      const anM = sim.analise_malha;

      // Seletor de imagem original para comparação
      const cmpSel = el("recCompareSel");
      if (arqs.length) {
        const cur = cmpSel.value;
        cmpSel.innerHTML = arqs.map((a, i) => `<option value="${esc(a.arquivo)}">${i + 1}. ${esc(a.angulo)} (${esc(a.origem)})</option>`).join("");
        if (cur && arqs.some((a) => a.arquivo === cur)) cmpSel.value = cur;
        el("recOrigImg").src = mediaUrl(p.id, cmpSel.value || arqs[0].arquivo);
      }

      el("recQualBadge").textContent = `Qualidade: ${p.qualidade || "Aproximada"}`;
      el("recQualBadge").className = "pill " + (p.qualidade === "Alta" ? "ok" : (p.qualidade === "Boa" ? "blue" : "warn"));

      el("recMetricasBox").innerHTML = `
        <div class="studio-metric"><span>Largura × Prof. × Altura</span><strong>${anM.dim_x_mm} × ${anM.dim_y_mm} × ${anM.dim_z_mm} mm</strong></div>
        <div class="studio-metric"><span>Volume / Área</span><strong>${anM.volume_solido_cm3} cm³ • ${anM.area_cm2} cm²</strong></div>
        <div class="studio-metric"><span>Peso Estimado</span><strong class="txt-green">${sim.filamento_gramas} g (${sim.filamento_metros} m)</strong></div>
        <div class="studio-metric"><span>Tempo / Triângulos</span><strong>${sim.tempo_horas} h • ${Number(anM.triangulos).toLocaleString("pt-BR")}</strong></div>
        <div class="studio-metric"><span>Tipo de Geometria</span><strong>${esc((p.analise && p.analise.tipo_geometria) || "Malha 3D")}</strong></div>
      `;

      el("recEdLar").value = anM.dim_x_mm;
      el("recEdPro").value = anM.dim_y_mm;
      el("recEdAlt").value = anM.dim_z_mm;

      const hist = p.historico_edicoes || [];
      el("recEditHist").textContent = hist.length
        ? `Última edição: ${hist[hist.length - 1].acao} (${hist.length} alteração(ões); original preservado)`
        : "Original preservado. Digite um comando ou clique nos atalhos acima para editar.";

      // Simulação de impressão e custos (Passo 6)
      el("recSimTipo").textContent = sim.tipo_estimativa || "Estimativa preliminar antes do fatiador.";
      el("recSimKpis").innerHTML = `
        <div class="kpi"><div class="kpi-label">Filamento</div><div class="kpi-val">${sim.filamento_gramas} g</div><div class="kpi-sub">${sim.filamento_metros} m • ${esc(sim.material)} (${BRL(sim.preco_kg)}/kg)</div></div>
        <div class="kpi"><div class="kpi-label">Tempo &amp; Energia</div><div class="kpi-val">${sim.tempo_horas} h</div><div class="kpi-sub">${sim.consumo_kwh} kWh (${BRL(sim.custo_energia)})</div></div>
        <div class="kpi"><div class="kpi-label">Custo Material / Total</div><div class="kpi-val">${BRL(sim.custo_material)}</div><div class="kpi-sub">Total c/ taxas: ${BRL(sim.custo_total_com_taxas)}</div></div>
        <div class="kpi green"><div class="kpi-label">Sugerido / Lucro</div><div class="kpi-val">${BRL(sim.preco_sugerido)}</div><div class="kpi-sub">Lucro est.: ${BRL(sim.lucro_estimado)} (${PCT(sim.margem_estimada_pct)})</div></div>
      `;

      // TELA DE APROVAÇÃO OBRIGATÓRIA (Passo 7 — 12 itens)
      const probs = p.problemas || [];
      el("recAprovBadge").textContent = p.aprovado_em ? `✅ Aprovado em ${p.aprovado_em}` : "Aguardando sua aprovação";
      el("recAprovBadge").className = "pill " + (p.aprovado_em ? "ok" : "warn");
      el("recAprovResumo").innerHTML = `
        <div class="recon-aprov-item"><strong>1. Nome do Objeto</strong>${esc(p.nome)} (${esc(p.modo_uso)})</div>
        <div class="recon-aprov-item"><strong>2. Imagens Originais</strong>${arqs.length} referência(s): ${esc(arqs.map(a => a.angulo).join(", "))}</div>
        <div class="recon-aprov-item"><strong>3. Prévia 3D &amp; Geometria</strong>${esc((p.analise && p.analise.tipo_geometria) || "3D")} • ${Number(anM.triangulos).toLocaleString("pt-BR")} triângulos</div>
        <div class="recon-aprov-item"><strong>4. Dimensões Finais (mm)</strong>${anM.dim_x_mm} × ${anM.dim_y_mm} × ${anM.dim_z_mm} mm (${anM.cabe_na_mesa ? "✓ Cabe na mesa" : "⚠️ Excede mesa!"})</div>
        <div class="recon-aprov-item"><strong>5. Peso Estimado</strong>${sim.filamento_gramas} g</div>
        <div class="recon-aprov-item"><strong>6. Material Recomendado</strong>${esc(sim.material)} (${esc(sim.marca)}) • ${esc(sim.impressora_nome)}</div>
        <div class="recon-aprov-item"><strong>7. Quantidade de Filamento</strong>${sim.filamento_gramas} g / ~${sim.filamento_metros} metros</div>
        <div class="recon-aprov-item"><strong>8. Tempo de Impressão</strong>${sim.tempo_horas} h (camada ${sim.camada_mm} mm, infill ${sim.infill_pct}%)</div>
        <div class="recon-aprov-item"><strong>9. Custo Estimado</strong>Material ${BRL(sim.custo_material)} + Energia ${BRL(sim.custo_energia)} | Total c/ taxas ${BRL(sim.custo_total_com_taxas)}</div>
        <div class="recon-aprov-item"><strong>10. Qualidade da Reconstrução</strong>${esc(p.qualidade || "Aproximada")}</div>
        <div class="recon-aprov-item"><strong>11. Problemas Identificados</strong>${probs.length ? probs.map(x => `⚠️ ${esc(x)}`).join("<br>") : "✅ Nenhum problema crítico detectado."}</div>
        <div class="recon-aprov-item"><strong>12. Observações da IA</strong>${esc((p.analise && p.analise.parecer_ia) || p.observacoes || "Confira as dimensões críticas antes de imprimir.")}</div>
      `;

      // Passo 8: 3MF validado
      if (p.status === "concluido_3mf" && p.arquivo_3mf) {
        const v3 = p.validacao_3mf || {};
        el("rec3mfValTxt").textContent =
          `Validado (ZIP/OPC + XML ${v3.unidade || "millimeter"}): ${v3.triangulos || anM.triangulos} triângulos • ` +
          `${v3.dim_x_mm || anM.dim_x_mm} × ${v3.dim_y_mm || anM.dim_y_mm} × ${v3.dim_z_mm || anM.dim_z_mm} mm • ` +
          `${((v3.tamanho_bytes || 0) / 1024).toFixed(1)} KB`;
        el("btnRecBaixar3mf").href = download3mfUrl(p.id);
      }

      setTimeout(renderCanvasRecon3D, 30);
    }
  }

  async function iniciarPollingProjeto(pid) {
    if (REC.pollTimer) clearInterval(REC.pollTimer);
    REC.pollTimer = setInterval(async () => {
      try {
        const d = await api(`/api/estudio/recon/projetos/${pid}`);
        REC.stlBase64 = d.stl_base64 || REC.stlBase64;
        atualizarUIComProjeto(d.projeto);
        if (d.projeto.status !== "processando") {
          clearInterval(REC.pollTimer);
          REC.pollTimer = null;
          carregarListaProjetosRecon();
          if (d.projeto.status === "aguardando_aprovacao") {
            toast("✅ Modelo 3D reconstruído! Confira a prévia, dimensões, custos e aprove para gerar o 3MF.");
          } else if (d.projeto.status === "erro") {
            toast(`⚠️ ${d.projeto.erro_msg || "Erro no processamento."}`);
          }
        }
      } catch (_) {
        clearInterval(REC.pollTimer);
        REC.pollTimer = null;
      }
    }, 1200);
  }

  async function carregarListaProjetosRecon() {
    try {
      const d = await api("/api/estudio/recon/projetos");
      const projs = d.projetos || [];
      el("recProjetosBody").innerHTML = projs.length
        ? projs.map((p) => `
          <tr>
            <td><strong>#${p.id} ${esc(p.nome)}</strong><div class="muted" style="font-size:0.74rem;">por ${esc(p.username)}</div></td>
            <td>${esc(p.modo_uso)}</td>
            <td>${(p.arquivos || []).length}</td>
            <td><span class="pill ${p.qualidade === "Alta" ? "ok" : (p.qualidade === "Boa" ? "blue" : "")}">${esc(p.qualidade || "—")}</span></td>
            <td><span class="pill ${p.status === "concluido_3mf" ? "ok" : (p.status === "erro" ? "err" : "warn")}">${esc(p.status)}</span></td>
            <td class="muted" style="font-size:0.76rem;">${esc((p.atualizado_em || "").slice(5, 16))}</td>
            <td style="white-space:nowrap;">
              <button type="button" class="btn sm primary" data-rec-open="${p.id}">Abrir</button>
              ${p.arquivo_3mf ? `<a class="btn sm success" href="${esc(download3mfUrl(p.id))}">3MF</a>` : ""}
            </td>
          </tr>`).join("")
        : `<tr><td colspan="7" class="muted">Nenhum projeto salvo ainda. Envie fotos ou vídeo acima para começar!</td></tr>`;

      el("recProjetosBody").querySelectorAll("[data-rec-open]").forEach((btn) => {
        btn.onclick = async () => {
          const d2 = await api(`/api/estudio/recon/projetos/${btn.dataset.recOpen}`);
          REC.stlBase64 = d2.stl_base64 || "";
          atualizarUIComProjeto(d2.projeto);
          toast(`Projeto #${d2.projeto.id} carregado!`);
        };
      });
    } catch (_) {}
  }

  // ---- Alternância entre Estúdio Clássico e IA Modelagem 3D por Imagens ----
  function setModoEstudio(modo) {
    const ehRecon = modo === "recon";
    el("estudioClassicWrap").classList.toggle("hidden", ehRecon);
    el("estudioReconWrap").classList.toggle("hidden", !ehRecon);
    el("btnEstModeClassic").classList.toggle("primary", !ehRecon);
    el("btnEstModeRecon").classList.toggle("primary", ehRecon);
    if (ehRecon) {
      initReconCanvasEvents();
      carregarListaProjetosRecon();
      if (REC.projeto) setTimeout(renderCanvasRecon3D, 40);
    } else {
      if (typeof renderCanvas3D === "function") setTimeout(renderCanvas3D, 40);
    }
  }

  if (el("btnEstModeClassic")) el("btnEstModeClassic").onclick = () => setModoEstudio("classic");
  if (el("btnEstModeRecon")) el("btnEstModeRecon").onclick = () => setModoEstudio("recon");

  if (el("btnReconNovo")) {
    el("btnReconNovo").onclick = () => {
      REC.projeto = null;
      REC.stlBase64 = "";
      el("reconProjBadge").textContent = "Novo projeto";
      el("recThumbs").innerHTML = "";
      el("recAnaliseBox").classList.add("hidden");
      el("reconSecPreview").classList.add("hidden");
      el("reconSecSimulacao").classList.add("hidden");
      el("reconSecAprovacao").classList.add("hidden");
      el("reconSec3mf").classList.add("hidden");
      el("recProgressWrap").classList.add("hidden");
      setStepper(1);
      toast("Pronto para um novo projeto! Envie suas fotos ou vídeo.");
    };
  }
  if (el("btnReconRefresh")) el("btnReconRefresh").onclick = () => carregarListaProjetosRecon();

  if (el("recFotoInput")) el("recFotoInput").onchange = (e) => { enviarArquivosMidia(e.target.files, false); e.target.value = ""; };
  if (el("recCamInput")) el("recCamInput").onchange = (e) => { enviarArquivosMidia(e.target.files, false); e.target.value = ""; };
  if (el("recVideoInput")) el("recVideoInput").onchange = (e) => { enviarArquivosMidia(e.target.files, true); e.target.value = ""; };

  const dz = el("recDropZone");
  if (dz) {
    dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      if (e.dataTransfer && e.dataTransfer.files) enviarArquivosMidia(e.dataTransfer.files);
    });
  }

  if (el("btnReconProcessar")) {
    el("btnReconProcessar").onclick = async () => {
      try {
        const proj = await garantirProjetoAtivo();
        if (!proj.arquivos || !proj.arquivos.length) {
          toast("Envie pelo menos uma foto ou vídeo no Passo 1 primeiro.");
          return;
        }
        await api(`/api/estudio/recon/projetos/${proj.id}/medidas`, {
          method: "POST",
          body: {
            nome: el("recNome").value.trim() || proj.nome,
            modo_uso: el("recModo").value,
            observacoes: el("recObs").value.trim(),
            medidas: lerMedidasForm(),
          },
        });
        await api(`/api/estudio/recon/projetos/${proj.id}/processar`, {
          method: "POST",
          body: { medidas: lerMedidasForm(), simulacao_params: lerSimParamsForm() },
        });
        el("recProgressWrap").classList.remove("hidden");
        setStepper(3);
        iniciarPollingProjeto(proj.id);
      } catch (ex) { toast(ex.message); }
    };
  }

  if (el("btnReconCancelar")) {
    el("btnReconCancelar").onclick = async () => {
      if (!REC.projeto) return;
      await api(`/api/estudio/recon/projetos/${REC.projeto.id}/cancelar`, { method: "POST", body: {} });
      toast("Cancelamento solicitado.");
    };
  }

  if (el("recCompareSel")) {
    el("recCompareSel").onchange = () => {
      if (REC.projeto) el("recOrigImg").src = mediaUrl(REC.projeto.id, el("recCompareSel").value);
    };
  }

  document.querySelectorAll("[data-rcam]").forEach((b) => {
    b.onclick = () => {
      const m = { frente: [0, 0.08], verso: [Math.PI, 0.08], topo: [0, 1.4], base: [0, -1.4] }[b.dataset.rcam];
      if (m) { REC.yaw = m[0]; REC.pitch = m[1]; renderCanvasRecon3D(); }
    };
  });
  if (el("btnRecWire")) {
    el("btnRecWire").onclick = () => { REC.wireframe = !REC.wireframe; renderCanvasRecon3D(); };
  }
  if (el("btnRecIrAprovacao")) {
    el("btnRecIrAprovacao").onclick = () => el("reconSecAprovacao").scrollIntoView({ behavior: "smooth" });
  }

  async function executarEdicaoRecon(body) {
    if (!REC.projeto) return;
    try {
      const r = await api(`/api/estudio/recon/projetos/${REC.projeto.id}/editar`, { method: "POST", body });
      REC.stlBase64 = r.stl_base64 || REC.stlBase64;
      atualizarUIComProjeto(r.projeto);
      toast(`✅ ${r.descricao}`);
    } catch (ex) { toast(ex.message); }
  }

  if (el("btnRecAplicarDims")) {
    el("btnRecAplicarDims").onclick = () => executarEdicaoRecon({
      acao: "dimensoes",
      largura_x_mm: Number(el("recEdLar").value) || null,
      profundidade_y_mm: Number(el("recEdPro").value) || null,
      altura_z_mm: Number(el("recEdAlt").value) || null,
      proporcional: el("recEdProp").checked,
    });
  }
  if (el("btnRecRestaurarOrig")) {
    el("btnRecRestaurarOrig").onclick = () => executarEdicaoRecon({ acao: "restaurar_original" });
  }
  if (el("btnRecExecCmd")) {
    el("btnRecExecCmd").onclick = () => {
      const cmd = el("recCmdInput").value.trim();
      if (!cmd) return;
      executarEdicaoRecon({ acao: "comando", comando: cmd });
      el("recCmdInput").value = "";
    };
  }
  document.querySelectorAll("[data-rcmd]").forEach((b) => {
    b.onclick = () => executarEdicaoRecon({ acao: "comando", comando: b.dataset.rcmd });
  });

  if (el("btnRecRecalcSim")) {
    el("btnRecRecalcSim").onclick = async () => {
      if (!REC.projeto) return;
      try {
        const r = await api(`/api/estudio/recon/projetos/${REC.projeto.id}/simular`, {
          method: "POST",
          body: lerSimParamsForm(),
        });
        atualizarUIComProjeto(r.projeto);
        toast("Simulação de impressão e custos recalculada!");
      } catch (ex) { toast(ex.message); }
    };
  }

  // ---- TELA DE APROVAÇÃO OBRIGATÓRIA: 3 BOTÕES EXATOS ----
  if (el("btnRecAprovEditar")) {
    el("btnRecAprovEditar").onclick = () => el("reconSecPreview").scrollIntoView({ behavior: "smooth" });
  }
  if (el("btnRecAprovRefazer")) {
    el("btnRecAprovRefazer").onclick = () => {
      el("reconSecEntrada").scrollIntoView({ behavior: "smooth" });
      toast("Adicione novas fotos, ajuste medidas ou observações e clique em Analisar e Construir novamente.");
    };
  }
  if (el("btnRecAprovGerar3mf")) {
    el("btnRecAprovGerar3mf").onclick = async () => {
      if (!REC.projeto) return;
      const btn = el("btnRecAprovGerar3mf");
      btn.disabled = true; btn.textContent = "Validando malha e gerando 3MF...";
      try {
        const r = await api(`/api/estudio/recon/projetos/${REC.projeto.id}/aprovar-gerar-3mf`, {
          method: "POST",
          body: { confirmado_pelo_usuario: true },
        });
        atualizarUIComProjeto(r.projeto);
        carregarListaProjetosRecon();
        toast("✅ Aprovado! Arquivo .3MF gerado e validado com sucesso!");
        el("reconSec3mf").scrollIntoView({ behavior: "smooth" });
      } catch (ex) { toast(ex.message); }
      finally { btn.disabled = false; btn.textContent = "✅ APROVAR E GERAR ARQUIVO 3MF"; }
    };
  }

  if (el("btnRecAbrirEstudio")) {
    el("btnRecAbrirEstudio").onclick = () => {
      if (!REC.projeto || !REC.projeto.simulacao || !REC.projeto.simulacao.analise_malha) return;
      setModoEstudio("classic");
      if (typeof atualizarPainelEstudio === "function") {
        atualizarPainelEstudio(REC.projeto.nome, REC.projeto.simulacao.analise_malha, REC.stlBase64);
      }
      toast(`Modelo '${REC.projeto.nome}' aberto no Visualizador Principal do Estúdio 3D!`);
    };
  }
})();
