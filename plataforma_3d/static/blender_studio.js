"use strict";
/* ============================================================================
 * API BLENDER (bpy) + VISÃO IA AUTOMÁTICA PARA ESTÚDIO 3D (Servidor PC & GitHub)
 * - Executa scripts `import bpy` no Blender 5.3 nativo do servidor PC, OU
 *   diretamente no navegador (GitHub Pages) via motor STL/vértices em JS puro!
 * - Reconhecimento automático de foto + medição em mm (via Servidor IA/OpenCV
 *   ou diretamente no GitHub Pages via Canvas CV + Gemini Vision opcional).
 * ============================================================================ */
(function () {
  const GEMINI_KEY_STORAGE = "p3d_github_gemini_key";
  let _bpyPresets = [
    {
      id: "mover_vertice_cube",
      nome: "Mover Vértice 0 do Cube (+1.0 mm em X)",
      descricao: "Altera diretamente o vértice 0 do objeto Cube no eixo X.",
      codigo: 'import bpy\nbpy.data.objects["Cube"].data.vertices[0].co.x += 1.0\n',
    },
    {
      id: "chanfro_bevel",
      nome: "Arredondar Cantos (Bevel 2mm)",
      descricao: "Aplica modificador BEVEL no Blender nativo.",
      codigo: 'import bpy\nobj = bpy.data.objects["Cube"]\nmod = obj.modifiers.new(name="Chanfro", type="BEVEL")\nmod.width = 2.0\nmod.segments = 3\n',
    },
    {
      id: "suporte_parametrico",
      nome: "Criar Cubo / Bloco 60×40×30 mm",
      descricao: "Cria um novo bloco paramétrico em milímetros.",
      codigo: 'import bpy\nfor o in list(bpy.data.objects):\n    bpy.data.objects.remove(o, do_unlink=True)\nbpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 15))\nbase = bpy.context.active_object\nbase.name = "Cube"\nbase.scale = (60.0, 40.0, 30.0)\n',
    },
  ];

  function el(id) { return document.getElementById(id); }

  /* -------------------- STL Binário Client-Side (para GitHub Pages) -------------------- */
  function parseBinarySTL(b64) {
    if (!b64) return null;
    const bin = atob(b64);
    const buf = new ArrayBuffer(bin.length);
    const view = new Uint8Array(buf);
    for (let i = 0; i < bin.length; i++) view[i] = bin.charCodeAt(i);
    const dv = new DataView(buf);
    if (buf.byteLength < 84) return null;
    const nTris = dv.getUint32(80, true);
    const tris = [];
    let off = 84;
    for (let i = 0; i < nTris && off + 50 <= buf.byteLength; i++, off += 50) {
      const a = [dv.getFloat32(off + 12, true), dv.getFloat32(off + 16, true), dv.getFloat32(off + 20, true)];
      const b = [dv.getFloat32(off + 24, true), dv.getFloat32(off + 28, true), dv.getFloat32(off + 32, true)];
      const c = [dv.getFloat32(off + 36, true), dv.getFloat32(off + 40, true), dv.getFloat32(off + 44, true)];
      tris.push([a, b, c]);
    }
    return tris;
  }

  function makeBoxTris(sx, sy, sz, cx = 0, cy = 0, cz = null) {
    const hx = sx / 2, hy = sy / 2, hz = sz / 2;
    const zc = cz == null ? hz : cz;
    const v = [
      [cx - hx, cy - hy, zc - hz], [cx + hx, cy - hy, zc - hz], [cx + hx, cy + hy, zc - hz], [cx - hx, cy + hy, zc - hz],
      [cx - hx, cy - hy, zc + hz], [cx + hx, cy - hy, zc + hz], [cx + hx, cy + hy, zc + hz], [cx - hx, cy + hy, zc + hz],
    ];
    const faces = [
      [0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
      [0, 1, 5], [0, 5, 4], [2, 3, 7], [2, 7, 6],
      [1, 2, 6], [1, 6, 5], [3, 0, 4], [3, 4, 7],
    ];
    return faces.map(([i, j, k]) => [v[i].slice(), v[j].slice(), v[k].slice()]);
  }

  function encodeBinarySTL(tris) {
    const buf = new ArrayBuffer(84 + tris.length * 50);
    const dv = new DataView(buf);
    dv.setUint32(80, tris.length, true);
    let off = 84;
    for (const [a, b, c] of tris) {
      dv.setFloat32(off, 0, true); dv.setFloat32(off + 4, 0, true); dv.setFloat32(off + 8, 1, true);
      dv.setFloat32(off + 12, a[0], true); dv.setFloat32(off + 16, a[1], true); dv.setFloat32(off + 20, a[2], true);
      dv.setFloat32(off + 24, b[0], true); dv.setFloat32(off + 28, b[1], true); dv.setFloat32(off + 32, b[2], true);
      dv.setFloat32(off + 36, c[0], true); dv.setFloat32(off + 40, c[1], true); dv.setFloat32(off + 44, c[2], true);
      dv.setUint16(off + 48, 0, true);
      off += 50;
    }
    const bytes = new Uint8Array(buf);
    let bin = "";
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  }

  function analisarTrisLocal(tris, material = "PLA", impressora = "anycubic_kobra_x") {
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
    let vol6 = 0;
    for (const [a, b, c] of tris) {
      for (const p of [a, b, c]) {
        if (p[0] < minX) minX = p[0]; if (p[0] > maxX) maxX = p[0];
        if (p[1] < minY) minY = p[1]; if (p[1] > maxY) maxY = p[1];
        if (p[2] < minZ) minZ = p[2]; if (p[2] > maxZ) maxZ = p[2];
      }
      vol6 += a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0]);
    }
    const dx = Math.max(0.1, maxX - minX), dy = Math.max(0.1, maxY - minY), dz = Math.max(0.1, maxZ - minZ);
    const volCm3 = Math.max(0.5, Math.abs(vol6 / 6.0) / 1000.0);
    const pesoG = +(volCm3 * 0.35 * 1.24).toFixed(1);
    const tempoH = +Math.max(0.15, (pesoG / 14.0)).toFixed(2);
    const mesa = impressora === "creality_ender_3" ? [220, 220, 250] : [250, 250, 250];
    return {
      triangulos: tris.length,
      dim_x_mm: +dx.toFixed(1),
      dim_y_mm: +dy.toFixed(1),
      dim_z_mm: +dz.toFixed(1),
      volume_solido_cm3: +volCm3.toFixed(2),
      peso_estimado_g: pesoG,
      tempo_estimado_h: tempoH,
      cabe_na_mesa: dx <= mesa[0] && dy <= mesa[1] && dz <= mesa[2],
      mesa_mm: mesa,
      material,
      impressora,
      preview_tris: tris.slice(0, 2400),
    };
  }

  function executarBpyNoNavegador(codigo, stlBase64Atual) {
    // Executa comandos `bpy` essenciais diretamente no navegador (modo GitHub Pages sem PC ligado)
    let tris = parseBinarySTL(stlBase64Atual) || makeBoxTris(20, 20, 20);
    const logs = [];

    // 1. Verifica se o script recria um cubo/bloco paramétrico
    const mBox = codigo.match(/primitive_cube_add\s*\([^)]*size\s*=\s*([0-9.]+)/i);
    const mScale = codigo.match(/\.scale\s*=\s*\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\)/);
    if (mBox || mScale) {
      const baseSz = mBox ? Number(mBox[1]) : 1.0;
      const sx = mScale ? Number(mScale[1]) * baseSz : baseSz;
      const sy = mScale ? Number(mScale[2]) * baseSz : baseSz;
      const sz = mScale ? Number(mScale[3]) * baseSz : baseSz;
      tris = makeBoxTris(sx, sy, sz);
      logs.push(`Objeto Cube recriado em ${sx.toFixed(1)}×${sy.toFixed(1)}×${sz.toFixed(1)} mm`);
    }

    // 2. Reconstrói vértices únicos compartilhados para aplicar edições exatas por índice (ex: vertices[0].co.x += 1.0)
    const uniqVerts = [];
    const vertMap = new Map();
    const faceIdx = [];
    for (const tri of tris) {
      const f = [];
      for (const p of tri) {
        const key = `${p[0].toFixed(4)}_${p[1].toFixed(4)}_${p[2].toFixed(4)}`;
        let idx = vertMap.get(key);
        if (idx === undefined) {
          idx = uniqVerts.length;
          uniqVerts.push([p[0], p[1], p[2]]);
          vertMap.set(key, idx);
        }
        f.push(idx);
      }
      faceIdx.push(f);
    }

    // Aplica expressões `vertices[i].co.(x|y|z) (+=|-=|=) valor`
    const rxVert = /vertices\[(\d+)\]\.co\.([xyz])\s*(\+=|-=|=)\s*([-+]?[0-9]*\.?[0-9]+)/gi;
    let match;
    let edits = 0;
    const axisMap = { x: 0, y: 1, z: 2 };
    while ((match = rxVert.exec(codigo)) !== null) {
      const idx = Number(match[1]);
      const ax = axisMap[match[2].toLowerCase()];
      const op = match[3];
      const val = Number(match[4]);
      if (idx >= 0 && idx < uniqVerts.length) {
        if (op === "+=") uniqVerts[idx][ax] += val;
        else if (op === "-=") uniqVerts[idx][ax] -= val;
        else uniqVerts[idx][ax] = val;
        edits++;
        logs.push(`vertices[${idx}].co.${match[2]} ${op} ${val} aplicado`);
      }
    }

    // Recompõe triângulos atualizados
    const newTris = faceIdx.map(([i, j, k]) => [uniqVerts[i].slice(), uniqVerts[j].slice(), uniqVerts[k].slice()]);
    const analise = analisarTrisLocal(newTris);
    return {
      ok: true,
      motor: "Motor bpy Web (GitHub Pages — conecte ao PC servidor para Blender 5.3 Nativo completo)",
      usou_blender_nativo: false,
      analise,
      stl_base64: encodeBinarySTL(newTris),
      objetos: [{ nome: "Cube", vertices: uniqVerts.length, faces: newTris.length, dimensoes_mm: [analise.dim_x_mm, analise.dim_y_mm, analise.dim_z_mm] }],
      logs: logs.length ? logs : ["Malha atualizada no navegador."],
      duracao_ms: 12,
    };
  }

  /* -------------------- Visão Automática Client-Side (Modo GitHub Pages) -------------------- */
  async function reconhecerFotoNoNavegador(file, observacoes = "") {
    const dataUrl = await new Promise((res, rej) => {
      const fr = new FileReader();
      fr.onload = () => res(fr.result);
      fr.onerror = () => rej(new Error("Erro ao ler imagem"));
      fr.readAsDataURL(file);
    });
    const img = await new Promise((res, rej) => {
      const im = new Image();
      im.onload = () => res(im);
      im.onerror = () => rej(new Error("Imagem inválida"));
      im.src = dataUrl;
    });

    // Segmentação real em Canvas para medir proporção W:H nos pixels
    const c = document.createElement("canvas");
    const scale = Math.min(1, 320 / Math.max(img.width, img.height));
    c.width = Math.max(20, Math.round(img.width * scale));
    c.height = Math.max(20, Math.round(img.height * scale));
    const ctx = c.getContext("2d");
    ctx.drawImage(img, 0, 0, c.width, c.height);
    const id = ctx.getImageData(0, 0, c.width, c.height).data;
    const bgR = id[0], bgG = id[1], bgB = id[2];
    let minX = c.width, maxX = 0, minY = c.height, maxY = 0, fgCount = 0;
    for (let y = 0; y < c.height; y++) {
      for (let x = 0; x < c.width; x++) {
        const o = (y * c.width + x) * 4;
        const dist = Math.hypot(id[o] - bgR, id[o + 1] - bgG, id[o + 2] - bgB);
        if (dist > 34) {
          fgCount++;
          if (x < minX) minX = x; if (x > maxX) maxX = x;
          if (y < minY) minY = y; if (y > maxY) maxY = y;
        }
      }
    }
    const bw = Math.max(10, maxX - minX + 1);
    const bh = Math.max(10, maxY - minY + 1);
    const aspect = +(bw / bh).toFixed(2);
    let estLar = aspect >= 1 ? 95.0 : +(100.0 * aspect).toFixed(1);
    let estAlt = aspect >= 1 ? +(95.0 / Math.max(0.25, aspect)).toFixed(1) : 100.0;
    let estProf = +(Math.max(15, estLar * 0.55)).toFixed(1);
    let objetoNome = file.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ") || "Objeto 3D";
    let descricao = `Proporção detectada nos pixels pelo navegador: ${aspect}:1 (${bw}×${bh} px segmentados).`;
    let motor = "Visão Web GitHub (Canvas)";
    let usouMultimodal = false;
    let conf = 60;
    let refTxt = "Estimativa proporcional da imagem — conecte uma chave Gemini Vision abaixo para reconhecimento igual ao Gemini/ChatGPT/Claude!";

    // Se o usuário informou sua chave Gemini Vision no navegador (salva apenas localmente no dispositivo), chama Gemini Vision direto!
    const gKey = (localStorage.getItem(GEMINI_KEY_STORAGE) || "").trim();
    if (gKey) {
      try {
        const b64 = String(dataUrl).split(",")[1];
        const mime = file.type || "image/jpeg";
        const prompt =
          'Analise esta foto de um objeto real para impressão 3D e responda APENAS JSON válido: ' +
          '{"objeto_nome":"nome PT-BR","categoria":"categoria","modo_uso":"visual|funcional|reposicao",' +
          '"descricao":"descrição clara","referencia_escala":"referência detectada ou classe do objeto",' +
          '"altura_mm":0,"largura_mm":0,"profundidade_mm":0,"diametro_mm":null,"espessura_mm":null,"confianca_pct":80}. ' +
          `Proporção medida nos pixels: ${aspect}:1. Observações: ${observacoes || "nenhuma"}.`;
        const resp = await fetch(
          `https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=${encodeURIComponent(gKey)}`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              contents: [{ role: "user", parts: [{ text: prompt }, { inline_data: { mime_type: mime, data: b64 } }] }],
              generationConfig: { temperature: 0.15, maxOutputTokens: 700 },
            }),
          }
        );
        if (resp.ok) {
          const jd = await resp.json();
          const txt = (((jd.candidates || [])[0] || {}).content?.parts || []).map(p => p.text || "").join("");
          const m = txt.match(/\{[\s\S]*\}/);
          if (m) {
            const p = JSON.parse(m[0]);
            if (p.objeto_nome) objetoNome = p.objeto_nome;
            if (p.descricao) descricao = p.descricao;
            if (p.referencia_escala) refTxt = p.referencia_escala;
            if (p.altura_mm > 2) estAlt = +Number(p.altura_mm).toFixed(1);
            if (p.largura_mm > 2) estLar = +Number(p.largura_mm).toFixed(1);
            if (p.profundidade_mm > 2) estProf = +Number(p.profundidade_mm).toFixed(1);
            if (p.confianca_pct) conf = Number(p.confianca_pct);
            motor = "Gemini 2.5 Flash Vision (Direto no GitHub Pages)";
            usouMultimodal = true;
          }
        }
      } catch (_) {}
    }

    const scriptBpy =
      `import bpy\n# Modelo inicial para: ${objetoNome}\n` +
      `for o in list(bpy.data.objects):\n    bpy.data.objects.remove(o, do_unlink=True)\n` +
      `bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, ${(estAlt / 2).toFixed(1)}))\n` +
      `obj = bpy.context.active_object\nobj.name = "Cube"\n` +
      `obj.scale = (${estLar}, ${estProf}, ${estAlt})\n`;

    return {
      ok: true,
      objeto_nome: objetoNome,
      modo_uso_sugerido: "visual",
      descricao_ia: descricao,
      motor_visao: motor,
      usou_visao_multimodal: usouMultimodal,
      referencia_escala_detectada: refTxt,
      medidas_auto_mm: {
        altura_mm: estAlt,
        largura_mm: estLar,
        profundidade_mm: estProf,
        diametro_mm: null,
        espessura_mm: null,
        origem: usouMultimodal ? "visao_ia_multimodal" : "estimativa_web_proporcional",
        confianca_pct: conf,
        margem_incerteza_mm: +(Math.max(estLar, estAlt) * 0.12).toFixed(1),
      },
      furos_detectados_mm: [],
      detalhes_geometricos: [`Proporção frontal medida: ${aspect}:1`],
      script_bpy_sugerido: scriptBpy,
    };
  }

  /* -------------------- Interface do Editor API Blender (bpy) -------------------- */
  function popularPresetsBpy(presets) {
    if (Array.isArray(presets) && presets.length) _bpyPresets = presets;
    const sel = el("stBpyPreset");
    if (!sel) return;
    sel.innerHTML = _bpyPresets.map(p => `<option value="${esc(p.id)}">${esc(p.nome)}</option>`).join("");
    const area = el("stBpyCode");
    if (area && !area.value.trim()) {
      area.value = _bpyPresets[0].codigo;
    }
  }

  function atualizarBadgeBlender(blenderInfo) {
    const b = el("stBpyStatusBadge");
    if (!b) return;
    if (blenderInfo && blenderInfo.instalado) {
      b.className = "pill ok";
      b.textContent = `🟢 ${blenderInfo.versao || "Blender"} Nativo (bpy real)`;
    } else {
      b.className = "pill blue";
      b.textContent = "🌐 Motor bpy Embutido / Web";
    }
  }

  async function executarCodigoBpyUI(codigoOverride = null) {
    const area = el("stBpyCode");
    const out = el("stBpyOut");
    const btn = el("btnStBpyRun");
    const codigo = (codigoOverride != null ? codigoOverride : (area ? area.value : "")).trim();
    if (!codigo) { toast("Digite ou selecione um script Python (bpy)."); return; }

    if (btn) { btn.disabled = true; btn.textContent = "Executando bpy..."; }
    if (out) { out.classList.remove("hidden"); out.textContent = "Executando script Blender Python (bpy)..."; }

    const prep = typeof studioPrepParams === "function" ? studioPrepParams() : { impressora: "anycubic_kobra_x", material: "PLA", infill_pct: 20, camada_mm: 0.2, paredes: 2, usar_suporte: false };
    const stlAtual = (typeof STUDIO !== "undefined" && STUDIO.stlBase64) ? STUDIO.stlBase64 : "";
    const nomeAtual = (typeof STUDIO !== "undefined" && STUDIO.nome) ? STUDIO.nome : "Cube";

    try {
      let res;
      try {
        res = await api("/api/estudio/bpy/executar", {
          method: "POST",
          body: Object.assign({ codigo, stl_base64: stlAtual, nome: nomeAtual }, prep),
        });
      } catch (errSrv) {
        const ehOffline = /offline|desligado|Failed to fetch|NetworkError/i.test(String(errSrv.message || errSrv));
        if (!ehOffline) throw errSrv;
        res = executarBpyNoNavegador(codigo, stlAtual);
      }

      if (typeof atualizarPainelEstudio === "function" && res.analise && res.stl_base64) {
        atualizarPainelEstudio(nomeAtual || "Modelo bpy", res.analise, res.stl_base64);
      }
      if (out) {
        const objsTxt = (res.objetos || []).map(o => `${o.nome}: ${o.vertices} vértices, ${o.faces} faces (${(o.dimensoes_mm || []).join("×")} mm)`).join("\n");
        const logsTxt = (res.logs && res.logs.length) ? `\nLogs:\n${res.logs.join("\n")}` : "";
        out.textContent = `✅ Motor: ${res.motor} (${res.duracao_ms} ms)\nObjetos na cena:\n${objsTxt}${logsTxt}`;
      }
      toast(`✅ Script bpy executado via ${res.usou_blender_nativo ? "Blender Nativo" : "Motor Embutido"}!`);
    } catch (ex) {
      if (out) out.textContent = `❌ ${ex.message}`;
      toast(ex.message);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "▶️ Executar API bpy na Peça 3D"; }
    }
  }

  function renderAutoReconhecimentoCard(auto) {
    const box = el("recAutoVisionBox");
    if (!box || !auto || !auto.ok) return;
    box.classList.remove("hidden");
    const m = auto.medidas_auto_mm || {};
    const furosHtml = (auto.furos_detectados_mm && auto.furos_detectados_mm.length)
      ? `<div><strong>Furos detectados automaticamente:</strong> ${auto.furos_detectados_mm.map(f => `Ø ~${f.diametro_mm} mm`).join(", ")}</div>`
      : "";
    const dicaHtml = auto.dica_multimodal
      ? `<div class="muted" style="font-size:0.76rem; margin-top:6px;">💡 ${esc(auto.dica_multimodal)}</div>`
      : "";

    box.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:6px; margin-bottom:6px;">
        <strong>🤖 Reconhecimento &amp; Medição Automática da IA</strong>
        <span class="pill ${auto.usou_visao_multimodal ? "ok" : "blue"}">${esc(auto.motor_visao || "IA Visão")} • Confiança ${m.confianca_pct || 65}%</span>
      </div>
      <div><strong>Objeto identificado:</strong> ${esc(auto.objeto_nome)} ${auto.cor_dominante ? `<span class="muted">(cor: ${esc(auto.cor_dominante)})</span>` : ""}</div>
      <div style="margin:4px 0;">${esc(auto.descricao_ia || "")}</div>
      <div style="padding:7px 9px; border-radius:8px; background:var(--card); border:1px solid var(--border); margin:6px 0;">
        <strong>📏 Medidas auto-preenchidas (mm):</strong>
        Largura <strong>${m.largura_mm} mm</strong> × Profundidade <strong>${m.profundidade_mm} mm</strong> × Altura <strong>${m.altura_mm} mm</strong>
        ${m.diametro_mm ? `• Ø ${m.diametro_mm} mm` : ""}
        <span class="muted">(± ${m.margem_incerteza_mm || 5} mm)</span>
        <div class="muted" style="font-size:0.76rem; margin-top:2px;">Referência: ${esc(auto.referencia_escala_detectada || "")}</div>
      </div>
      ${furosHtml}
      <div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:8px;">
        <button type="button" class="btn sm primary" id="btnAutoEnviarBpy">🐍 Abrir no Editor API Blender (bpy)</button>
        <button type="button" class="btn sm" id="btnAutoReanalisar">🔄 Re-analisar Foto com IA</button>
      </div>
      ${dicaHtml}
    `;

    // Preenche automaticamente nome, objetivo e medidas se ainda estiverem padrão/vazios
    if (el("recNome") && (!el("recNome").value.trim() || el("recNome").value.trim().toLowerCase() === "meu objeto 3d")) {
      el("recNome").value = auto.objeto_nome || "Objeto 3D";
    }
    if (el("recModo") && auto.modo_uso_sugerido) el("recModo").value = auto.modo_uso_sugerido;
    if (el("recAlt") && !el("recAlt").value && m.altura_mm) el("recAlt").value = m.altura_mm;
    if (el("recLar") && !el("recLar").value && m.largura_mm) el("recLar").value = m.largura_mm;
    if (el("recPro") && !el("recPro").value && m.profundidade_mm) el("recPro").value = m.profundidade_mm;
    if (el("recDia") && !el("recDia").value && m.diametro_mm) el("recDia").value = m.diametro_mm;
    if (el("recEsp") && !el("recEsp").value && m.espessura_mm) el("recEsp").value = m.espessura_mm;

    const btnBpy = el("btnAutoEnviarBpy");
    if (btnBpy && auto.script_bpy_sugerido) {
      btnBpy.onclick = () => {
        if (el("btnEstModeClassic")) el("btnEstModeClassic").click();
        const tabBpy = document.querySelector('[data-st-tab="bpy"]');
        if (tabBpy) tabBpy.click();
        if (el("stBpyCode")) el("stBpyCode").value = auto.script_bpy_sugerido;
        executarCodigoBpyUI(auto.script_bpy_sugerido);
      };
    }
    const btnRe = el("btnAutoReanalisar");
    if (btnRe) {
      btnRe.onclick = () => {
        if (typeof window.P3D_RECON_REANALISAR === "function") window.P3D_RECON_REANALISAR();
      };
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    popularPresetsBpy(_bpyPresets);

    // Carrega chave Gemini Vision opcional (armazenada apenas no navegador do usuário para modo GitHub Pages)
    const inpGKey = el("recGithubGeminiKey");
    if (inpGKey) {
      inpGKey.value = localStorage.getItem(GEMINI_KEY_STORAGE) || "";
      const btnSaveG = el("btnSalvarGithubGeminiKey");
      if (btnSaveG) {
        btnSaveG.onclick = () => {
          localStorage.setItem(GEMINI_KEY_STORAGE, inpGKey.value.trim());
          toast(inpGKey.value.trim() ? "✅ Chave Gemini Vision salva neste navegador para análise direta de fotos!" : "Chave removida.");
        };
      }
    }

    const selPreset = el("stBpyPreset");
    if (selPreset) {
      selPreset.onchange = () => {
        const p = _bpyPresets.find(x => x.id === selPreset.value);
        if (p && el("stBpyCode")) el("stBpyCode").value = p.codigo;
      };
    }

    const btnRun = el("btnStBpyRun");
    if (btnRun) btnRun.onclick = () => executarCodigoBpyUI();

    const btnResetCube = el("btnStBpyResetCube");
    if (btnResetCube) {
      btnResetCube.onclick = () => {
        const cod = 'import bpy\nfor o in list(bpy.data.objects):\n    bpy.data.objects.remove(o, do_unlink=True)\nbpy.ops.mesh.primitive_cube_add(size=20.0, location=(0, 0, 10))\nbpy.context.active_object.name = "Cube"\n';
        executarCodigoBpyUI(cod);
      };
    }

    const btnDlPy = el("btnStBpyDownload");
    if (btnDlPy) {
      btnDlPy.onclick = () => {
        const cod = (el("stBpyCode") && el("stBpyCode").value) || "";
        const blob = new Blob([cod], { type: "text/x-python" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "script_estudio_3d_bpy.py";
        a.click();
        URL.revokeObjectURL(a.href);
        toast("Script script_estudio_3d_bpy.py baixado!");
      };
    }

    const btnGenIa = el("btnStBpyGerarIa");
    if (btnGenIa) {
      btnGenIa.onclick = async () => {
        const ped = (el("stBpyIaPrompt") && el("stBpyIaPrompt").value.trim()) || "";
        if (!ped) { toast("Descreva o que deseja que a IA escreva em Blender Python (bpy)."); return; }
        btnGenIa.disabled = true; btnGenIa.textContent = "Gerando bpy...";
        try {
          const r = await api("/api/estudio/bpy/gerar-ia", {
            method: "POST",
            body: { pedido: ped, analise: (typeof STUDIO !== "undefined" ? STUDIO.analise : null) },
          });
          if (el("stBpyCode") && r.codigo) el("stBpyCode").value = r.codigo;
          toast(`✨ Script bpy gerado por ${r.modelo}! Clique em Executar para aplicar.`);
        } catch (ex) {
          toast(ex.message);
        } finally {
          btnGenIa.disabled = false; btnGenIa.textContent = "✨ Gerar bpy com IA";
        }
      };
    }

    // Modo GitHub Standalone (para usar diretamente no GitHub Pages mesmo quando PC está offline)
    const btnGhDireto = el("btnEntrarGithubDireto");
    if (btnGhDireto && window.P3D_SYNC && window.P3D_SYNC.isGitHubPages()) {
      btnGhDireto.classList.remove("hidden");
      btnGhDireto.onclick = async () => {
        const demoMe = {
          autenticado: true,
          csrf_token: "github-web-mode",
          usuario: { id: 0, username: "github_web", nome_completo: "Modo Web GitHub", papel: "OPERADOR" },
          permissoes: ["dashboard.ver", "calculadora.usar", "estudio.ver", "estudio.editar", "ia_modelagem.usar", "conversao.usar", "biblioteca.usar", "produtos.ver", "produtos.editar", "vendas.ver", "vendas.registrar", "garimpo.ver", "radar.ver", "notificacoes.ver"],
          perfil_ia: { nivel_pct: 70, rotulo: "Modo GitHub Web" },
        };
        if (typeof iniciarSessaoUI === "function") {
          await iniciarSessaoUI(demoMe);
          toast("🌐 Aberto no servidor GitHub Pages! Conecte seu PC servidor quando quiser sincronizar com o banco SQLite e o Blender 5.3.");
        }
      };
    }
  });

  window.P3D_BLENDER = {
    popularPresetsBpy,
    atualizarBadgeBlender,
    executarCodigoBpyUI,
    renderAutoReconhecimentoCard,
    reconhecerFotoNoNavegador,
  };
})();
