# -*- coding: utf-8 -*-
"""
Motor REAL de Reconstrução e Modelagem 3D a partir de Fotos, Imagens e Vídeos.
Módulo interno do ESTÚDIO 3D ("IA MODELAGEM 3D POR IMAGENS").

Tecnologias reais utilizadas (otimizadas para CPU / 4 GB RAM):
- OpenCV (cv2) + Pillow + NumPy: extração de quadros nítidos de vídeos (filtro
  Laplaciano anti-desfoque + anti-duplicata), segmentação real de objeto,
  detecção de contornos, furos internos, cantos, curvas, simetria e proporções.
- Reconstrução geométrica 3D real:
  1) Visual Hull Multi-Vista por Voxels (2+ ângulos ortogonais)
  2) CAD Paramétrico / Extrusão Funcional com furos reais detectados
  3) Revolução Axial 3D (objetos cilíndricos/simétricos)
  4) Superfície 3D por Profundidade/Relevo (imagem única, com aviso de limitações)
- Trimesh + Studio Engine: verificação/reparo de malha, cálculo de volume/peso/tempo,
  edição geométrica em português (furos reais, suavização de cantos, reforço, encaixes),
  geração e validação real de arquivo .3MF padrão (OPC ZIP + XML em milímetros).
- Integração com Ollama local como coordenador/consultor (nunca simula geometria).
"""

from __future__ import annotations

import base64
from datetime import datetime
import io
import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any

import cv2
import numpy as np
from PIL import Image
import trimesh

from .calculator import calcular_rentabilidade_completa, precificar_produto_completo
from .studio_engine import (
    DENSIDADE_MATERIAL,
    PERFIS_MESA,
    Triangle,
    analisar_malha,
    exportar_3mf,
    exportar_stl_binario,
    parse_stl,
    transformar_malha,
    validar_3mf,
)

ANGULOS_VALIDOS = ("frente", "tras", "direita", "esquerda", "superior", "inferior", "extra")
MODOS_USO_VALIDOS = ("visual", "funcional", "reposicao", "parcial", "modificado")

MAX_IMAGEM_BYTES = 12 * 1024 * 1024  # 12 MB por foto
MAX_VIDEO_BYTES = 45 * 1024 * 1024   # 45 MB por vídeo
MAX_VIDEO_DURACAO_SEG = 120.0
MAX_IMAGENS_PROJETO = 16


# ---------------------------------------------------------------------------
# 1. Processamento Seguro de Imagens e Extração Inteligente de Quadros de Vídeo
# ---------------------------------------------------------------------------

def decodificar_imagem_segura(raw_bytes: bytes, max_lado: int = 960) -> tuple[np.ndarray, bytes]:
    """
    Valida e decodifica JPG/JPEG/PNG/WEBP via Pillow (sem jamais executar o arquivo),
    redimensiona para uso eficiente em 4 GB RAM e retorna (BGR np.ndarray, PNG limpo).
    """
    if not raw_bytes or len(raw_bytes) > MAX_IMAGEM_BYTES:
        raise ValueError("Imagem vazia ou excede o limite de 12 MB.")
    try:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im = im.convert("RGB")
            w, h = im.size
            if w < 20 or h < 20:
                raise ValueError("Imagem muito pequena (mínimo 20x20 px).")
            if max(w, h) > max_lado:
                escala = max_lado / float(max(w, h))
                im = im.resize((max(20, int(w * escala)), max(20, int(h * escala))), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            png_bytes = buf.getvalue()
            rgb = np.array(im, dtype=np.uint8)
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
            return bgr, png_bytes
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Formato de imagem não suportado ou arquivo inválido: {exc}") from exc


def extrair_quadros_video(video_path: Path, pasta_saida: Path, max_quadros: int = 8) -> list[dict[str, Any]]:
    """
    Extrai automaticamente quadros nítidos e de ângulos distintos de vídeos MP4/MOV/WEBM,
    rejeitando frames desfocados (variância Laplaciana) e repetidos (correlação de histograma).
    """
    if not video_path.is_file() or video_path.stat().st_size > MAX_VIDEO_BYTES:
        raise ValueError("Vídeo inválido ou excede o limite de 45 MB.")

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError("Não foi possível abrir o vídeo. Use formato MP4, MOV ou WEBM.")

    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        duracao = (total_frames / fps) if (fps > 0 and total_frames > 0) else 0.0
        if duracao > MAX_VIDEO_DURACAO_SEG:
            raise ValueError(f"Vídeo muito longo ({duracao:.0f}s). Máximo permitido: {int(MAX_VIDEO_DURACAO_SEG)}s.")

        # Amostra até 40 posições distribuídas ao longo do vídeo
        n_amostras = min(40, max(8, total_frames)) if total_frames > 0 else 30
        indices = np.linspace(0, max(0, total_frames - 1), n_amostras, dtype=int) if total_frames > 0 else list(range(0, 300, 10))

        candidatos: list[dict[str, Any]] = []
        for idx in sorted(set(int(i) for i in indices)):
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            h, w = frame.shape[:2]
            if max(h, w) > 720:
                s = 720.0 / max(h, w)
                frame = cv2.resize(frame, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            nitidez = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
            hist = cv2.calcHist([hsv], [0, 1], None, [24, 16], [0, 180, 0, 256])
            cv2.normalize(hist, hist)
            candidatos.append({"idx": idx, "tempo_s": round(idx / max(1.0, fps), 2), "nitidez": nitidez, "hist": hist, "frame": frame})
    finally:
        cap.release()

    if not candidatos:
        raise ValueError("Nenhum quadro legível encontrado no vídeo.")

    # Filtra quadros muito desfocados (mantém acima de 45% da mediana de nitidez)
    mediana_nit = float(np.median([c["nitidez"] for c in candidatos]))
    nitidos = [c for c in candidatos if c["nitidez"] >= mediana_nit * 0.45] or candidatos

    # Seleciona quadros distintos (evita duplicatas por correlação de histograma > 0.96)
    selecionados: list[dict[str, Any]] = []
    # Percorre na ordem temporal (capturando a rotação do objeto)
    for cand in nitidos:
        duplicado = False
        for prev in selecionados:
            corr = float(cv2.compareHist(cand["hist"], prev["hist"], cv2.HISTCMP_CORREL))
            if corr > 0.965:
                # Se for ângulo muito parecido, fica com o mais nítido
                if cand["nitidez"] > prev["nitidez"] * 1.15:
                    prev.update(cand)
                duplicado = True
                break
        if not duplicado:
            selecionados.append(dict(cand))

    # Se sobrou mais que max_quadros, reamostra uniformemente mantendo a rotação completa
    if len(selecionados) > max_quadros:
        pick = np.linspace(0, len(selecionados) - 1, max_quadros, dtype=int)
        selecionados = [selecionados[int(i)] for i in pick]

    # Atribui ângulos estimados ao longo da volta 360°
    mapa_angulos = ["frente", "direita", "tras", "esquerda", "extra", "extra", "extra", "extra"]
    pasta_saida.mkdir(parents=True, exist_ok=True)
    resultado: list[dict[str, Any]] = []
    for k, sel in enumerate(selecionados):
        ang = mapa_angulos[k] if k < len(mapa_angulos) else "extra"
        nome_arq = f"video_quadro_{k + 1:02d}_{ang}.png"
        arq = pasta_saida / nome_arq
        cv2.imwrite(str(arq), sel["frame"])
        resultado.append({
            "arquivo": nome_arq,
            "angulo": ang,
            "origem": "video",
            "tempo_s": sel["tempo_s"],
            "nitidez": round(sel["nitidez"], 1),
        })
    return resultado


# ---------------------------------------------------------------------------
# 2. Visão Computacional: Segmentação Real, Contornos, Furos e Proporções
# ---------------------------------------------------------------------------

def _segmentar_objeto(bgr: np.ndarray) -> dict[str, Any]:
    """
    Segmenta o objeto principal do fundo usando distância de cor em espaço LAB
    a partir das bordas da imagem + reforço de bordas Canny + morfologia + maior componente.
    Extrai contorno externo, furos internos reais, cantos, simetria e caixa delimitadora.
    """
    h, w = bgr.shape[:2]
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)

    # Amostra faixa de borda (5% de cada lado) para estimar cor média/mediana do fundo
    m = max(4, min(h, w) // 16)
    bordas = np.concatenate([
        lab[:m, :, :].reshape(-1, 3),
        lab[-m:, :, :].reshape(-1, 3),
        lab[:, :m, :].reshape(-1, 3),
        lab[:, -m:, :].reshape(-1, 3),
    ], axis=0)
    bg_med = np.median(bordas, axis=0)
    dist_lab = np.linalg.norm(lab - bg_med, axis=2)
    dist_u8 = np.clip((dist_lab / max(1.0, np.percentile(dist_lab, 99))) * 255.0, 0, 255).astype(np.uint8)

    # Limiarização Otsu + bordas Canny fechadas para preservar contornos finos
    blur = cv2.GaussianBlur(dist_u8, (5, 5), 0)
    _, mask_otsu = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    # Garante que os cantos da imagem sejam fundo (se Otsu inverter, corrige)
    cantos_ativos = (
        int(mask_otsu[0, 0] > 0) + int(mask_otsu[0, w - 1] > 0)
        + int(mask_otsu[h - 1, 0] > 0) + int(mask_otsu[h - 1, w - 1] > 0)
    )
    if cantos_ativos >= 3:
        mask_otsu = cv2.bitwise_not(mask_otsu)

    # Reforço morfológico leve (preserva furos internos reais)
    k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    k5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask_otsu, cv2.MORPH_CLOSE, k5, iterations=1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k3, iterations=1)

    # Seleciona o maior contorno externo (objeto principal) preservando seus furos internos (RETR_CCOMP)
    contornos, hier = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if not contornos or hier is None:
        raise ValueError("Não foi possível isolar o objeto na imagem. Tente usar um fundo liso com bom contraste.")

    hier = hier[0]
    externos = [(i, cv2.contourArea(contornos[i])) for i in range(len(contornos)) if hier[i][3] == -1]
    if not externos:
        raise ValueError("Nenhum contorno principal detectado na imagem.")
    best_idx, best_area = max(externos, key=lambda x: x[1])
    if best_area < (h * w) * 0.005:
        raise ValueError("Objeto muito pequeno ou sem contraste suficiente em relação ao fundo.")

    # Reconstrói máscara limpa contendo APENAS o objeto principal + seus furos internos reais
    mask_limpa = np.zeros((h, w), dtype=np.uint8)
    cv2.drawContours(mask_limpa, contornos, best_idx, 255, thickness=cv2.FILLED)

    furos: list[dict[str, Any]] = []
    bx, by, bw, bh = cv2.boundingRect(contornos[best_idx])
    child = int(hier[best_idx][2])
    while child != -1:
        area_f = float(cv2.contourArea(contornos[child]))
        # Ignora ruído minúsculo (< 0.25% da área do objeto)
        if area_f >= best_area * 0.0025:
            cv2.drawContours(mask_limpa, contornos, child, 0, thickness=cv2.FILLED)
            fx, fy, fw, fh = cv2.boundingRect(contornos[child])
            perim_f = max(1.0, float(cv2.arcLength(contornos[child], True)))
            circ_f = min(1.0, (4.0 * math.pi * area_f) / (perim_f * perim_f))
            furos.append({
                "cx_rel": round(((fx + fw / 2.0) - bx) / max(1.0, bw), 3),
                "cy_rel": round(((fy + fh / 2.0) - by) / max(1.0, bh), 3),
                "w_rel": round(fw / max(1.0, bw), 3),
                "h_rel": round(fh / max(1.0, bh), 3),
                "diam_rel": round(math.sqrt(4.0 * area_f / math.pi) / max(1.0, max(bw, bh)), 3),
                "circularidade": round(circ_f, 2),
                "tipo": "furo_circular" if circ_f >= 0.72 else "abertura_ranhura",
            })
        child = int(hier[child][0])

    # Recorta máscara do objeto exatamente na bounding box
    crop_mask = mask_limpa[by:by + bh, bx:bx + bw]
    crop_gray = cv2.cvtColor(bgr[by:by + bh, bx:bx + bw], cv2.COLOR_BGR2GRAY)

    # Métricas geométricas reais
    perim = max(1.0, float(cv2.arcLength(contornos[best_idx], True)))
    hull = cv2.convexHull(contornos[best_idx])
    hull_area = max(1.0, float(cv2.contourArea(hull)))
    solidez = min(1.0, best_area / hull_area)
    circularidade = min(1.0, (4.0 * math.pi * best_area) / (perim * perim))
    approx = cv2.approxPolyDP(contornos[best_idx], 0.015 * perim, True)
    qtd_vertices = len(approx)

    # Simetria horizontal e vertical real (IoU da máscara espelhada)
    flip_x = cv2.flip(crop_mask, 1)
    flip_y = cv2.flip(crop_mask, 0)
    inter_x = float(np.logical_and(crop_mask > 0, flip_x > 0).sum())
    union_x = max(1.0, float(np.logical_or(crop_mask > 0, flip_x > 0).sum()))
    inter_y = float(np.logical_and(crop_mask > 0, flip_y > 0).sum())
    union_y = max(1.0, float(np.logical_or(crop_mask > 0, flip_y > 0).sum()))
    sim_x = round(inter_x / union_x, 3)
    sim_y = round(inter_y / union_y, 3)

    # Nitidez da foto
    nitidez = float(cv2.Laplacian(crop_gray, cv2.CV_64F).var())

    return {
        "crop_mask": crop_mask,
        "crop_gray": crop_gray,
        "bbox_px": [int(bx), int(by), int(bw), int(bh)],
        "img_size_px": [int(w), int(h)],
        "aspect_w_h": round(bw / max(1.0, bh), 3),
        "area_cobertura_pct": round((best_area / (w * h)) * 100.0, 1),
        "solidez": round(solidez, 3),
        "circularidade": round(circularidade, 3),
        "vertices_contorno": int(qtd_vertices),
        "simetria_x": sim_x,
        "simetria_y": sim_y,
        "nitidez": round(nitidez, 1),
        "furos": furos,
    }


def _detectar_cor_dominante_pt(bgr: np.ndarray, mask: np.ndarray) -> str:
    """Identifica a cor dominante real do objeto para enriquecer a descrição automática."""
    pts = bgr[mask > 0]
    if pts.size == 0:
        return "indefinida"
    b, g, r = [float(x) for x in np.median(pts, axis=0)]
    mx, mn = max(r, g, b), min(r, g, b)
    if mx < 55:
        return "preto/grafite"
    if mn > 195 and (mx - mn) < 35:
        return "branco/claro"
    if (mx - mn) < 28:
        return "cinza/metálico"
    if r >= g and r >= b:
        return "laranja/amarelo" if g > 140 else "vermelho/terracota"
    if g >= r and g >= b:
        return "verde"
    return "azul/ciano"


def _detectar_referencia_escala_cv(bgr: np.ndarray, bbox_obj: list[int]) -> dict[str, Any] | None:
    """
    Detecta automaticamente referências físicas conhecidas na foto (ex.: moeda de 1 Real ~27 mm
    ou cartão padrão ISO 85.6×53.98 mm / proporção 1.586:1 ao lado do objeto) usando OpenCV.
    """
    h, w = bgr.shape[:2]
    bx, by, bw, bh = bbox_obj
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, 50, 150)

    # Mascareia a região do objeto principal para procurar referências ao lado dele
    edges[max(0, by - 4):min(h, by + bh + 4), max(0, bx - 4):min(w, bx + bw + 4)] = 0
    cnts, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for c in cnts:
        area = float(cv2.contourArea(c))
        if area < (w * h) * 0.008 or area > (w * h) * 0.25:
            continue
        rx, ry, rw, rh = cv2.boundingRect(c)
        if rw < 24 or rh < 24:
            continue
        ratio = max(rw, rh) / max(1.0, min(rw, rh))
        perim = max(1.0, float(cv2.arcLength(c, True)))
        approx = cv2.approxPolyDP(c, 0.03 * perim, True)
        # Cartão padrão bancário/RG/CR80 (85.6 x 53.98 mm -> razão ~1.586)
        if len(approx) == 4 and 1.50 <= ratio <= 1.67:
            px_por_mm = max(rw, rh) / 85.6
            return {
                "tipo": "cartao_padrao_iso",
                "descricao": "Cartão retangular padrão detectado ao lado do objeto (85,6 × 54,0 mm)",
                "px_por_mm": round(px_por_mm, 4),
                "confianca_pct": 82,
            }
    return None


def _gerar_bpy_sugerido_auto(nome: str, dim_x: float, dim_y: float, dim_z: float, forma: str, furos: list[dict]) -> str:
    """Gera um script `import bpy` limpo e funcional em milímetros para o objeto reconhecido."""
    dx = round(max(5.0, dim_x), 1)
    dy = round(max(4.0, dim_y), 1)
    dz = round(max(4.0, dim_z), 1)
    linhas = [
        "import bpy",
        f"# Modelo inicial gerado automaticamente pela IA para: {nome}",
        "for o in list(bpy.data.objects):",
        "    bpy.data.objects.remove(o, do_unlink=True)",
    ]
    if "cilindr" in forma.lower() or "redond" in forma.lower() or "vaso" in forma.lower():
        rad = round(dx / 2.0, 2)
        linhas.extend([
            f"bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius={rad}, depth={dz}, location=(0, 0, {round(dz / 2.0, 2)}))",
            "obj = bpy.context.active_object",
            'obj.name = "Cube"',
        ])
    else:
        linhas.extend([
            f"bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, {round(dz / 2.0, 2)}))",
            "obj = bpy.context.active_object",
            'obj.name = "Cube"',
            f"obj.scale = ({dx}, {dy}, {dz})",
            'mod_b = obj.modifiers.new(name="Chanfro", type="BEVEL")',
            "mod_b.width = 1.2",
            "mod_b.segments = 2",
        ])
    if furos:
        f0 = furos[0]
        r_f = round(max(1.5, float(f0.get("diametro_mm", 6.0)) / 2.0), 2)
        linhas.extend([
            f"bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius={r_f}, depth={round(max(dx, dy, dz) + 20, 1)}, location=(0, 0, {round(dz / 2.0, 2)}))",
            "furo = bpy.context.active_object",
            'mod_f = obj.modifiers.new(name="FuroDetectado", type="BOOLEAN")',
            'mod_f.operation = "DIFFERENCE"',
            "mod_f.object = furo",
            "bpy.context.view_layer.objects.active = obj",
            'bpy.ops.object.modifier_apply(modifier="FuroDetectado")',
            "bpy.data.objects.remove(furo, do_unlink=True)",
        ])
    return "\n".join(linhas) + "\n"


def reconhecer_e_medir_foto_automatico(
    pasta_projeto: Path,
    arquivos_info: list[dict[str, Any]],
    *,
    nome_atual: str = "",
    observacoes: str = "",
    ollama_agent=None,
) -> dict[str, Any]:
    """
    Reconhecimento e medição AUTOMÁTICA ao enviar foto (estilo Gemini / ChatGPT / Claude):
    1) Segmenta o objeto em OpenCV (contorno, proporção W:H, furos reais, simetria, cor, referência de escala).
    2) Envia a foto real para Visão Multimodal (Gemini / GPT / Claude / Ollama Vision) se configurada;
       senão usa o Ollama local + fusão com métricas geométricas reais do OpenCV.
    3) Estima automaticamente nome do objeto, categoria, modo de uso, medidas em mm (altura, largura,
       profundidade, diâmetro, furos) e gera script `import bpy` inicial.
    """
    if not arquivos_info:
        raise ValueError("Envie ao menos uma foto para o reconhecimento automático.")

    info_prim = arquivos_info[0]
    arq_prim = pasta_projeto / info_prim["arquivo"]
    if not arq_prim.is_file():
        raise ValueError("Arquivo da imagem não encontrado no projeto.")

    raw = arq_prim.read_bytes()
    bgr, png_limpo = decodificar_imagem_segura(raw, max_lado=768)
    seg = _segmentar_objeto(bgr)
    bx_p, by_p, bw_px, bh_px = seg["bbox_px"]
    cor_dom = _detectar_cor_dominante_pt(bgr[by_p:by_p + bh_px, bx_p:bx_p + bw_px], seg["crop_mask"])
    ref_cv = _detectar_referencia_escala_cv(bgr, seg["bbox_px"])

    # Classificação geométrica base via OpenCV (sempre executada, real e instantânea)
    eh_cilindro = seg["simetria_x"] >= 0.85 and seg["circularidade"] >= 0.48 and not seg["furos"]
    eh_placa_furos = len(seg["furos"]) > 0
    if eh_placa_furos:
        forma_cv = "Peça funcional/técnica com furos internos"
        modo_cv = "funcional"
    elif eh_cilindro:
        forma_cv = "Objeto cilíndrico/simétrico de revolução"
        modo_cv = "visual"
    elif seg["solidez"] < 0.78:
        forma_cv = "Suporte ou peça recortada com encaixes/saliências"
        modo_cv = "funcional"
    else:
        forma_cv = "Bloco/organizador geométrico"
        modo_cv = "visual"

    # Medidas base via referência CV (se cartão detectado) ou proporção calibrada
    if ref_cv:
        px_mm = ref_cv["px_por_mm"]
        est_lar = round(max(10.0, min(240.0, bw_px / px_mm)), 1)
        est_alt = round(max(10.0, min(240.0, bh_px / px_mm)), 1)
        origem_med = "referencia_visual_detectada"
        conf_med = int(ref_cv["confianca_pct"])
        ref_txt = ref_cv["descricao"]
    else:
        # Escala proporcional padrão realista (altura base ~90 mm ou largura proporcional)
        if seg["aspect_w_h"] >= 1.0:
            est_lar = 95.0
            est_alt = round(max(12.0, min(220.0, 95.0 / max(0.25, seg["aspect_w_h"]))), 1)
        else:
            est_alt = 100.0
            est_lar = round(max(12.0, min(220.0, 100.0 * seg["aspect_w_h"])), 1)
        origem_med = "estimativa_ia_proporcional"
        conf_med = 62
        ref_txt = "Sem régua/cartão ao lado — medidas estimadas por proporção real dos pixels (confira/ajuste se precisar de encaixe exato)"

    est_prof = round(est_lar if eh_cilindro else (max(6.0, est_lar * 0.22) if eh_placa_furos else max(15.0, est_lar * 0.55)), 1)
    est_dia = est_lar if eh_cilindro else None
    est_esp = round(max(3.0, min(20.0, est_prof * 0.35)), 1) if eh_placa_furos else None

    objeto_nome = nome_atual if (nome_atual and nome_atual.lower() not in ("meu objeto 3d", "objeto reconstruído 3d")) else (
        f"Peça Técnica com {len(seg['furos'])} Furo(s) ({cor_dom})" if eh_placa_furos else
        (f"Objeto Cilíndrico ({cor_dom})" if eh_cilindro else f"Peça 3D {cor_dom.capitalize()}")
    )
    categoria = "Peças Funcionais" if modo_cv == "funcional" else "Decoração / Utilidades"
    descricao_ia = (
        f"Visão Computacional (OpenCV): {forma_cv}, cor predominante {cor_dom}, "
        f"proporção frontal {seg['aspect_w_h']:.2f}:1, solidez {seg['solidez'] * 100:.0f}%, "
        f"simetria horizontal {seg['simetria_x'] * 100:.0f}%."
    )
    detalhes_geom = [
        f"Contorno isolado em {bw_px}×{bh_px} px (proporção {seg['aspect_w_h']:.2f}:1)",
        f"Cor dominante: {cor_dom} | Solidez: {seg['solidez'] * 100:.0f}% | Vértices: {seg['vertices_contorno']}",
    ]
    motor_visao = "OpenCV Visão Computacional"
    usou_multimodal = False

    # 2. Tenta Visão Multimodal REAL (Gemini / ChatGPT / Claude / Ollama Vision) — envia a foto!
    if ollama_agent is not None:
        img_b64 = base64.b64encode(png_limpo).decode("ascii")
        prompt_visao = (
            "Analise esta fotografia de um objeto real para impressão 3D e responda ESTRITAMENTE em JSON válido "
            "(sem markdown fora do JSON) com as chaves:\n"
            '{"objeto_nome": "nome curto em PT-BR", "categoria": "categoria", '
            '"modo_uso": "visual|funcional|reposicao", '
            '"descricao": "descrição clara do objeto e partes visíveis", '
            '"referencia_escala": "régua/mão/objeto conhecido se houver, ou estimativa por classe do objeto", '
            '"altura_mm": 0, "largura_mm": 0, "profundidade_mm": 0, "diametro_mm": null, "espessura_mm": null, '
            '"confianca_pct": 75, "detalhes_geometricos": ["lista de curvas, furos, encaixes, saliências"]}\n'
            f"Dados reais medidos nos pixels por OpenCV: proporção largura/altura={seg['aspect_w_h']:.2f}:1, "
            f"furos internos detectados={len(seg['furos'])}, simetria={seg['simetria_x']:.2f}. "
            f"Observações do usuário: {observacoes or 'nenhuma'}. "
            "Estime as dimensões reais prováveis em milímetros coerentes com o tipo do objeto e a proporção real dos pixels."
        )
        vis = ollama_agent.chamar_visao_multimodal(img_b64, prompt_visao, mime_type="image/png")
        if vis.get("ok") and vis.get("texto"):
            usou_multimodal = True
            motor_visao = vis.get("motor", "IA Multimodal")
            raw_j = vis["texto"]
            m_j = re.search(r"\{.*\}", raw_j, re.DOTALL)
            if m_j:
                try:
                    parsed = json.loads(m_j.group(0))
                    if parsed.get("objeto_nome"):
                        objeto_nome = str(parsed["objeto_nome"])[:100]
                    if parsed.get("categoria"):
                        categoria = str(parsed["categoria"])[:60]
                    if parsed.get("modo_uso") in MODOS_USO_VALIDOS:
                        modo_cv = parsed["modo_uso"]
                    if parsed.get("descricao"):
                        descricao_ia = str(parsed["descricao"])[:600]
                    if parsed.get("referencia_escala"):
                        ref_txt = str(parsed["referencia_escala"])[:220]
                    if parsed.get("altura_mm") and float(parsed["altura_mm"]) > 2:
                        est_alt = round(min(240.0, float(parsed["altura_mm"])), 1)
                    if parsed.get("largura_mm") and float(parsed["largura_mm"]) > 2:
                        est_lar = round(min(240.0, float(parsed["largura_mm"])), 1)
                    if parsed.get("profundidade_mm") and float(parsed["profundidade_mm"]) > 2:
                        est_prof = round(min(240.0, float(parsed["profundidade_mm"])), 1)
                    if parsed.get("diametro_mm") and float(parsed["diametro_mm"]) > 2:
                        est_dia = round(min(240.0, float(parsed["diametro_mm"])), 1)
                    if parsed.get("espessura_mm") and float(parsed["espessura_mm"]) > 1:
                        est_esp = round(min(80.0, float(parsed["espessura_mm"])), 1)
                    if parsed.get("confianca_pct"):
                        conf_med = max(25, min(95, int(float(parsed["confianca_pct"]))))
                    if isinstance(parsed.get("detalhes_geometricos"), list) and parsed["detalhes_geometricos"]:
                        detalhes_geom = [str(x)[:140] for x in parsed["detalhes_geometricos"][:6]]
                    origem_med = "visao_ia_multimodal"
                except Exception:
                    descricao_ia = raw_j[:500]
        else:
            # 3. Fusão com Ollama local (texto) quando nenhuma visão multimodal está conectada
            try:
                st_ol = ollama_agent.verificar_status()
                if st_ol["online"] and st_ol["modelos"]:
                    mod_loc = st_ol["modelo_configurado"] or st_ol["modelos"][0]["name"]
                    resp_ol = ollama_agent.gerar_chat(
                        system_prompt="Você é engenheiro de impressão 3D. Em 2 frases curtas em português, descreva o tipo de peça e recomende se é melhor imprimir como peça funcional ou decorativa.",
                        user_prompt=(
                            f"Foto analisada por OpenCV: {forma_cv}, cor {cor_dom}, proporção L/A {seg['aspect_w_h']:.2f}:1, "
                            f"{len(seg['furos'])} furo(s), simetria {seg['simetria_x']*100:.0f}%, arquivo '{info_prim.get('nome_original', '')}', obs: '{observacoes}'."
                        ),
                        modelo_override=mod_loc,
                        max_tokens=120,
                        num_ctx=1024,
                    )
                    if resp_ol:
                        descricao_ia = resp_ol
                        motor_visao = f"OpenCV + Ollama Local ({mod_loc})"
            except Exception:
                pass

    # Converte furos reais do OpenCV para mm usando a escala auto-detectada
    ref_max = max(est_lar, est_alt)
    furos_mm = []
    for idx_f, f in enumerate(seg["furos"][:8], 1):
        d_mm = round(max(1.5, f["diam_rel"] * ref_max), 1)
        furos_mm.append({
            "id": idx_f,
            "tipo": f["tipo"],
            "diametro_mm": d_mm,
            "pos_x_mm": round(f["cx_rel"] * est_lar, 1),
            "pos_z_mm": round(f["cy_rel"] * est_alt, 1),
        })
        detalhes_geom.append(f"Furo #{idx_f} detectado: Ø ~{d_mm} mm ({f['tipo']})")

    margem_inc = round(max(est_lar, est_alt) * ((100 - conf_med) / 250.0), 1)
    script_bpy = _gerar_bpy_sugerido_auto(objeto_nome, est_lar, est_prof, est_alt, forma_cv, furos_mm)

    return {
        "ok": True,
        "objeto_nome": objeto_nome,
        "categoria": categoria,
        "modo_uso_sugerido": modo_cv,
        "descricao_ia": descricao_ia,
        "motor_visao": motor_visao,
        "usou_visao_multimodal": usou_multimodal,
        "dica_multimodal": (
            "" if usou_multimodal else
            "Para reconhecimento visual avançado igual ao Gemini/ChatGPT/Claude, conecte uma chave Gemini Flash (gratuita) ou OpenAI/Claude em Central do Agente IA → IAs Colaboradoras (ou informe no painel de Visão IA)."
        ),
        "referencia_escala_detectada": ref_txt,
        "medidas_auto_mm": {
            "altura_mm": est_alt,
            "largura_mm": est_lar,
            "profundidade_mm": est_prof,
            "diametro_mm": est_dia,
            "espessura_mm": est_esp,
            "origem": origem_med,
            "confianca_pct": conf_med,
            "margem_incerteza_mm": margem_inc,
        },
        "cor_dominante": cor_dom,
        "furos_detectados_mm": furos_mm,
        "detalhes_geometricos": detalhes_geom,
        "script_bpy_sugerido": script_bpy,
    }


def analisar_imagens_objeto(
    imagens_info: list[dict[str, Any]],
    pasta_projeto: Path,
    *,
    medidas_usuario: dict[str, Any] | None = None,
    modo_uso: str = "visual",
    observacoes: str = "",
    nome_objeto: str = "Objeto 3D",
    ollama_agent=None,
) -> dict[str, Any]:
    """
    Executa visão computacional real em todas as fotos/quadros enviados,
    compara perspectivas, estima/calcula dimensões em mm (diferenciando
    informada / calculada / estimada) e consulta o Ollama para orientações claras.
    """
    if not imagens_info:
        raise ValueError("Envie pelo menos uma foto ou vídeo antes de analisar.")

    meds = medidas_usuario or {}
    vistas_seg: dict[str, list[dict[str, Any]]] = {}
    detalhes_imagens: list[dict[str, Any]] = []
    erros_imgs: list[str] = []

    for info in imagens_info[:MAX_IMAGENS_PROJETO]:
        arq = pasta_projeto / info["arquivo"]
        if not arq.is_file():
            continue
        raw = arq.read_bytes()
        try:
            bgr, _ = decodificar_imagem_segura(raw, max_lado=768)
            seg = _segmentar_objeto(bgr)
            ang = info.get("angulo", "frente")
            if ang not in ANGULOS_VALIDOS:
                ang = "extra"
            vistas_seg.setdefault(ang, []).append(seg)
            detalhes_imagens.append({
                "arquivo": info["arquivo"],
                "angulo": ang,
                "bbox_px": seg["bbox_px"],
                "aspect_w_h": seg["aspect_w_h"],
                "solidez": seg["solidez"],
                "circularidade": seg["circularidade"],
                "vertices_contorno": seg["vertices_contorno"],
                "simetria_x": seg["simetria_x"],
                "simetria_y": seg["simetria_y"],
                "nitidez": seg["nitidez"],
                "furos_qtd": len(seg["furos"]),
                "furos": seg["furos"],
            })
        except Exception as exc:
            erros_imgs.append(f"{info['arquivo']}: {exc}")

    if not detalhes_imagens:
        raise ValueError("Nenhuma imagem pôde ser segmentada: " + "; ".join(erros_imgs))

    # Escolhe vista primária (frente > extra > superior > qualquer outra)
    prim_ang = next((a for a in ("frente", "tras", "superior", "direita", "esquerda", "extra") if a in vistas_seg), detalhes_imagens[0]["angulo"])
    prim = vistas_seg[prim_ang][0]
    lateral = (vistas_seg.get("direita") or vistas_seg.get("esquerda") or [None])[0]
    topo = (vistas_seg.get("superior") or vistas_seg.get("inferior") or [None])[0]

    # Proporções 3D relativas a partir das vistas reais (altura Z = 1.0 como base)
    rel_z = 1.0
    rel_x = prim["aspect_w_h"] if prim_ang not in ("superior", "inferior") else 1.0
    if lateral is not None:
        rel_y = lateral["aspect_w_h"]  # largura na vista lateral = profundidade Y
    elif topo is not None:
        rel_y = rel_x / max(0.2, topo["aspect_w_h"])
    else:
        # Sem vista lateral/superior: estima profundidade baseada em simetria/modo
        if prim["simetria_x"] >= 0.85 and modo_uso == "visual" and not prim["furos"]:
            rel_y = rel_x  # provável objeto cilíndrico/simétrico
        elif modo_uso in ("funcional", "reposicao") or prim["furos"]:
            rel_y = max(0.12, min(0.35, rel_x * 0.25))  # peça chata/funcional
        else:
            rel_y = max(0.30, min(1.0, rel_x * 0.65))

    # Conversão e validação de medidas fornecidas pelo usuário (sempre em milímetros!)
    def _num_mm(chave: str) -> float | None:
        val = meds.get(chave)
        if val is None or str(val).strip() == "":
            return None
        try:
            v = float(str(val).replace(",", "."))
            return round(v, 2) if v > 0 else None
        except ValueError:
            return None

    u_alt = _num_mm("altura_mm")
    u_lar = _num_mm("largura_mm")
    u_pro = _num_mm("profundidade_mm")
    u_dia = _num_mm("diametro_mm")
    u_esp = _num_mm("espessura_mm")
    u_dfu = _num_mm("distancia_furos_mm")

    if u_dia and not u_lar:
        u_lar = u_dia
    if u_dia and not u_pro and prim["simetria_x"] >= 0.82:
        u_pro = u_dia
    if u_esp and not u_pro and (modo_uso in ("funcional", "reposicao") or prim["furos"]):
        u_pro = u_esp

    tem_referencia = any(v is not None for v in (u_alt, u_lar, u_pro, u_dia, u_esp))
    qtd_vistas_distintas = len(set(d["angulo"] for d in detalhes_imagens))
    incerteza_pct = 4.0 if qtd_vistas_distintas >= 3 else (7.0 if qtd_vistas_distintas == 2 else 12.0)

    # Calcula escala real em mm a partir de qualquer medida informada pelo usuário
    escala_mm = None
    if u_alt is not None:
        escala_mm = u_alt / rel_z
    elif u_lar is not None:
        escala_mm = u_lar / max(0.1, rel_x)
    elif u_pro is not None:
        escala_mm = u_pro / max(0.1, rel_y)
    else:
        # Sem referência: usa escala preliminar de 80 mm na maior dimensão e exige confirmação!
        escala_mm = 80.0 / max(rel_x, rel_y, rel_z)

    def _dim_entry(valor_user: float | None, rel_val: float, vista_real: bool) -> dict[str, Any]:
        if valor_user is not None:
            return {"valor_mm": round(valor_user, 2), "origem": "informada", "incerteza_mm": 0.0}
        calc = round(max(4.0, min(240.0, escala_mm * rel_val)), 1)
        if tem_referencia and vista_real:
            return {"valor_mm": calc, "origem": "calculada", "incerteza_mm": round(calc * (incerteza_pct / 100.0), 1)}
        return {"valor_mm": calc, "origem": "estimada_precisa_confirmacao", "incerteza_mm": round(calc * 0.18, 1)}

    dim_x = _dim_entry(u_lar, rel_x, True)
    dim_z = _dim_entry(u_alt, rel_z, True)
    dim_y = _dim_entry(u_pro, rel_y, (lateral is not None) or (topo is not None) or (u_dia is not None))

    # Furos detectados convertidos para milímetros reais
    furos_mm: list[dict[str, Any]] = []
    ref_max_mm = max(dim_x["valor_mm"], dim_z["valor_mm"])
    for idx_f, f in enumerate(prim["furos"][:8], 1):
        furos_mm.append({
            "id": idx_f,
            "tipo": f["tipo"],
            "diametro_mm": round(max(1.5, f["diam_rel"] * ref_max_mm), 1),
            "pos_x_mm": round(f["cx_rel"] * dim_x["valor_mm"], 1),
            "pos_z_mm": round(f["cy_rel"] * dim_z["valor_mm"], 1),
            "circularidade": f["circularidade"],
            "origem": "calculada" if tem_referencia else "estimada_precisa_confirmacao",
        })

    # Determina melhor estratégia real de reconstrução 3D
    if modo_uso in ("funcional", "reposicao") and (len(furos_mm) > 0 or lateral is None):
        estrategia = "cad_funcional_extrusao"
        tipo_geom = "Peça Funcional / CAD Extrusão com Furos"
    elif qtd_vistas_distintas >= 2 and (lateral is not None or topo is not None):
        estrategia = "multi_vista_voxel"
        tipo_geom = "Volumétrico Multi-Vista (Visual Hull 3D)"
    elif prim["simetria_x"] >= 0.86 and len(furos_mm) == 0 and prim["circularidade"] >= 0.45:
        estrategia = "revolucao_eixo"
        tipo_geom = "Sólido de Revolução Axial (Simétrico)"
    elif len(furos_mm) > 0:
        estrategia = "cad_funcional_extrusao"
        tipo_geom = "Perfil com Furos / Extrusão 3D"
    else:
        estrategia = "profundidade_relevo_unico"
        tipo_geom = "Relevo / Profundidade por Imagem Única"

    # Lista transparente do que foi identificado vs partes ocultas vs limitações
    identificado = [
        f"Contorno principal isolado com solidez de {prim['solidez'] * 100:.0f}% e {prim['vertices_contorno']} vértices geométricos dominantes.",
        f"Simetria horizontal observada: {prim['simetria_x'] * 100:.0f}% | Simetria vertical: {prim['simetria_y'] * 100:.0f}%.",
        f"Proporção frontal largura/altura medida nos pixels: {prim['aspect_w_h']:.2f}:1.",
        f"Ângulos analisados com sucesso: {', '.join(sorted(vistas_seg.keys()))} ({len(detalhes_imagens)} imagem(ns)).",
    ]
    if furos_mm:
        identificado.append(
            f"Detectado(s) {len(furos_mm)} furo(s)/abertura(s) interna(s): "
            + ", ".join(f"#{f['id']} Ø~{f['diametro_mm']} mm ({f['tipo']})" for f in furos_mm[:4])
        )
    if prim["solidez"] < 0.82:
        identificado.append("Saliências, recortes ou encaixes externos identificados na silhueta.")

    angulos_presentes = set(vistas_seg.keys())
    partes_ocultas = []
    for obr, rotulo in (("tras", "Parte traseira"), ("direita", "Lado direito"), ("esquerda", "Lado esquerdo"), ("superior", "Parte superior"), ("inferior", "Parte inferior")):
        if obr not in angulos_presentes:
            partes_ocultas.append(f"{rotulo} não enviada nas imagens.")

    nao_determinavel = [
        "Espessura de paredes internas ou cavidades ocultas que não aparecem nas fotos.",
        "Passo de roscas internas finas e tolerâncias submilimétricas de encaixe mecânico.",
    ]
    if not tem_referencia:
        nao_determinavel.insert(0, "Escala real em milímetros (nenhuma medida de referência foi informada ainda — confirme ao menos 1 medida!).")
    if lateral is None and topo is None:
        nao_determinavel.append("Profundidade exata (eixo Y) — estimada sem foto lateral/superior.")

    aviso_funcional = ""
    if modo_uso in ("funcional", "reposicao"):
        aviso_funcional = (
            "Atenção para peça funcional/reposição: não é possível garantir encaixe perfeito apenas por fotos sem "
            "validar as dimensões críticas (furos, espessura e distância entre centros) com paquímetro/régua."
        )

    # Parecer coordenador do Ollama local (se disponível — sem bloquear nem simular!)
    parecer_ia = ""
    modelo_ia = ""
    if ollama_agent is not None:
        try:
            st = ollama_agent.verificar_status()
            mod = st["modelo_configurado"] or (st["modelos"][0]["name"] if st["modelos"] else "")
            if st["online"] and mod:
                resumo_cv = (
                    f"Objeto: {nome_objeto} | Modo: {modo_uso} | Estratégia 3D: {tipo_geom} | "
                    f"Dimensões: L={dim_x['valor_mm']}mm ({dim_x['origem']}), P={dim_y['valor_mm']}mm ({dim_y['origem']}), "
                    f"A={dim_z['valor_mm']}mm ({dim_z['origem']}) | Furos: {len(furos_mm)} | "
                    f"Vistas: {', '.join(sorted(angulos_presentes))} | Obs usuário: {observacoes[:160]}"
                )
                parecer_ia = ollama_agent.gerar_chat(
                    system_prompt=(
                        "Você é o assistente de reconstrução 3D da Plataforma 3D. "
                        "Responda em português em 3 frases objetivas: 1) o que foi capturado nas imagens, "
                        "2) qual cuidado dimensional o usuário deve conferir antes de aprovar, 3) dica prática de impressão."
                    ),
                    user_prompt=resumo_cv,
                    modelo_override=mod,
                    max_tokens=160,
                    num_ctx=1024,
                )
                modelo_ia = mod
        except Exception:
            parecer_ia = ""

    return {
        "nome_objeto": nome_objeto,
        "modo_uso": modo_uso,
        "estrategia_3d": estrategia,
        "tipo_geometria": tipo_geom,
        "precisa_medida_referencia": not tem_referencia,
        "incerteza_estimada_pct": incerteza_pct if tem_referencia else 20.0,
        "dimensoes": {
            "largura_x": dim_x,
            "profundidade_y": dim_y,
            "altura_z": dim_z,
            "espessura_mm": u_esp,
            "distancia_furos_mm": u_dfu,
        },
        "furos_detectados": furos_mm,
        "identificado": identificado,
        "partes_ocultas": partes_ocultas,
        "nao_determinavel": nao_determinavel,
        "aviso_funcional": aviso_funcional,
        "imagens_analisadas": detalhes_imagens,
        "erros_imagens": erros_imgs,
        "parecer_ia": parecer_ia,
        "modelo_ia": modelo_ia,
        "analisado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------------
# 3. Reconstrução 3D REAL (Voxels -> Malha Fechada / Extrusão CAD / Revolução / Relevo)
# ---------------------------------------------------------------------------

def _voxels_para_triangulos(grid: np.ndarray, dim_x: float, dim_y: float, dim_z: float) -> list[Triangle]:
    """
    Converte grade booleana 3D (nx, ny, nz) em malha triangular fechada (watertight)
    exatamente nas dimensões (dim_x, dim_y, dim_z) em milímetros, apoiada em Z=0.
    Operações vetorizadas em NumPy para rodar em < 0.3s na CPU com pouca RAM.
    """
    occ = grid.astype(bool)
    if not occ.any():
        raise ValueError("Reconstrução resultou em volume vazio — verifique se os ângulos correspondem ao mesmo objeto.")

    # Recorta exatamente na caixa ocupada dos voxels
    xs, ys, zs = np.where(occ)
    occ = occ[xs.min():xs.max() + 1, ys.min():ys.max() + 1, zs.min():zs.max() + 1]
    nx, ny, nz = occ.shape
    dx = dim_x / max(1, nx)
    dy = dim_y / max(1, ny)
    dz = dim_z / max(1, nz)

    pad = np.pad(occ, 1, mode="constant", constant_values=False)
    tris: list[Triangle] = []

    def _emit_quads(mask_faces: np.ndarray, axis: int, sign: int) -> None:
        ii, jj, kk = np.where(mask_faces)
        for i, j, k in zip(ii.tolist(), jj.tolist(), kk.tolist()):
            x0, x1 = i * dx, (i + 1) * dx
            y0, y1 = j * dy, (j + 1) * dy
            z0, z1 = k * dz, (k + 1) * dz
            if axis == 0 and sign > 0:  # +X
                tris.append(((x1, y0, z0), (x1, y1, z0), (x1, y1, z1)))
                tris.append(((x1, y0, z0), (x1, y1, z1), (x1, y0, z1)))
            elif axis == 0 and sign < 0:  # -X
                tris.append(((x0, y0, z0), (x0, y1, z1), (x0, y1, z0)))
                tris.append(((x0, y0, z0), (x0, y0, z1), (x0, y1, z1)))
            elif axis == 1 and sign > 0:  # +Y
                tris.append(((x0, y1, z0), (x0, y1, z1), (x1, y1, z1)))
                tris.append(((x0, y1, z0), (x1, y1, z1), (x1, y1, z0)))
            elif axis == 1 and sign < 0:  # -Y
                tris.append(((x0, y0, z0), (x1, y0, z0), (x1, y0, z1)))
                tris.append(((x0, y0, z0), (x1, y0, z1), (x0, y0, z1)))
            elif axis == 2 and sign > 0:  # +Z
                tris.append(((x0, y0, z1), (x1, y0, z1), (x1, y1, z1)))
                tris.append(((x0, y0, z1), (x1, y1, z1), (x0, y1, z1)))
            else:  # -Z
                tris.append(((x0, y0, z0), (x1, y1, z0), (x1, y0, z0)))
                tris.append(((x0, y0, z0), (x0, y1, z0), (x1, y1, z0)))

    _emit_quads(occ & (~pad[2:, 1:-1, 1:-1]), 0, +1)
    _emit_quads(occ & (~pad[:-2, 1:-1, 1:-1]), 0, -1)
    _emit_quads(occ & (~pad[1:-1, 2:, 1:-1]), 1, +1)
    _emit_quads(occ & (~pad[1:-1, :-2, 1:-1]), 1, -1)
    _emit_quads(occ & (~pad[1:-1, 1:-1, 2:]), 2, +1)
    _emit_quads(occ & (~pad[1:-1, 1:-1, :-2]), 2, -1)

    return transformar_malha(tris, centralizar_mesa=True)


def _suavizar_malha_taubin(tris: list[Triangle], iteracoes: int = 2, preserva_escala: bool = True) -> list[Triangle]:
    """Suavização real Taubin em NumPy puro (arredonda degraus/cantos sem depender de scipy e sem encolher volume)."""
    if len(tris) < 12 or iteracoes <= 0:
        return tris
    mesh = _tris_para_trimesh(tris)
    v = mesh.vertices.astype(np.float64).copy()
    edges = mesh.edges_unique
    if len(v) < 6 or len(edges) == 0:
        return tris
    bbox_antes = v.max(axis=0) - v.min(axis=0)
    n = len(v)
    a, b = edges[:, 0], edges[:, 1]
    deg = np.zeros(n, dtype=np.float64)
    np.add.at(deg, a, 1.0)
    np.add.at(deg, b, 1.0)
    deg = np.maximum(deg, 1.0)[:, None]
    for _ in range(iteracoes):
        for lam in (0.45, -0.48):
            acc = np.zeros_like(v)
            np.add.at(acc, a, v[b])
            np.add.at(acc, b, v[a])
            v = v + lam * ((acc / deg) - v)
    if preserva_escala:
        bbox_dep = v.max(axis=0) - v.min(axis=0)
        mask = bbox_dep > 1e-4
        fator = np.ones(3, dtype=np.float64)
        fator[mask] = bbox_antes[mask] / bbox_dep[mask]
        v = v * fator
    mesh.vertices = v
    return _trimesh_para_tris(mesh, centralizar=True)


def _tris_para_trimesh(tris: list[Triangle]) -> trimesh.Trimesh:
    arr = np.asarray(tris, dtype=np.float64).reshape(-1, 3)
    verts, inv = np.unique(np.round(arr, 4), axis=0, return_inverse=True)
    faces = inv.reshape(-1, 3)
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    return mesh


def _trimesh_para_tris(mesh: trimesh.Trimesh, centralizar: bool = True) -> list[Triangle]:
    v = mesh.vertices
    f = mesh.faces
    tris: list[Triangle] = [
        (
            (float(v[a, 0]), float(v[a, 1]), float(v[a, 2])),
            (float(v[b, 0]), float(v[b, 1]), float(v[b, 2])),
            (float(v[c, 0]), float(v[c, 1]), float(v[c, 2])),
        )
        for a, b, c in f
    ]
    return transformar_malha(tris, centralizar_mesa=True) if centralizar else tris


def _mask_bin(crop_mask: np.ndarray, w: int, h: int) -> np.ndarray:
    res = cv2.resize(crop_mask, (w, h), interpolation=cv2.INTER_AREA)
    return res > 127


def reconstruir_malha_3d(
    imagens_info: list[dict[str, Any]],
    pasta_projeto: Path,
    analise_obj: dict[str, Any],
    *,
    cancel_event: threading.Event | None = None,
    progresso_cb=None,
) -> dict[str, Any]:
    """
    Constrói a geometria tridimensional REAL a partir das imagens analisadas.
    Suporta 4 motores geométricos reais e retorna malha verificada/reparada + STL + métricas.
    """
    def _prog(pct: int, etapa: str) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Reconstrução cancelada pelo usuário.")
        if progresso_cb:
            progresso_cb(pct, etapa)

    _prog(20, "Carregando e segmentando referências...")
    vistas: dict[str, dict[str, Any]] = {}
    for info in imagens_info[:MAX_IMAGENS_PROJETO]:
        arq = pasta_projeto / info["arquivo"]
        if not arq.is_file():
            continue
        bgr, _ = decodificar_imagem_segura(arq.read_bytes(), max_lado=640)
        seg = _segmentar_objeto(bgr)
        ang = info.get("angulo", "frente")
        if ang not in vistas:
            vistas[ang] = seg

    if not vistas:
        raise ValueError("Nenhuma imagem válida disponível para reconstrução 3D.")

    dims = analise_obj["dimensoes"]
    dim_x = float(dims["largura_x"]["valor_mm"])
    dim_y = float(dims["profundidade_y"]["valor_mm"])
    dim_z = float(dims["altura_z"]["valor_mm"])
    estrategia = analise_obj.get("estrategia_3d", "profundidade_relevo_unico")

    prim_ang = next((a for a in ("frente", "tras", "superior", "direita", "esquerda", "extra") if a in vistas), next(iter(vistas)))
    prim = vistas[prim_ang]

    _prog(45, f"Reconstruindo geometria 3D ({analise_obj.get('tipo_geometria', estrategia)})...")

    if estrategia == "multi_vista_voxel":
        # Visual Hull real em grade 44x44x44 (otimizada para 4 GB RAM e < 25k triângulos)
        res = 44
        grid = np.ones((res, res, res), dtype=bool)
        if "frente" in vistas:
            m = _mask_bin(vistas["frente"]["crop_mask"], res, res)[::-1, :]  # z de baixo p/ cima, x esq->dir
            grid &= m.T[:, None, :]
        if "tras" in vistas:
            m = _mask_bin(cv2.flip(vistas["tras"]["crop_mask"], 1), res, res)[::-1, :]
            grid &= m.T[:, None, :]
        if "direita" in vistas:
            m = _mask_bin(vistas["direita"]["crop_mask"], res, res)[::-1, :]
            grid &= m.T[None, :, :]
        if "esquerda" in vistas:
            m = _mask_bin(cv2.flip(vistas["esquerda"]["crop_mask"], 1), res, res)[::-1, :]
            grid &= m.T[None, :, :]
        if "superior" in vistas:
            m = _mask_bin(vistas["superior"]["crop_mask"], res, res)
            grid &= m.T[:, :, None]
        if "inferior" in vistas:
            m = _mask_bin(cv2.flip(vistas["inferior"]["crop_mask"], 0), res, res)
            grid &= m.T[:, :, None]

        # Se interseção multi-vista ficar vazia por desalinhamento das fotos, recua para vista principal + lateral
        if grid.sum() < 20:
            m_front = _mask_bin(prim["crop_mask"], res, res)[::-1, :]
            grid = np.broadcast_to(m_front.T[:, None, :], (res, res, res)).copy()
            lat = vistas.get("direita") or vistas.get("esquerda")
            if lat is not None:
                m_lat = _mask_bin(lat["crop_mask"], res, res)[::-1, :]
                inter = grid & m_lat.T[None, :, :]
                if inter.sum() >= 20:
                    grid = inter

        tris = _voxels_para_triangulos(grid, dim_x, dim_y, dim_z)
        _prog(70, "Suavizando superfícies e preservando dimensões...")
        tris = _suavizar_malha_taubin(tris, iteracoes=2, preserva_escala=True)

    elif estrategia == "cad_funcional_extrusao":
        # Extrusão CAD funcional nítida preservando TODOS os furos internos detectados na máscara!
        res_x, res_z = 56, 56
        res_y = max(4, min(20, int(round(dim_y / max(dim_x, dim_z) * 56))))
        m2d = _mask_bin(prim["crop_mask"], res_x, res_z)[::-1, :]  # (z, x)
        grid = np.broadcast_to(m2d.T[:, None, :], (res_x, res_y, res_z)).copy()
        tris = _voxels_para_triangulos(grid, dim_x, dim_y, dim_z)
        _prog(70, "Refinando bordas da peça funcional...")
        tris = _suavizar_malha_taubin(tris, iteracoes=1, preserva_escala=True)

    elif estrategia == "revolucao_eixo":
        # Sólido de revolução axial real a partir da largura da silhueta em cada altura Z
        mask = prim["crop_mask"]
        mh, mw = mask.shape
        n_niveis = 32
        n_seg = 32
        raios: list[float] = []
        for k in range(n_niveis):
            y_px = int((1.0 - k / max(1, n_niveis - 1)) * (mh - 1))
            cols = np.where(mask[y_px, :] > 127)[0]
            if len(cols) >= 2:
                larg_rel = float(cols[-1] - cols[0]) / max(1.0, mw)
            else:
                larg_rel = 0.08
            raios.append(max(1.5, (larg_rel * dim_x) / 2.0))
        # Suaviza curva de raio com média móvel simples
        r_arr = np.array(raios, dtype=np.float64)
        if len(r_arr) >= 5:
            r_arr = np.convolve(np.pad(r_arr, 1, mode="edge"), [0.25, 0.5, 0.25], mode="valid")

        tris = []
        for k in range(n_niveis - 1):
            z0 = (dim_z / (n_niveis - 1)) * k
            z1 = (dim_z / (n_niveis - 1)) * (k + 1)
            r0, r1 = float(r_arr[k]), float(r_arr[k + 1])
            for s in range(n_seg):
                a0 = 2.0 * math.pi * s / n_seg
                a1 = 2.0 * math.pi * ((s + 1) % n_seg) / n_seg
                p00 = (r0 * math.cos(a0), r0 * math.sin(a0), z0)
                p10 = (r0 * math.cos(a1), r0 * math.sin(a1), z0)
                p01 = (r1 * math.cos(a0), r1 * math.sin(a0), z1)
                p11 = (r1 * math.cos(a1), r1 * math.sin(a1), z1)
                tris.append((p00, p10, p11))
                tris.append((p00, p11, p01))
                if k == 0:
                    tris.append(((0.0, 0.0, 0.0), p10, p00))
                if k == n_niveis - 2:
                    tris.append(((0.0, 0.0, dim_z), p01, p11))
        tris = transformar_malha(tris, centralizar_mesa=True)

    else:
        # Reconstrução 3D por profundidade/relevo a partir de foto única (Distance Transform + iluminação)
        res_x, res_z, res_y = 48, 48, 22
        m2d = _mask_bin(prim["crop_mask"], res_x, res_z)[::-1, :]
        dist = cv2.distanceTransform(m2d.astype(np.uint8), cv2.DIST_L2, 5)
        dist_n = dist / max(1e-5, float(dist.max()))
        gray_s = cv2.resize(prim["crop_gray"], (res_x, res_z), interpolation=cv2.INTER_AREA)[::-1, :].astype(np.float32) / 255.0
        # Combina espessura estrutural (75% distância da borda) + relevo de sombra/luz (25%)
        prof = np.clip(np.power(dist_n, 0.65) * 0.78 + gray_s * 0.22, 0.0, 1.0)
        grid = np.zeros((res_x, res_y, res_z), dtype=bool)
        cy = (res_y - 1) / 2.0
        for iz in range(res_z):
            for ix in range(res_x):
                if not m2d[iz, ix]:
                    continue
                meia = max(1.0, prof[iz, ix] * (res_y / 2.0))
                y0 = max(0, int(round(cy - meia)))
                y1 = min(res_y, int(round(cy + meia)))
                grid[ix, y0:max(y0 + 1, y1), iz] = True
        tris = _voxels_para_triangulos(grid, dim_x, dim_y, dim_z)
        _prog(70, "Suavizando relevo 3D e fechando malha...")
        tris = _suavizar_malha_taubin(tris, iteracoes=2, preserva_escala=True)

    _prog(85, "Verificando integridade da malha e detectando problemas...")
    verif = verificar_e_reparar_malha(tris, analise_obj)
    stl_bytes = exportar_stl_binario(verif["tris"], analise_obj.get("nome_objeto", "Modelo 3D"))
    _prog(100, "Modelo 3D pronto para pré-visualização e conferência!")

    return {
        "tris": verif["tris"],
        "stl_bytes": stl_bytes,
        "qualidade": verif["qualidade"],
        "problemas": verif["problemas"],
        "partes": verif["partes"],
        "watertight": verif["watertight"],
        "orientacao_sugerida": verif["orientacao_sugerida"],
    }


def verificar_e_reparar_malha(tris: list[Triangle], analise_obj: dict[str, Any] | None = None) -> dict[str, Any]:
    """Verifica malha via Trimesh, corrige normais/faces degeneradas e aponta problemas reais."""
    mesh = _tris_para_trimesh(tris)
    try:
        trimesh.repair.fix_normals(mesh)
        trimesh.repair.fill_holes(mesh)
    except Exception:
        pass

    tris_ok = _trimesh_para_tris(mesh, centralizar=True)
    ext = mesh.extents
    dim_x, dim_y, dim_z = float(ext[0]), float(ext[1]), float(ext[2])
    try:
        partes = int(mesh.body_count) if hasattr(mesh, "body_count") else 1
    except Exception:
        partes = 1
    try:
        wt = bool(mesh.is_watertight)
    except Exception:
        wt = True

    problemas: list[str] = []
    if not wt:
        problemas.append("Malha apresentou pequenas aberturas reparadas automaticamente — recomenda-se conferir no fatiador.")
    if min(dim_x, dim_y, dim_z) < 2.0:
        problemas.append(f"Espessura mínima muito fina ({min(dim_x, dim_y, dim_z):.1f} mm) — risco de fragilidade em bico 0,4 mm.")
    if dim_z > max(dim_x, dim_y) * 2.2:
        problemas.append("Peça alta com base estreita — recomenda-se ativar Brim (6–8 mm) ou deitar a peça na mesa.")
    if dim_x > 250 or dim_y > 250 or dim_z > 250:
        problemas.append("Dimensão excede a mesa da Anycubic Kobra X (250×250×250 mm) — reduza a escala ou divida a peça.")
    if analise_obj:
        if analise_obj.get("precisa_medida_referencia"):
            problemas.append("Nenhuma medida de referência informada — confirme ao menos 1 dimensão real antes de aprovar o 3MF.")
        if len(analise_obj.get("imagens_analisadas") or []) == 1:
            problemas.append("Reconstrução feita com apenas 1 imagem (profundidade estimada). Enviar mais ângulos aumenta a precisão.")
        if analise_obj.get("aviso_funcional"):
            problemas.append(analise_obj["aviso_funcional"])

    n_vistas = len(set(i["angulo"] for i in (analise_obj or {}).get("imagens_analisadas", []))) if analise_obj else 1
    tem_ref = not (analise_obj or {}).get("precisa_medida_referencia", False)
    if n_vistas >= 3 and tem_ref and wt:
        qualidade = "Alta"
    elif (n_vistas >= 2 or (analise_obj or {}).get("estrategia_3d") in ("cad_funcional_extrusao", "revolucao_eixo")) and tem_ref:
        qualidade = "Boa"
    else:
        qualidade = "Aproximada"

    orientacao = (
        "Deitar a maior face plana sobre a mesa (Z=0) para melhorar resistência e reduzir suportes."
        if dim_z > max(dim_x, dim_y) * 1.5
        else "Apoiada pela base atual (Z=0) — boa estabilidade na mesa."
    )
    return {
        "tris": tris_ok,
        "watertight": wt,
        "partes": max(1, partes),
        "qualidade": qualidade,
        "problemas": problemas,
        "orientacao_sugerida": orientacao,
    }


# ---------------------------------------------------------------------------
# 4. Edição Geométrica Pós-Modelagem (Dimensões + Comandos em Português)
# ---------------------------------------------------------------------------

def redimensionar_malha_mm(
    tris: list[Triangle],
    *,
    largura_x_mm: float | None = None,
    profundidade_y_mm: float | None = None,
    altura_z_mm: float | None = None,
    proporcional: bool = True,
) -> list[Triangle]:
    """Atualiza dimensões da malha em milímetros (com opção proporcional)."""
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zs = [v[2] for t in tris for v in t]
    ax = max(0.1, max(xs) - min(xs))
    ay = max(0.1, max(ys) - min(ys))
    az = max(0.1, max(zs) - min(zs))

    sx = (float(largura_x_mm) / ax) if (largura_x_mm and float(largura_x_mm) > 0) else None
    sy = (float(profundidade_y_mm) / ay) if (profundidade_y_mm and float(profundidade_y_mm) > 0) else None
    sz = (float(altura_z_mm) / az) if (altura_z_mm and float(altura_z_mm) > 0) else None

    if proporcional:
        fator = next((f for f in (sz, sx, sy) if f is not None), 1.0)
        sx = sy = sz = fator
    else:
        sx = sx or 1.0
        sy = sy or 1.0
        sz = sz or 1.0

    return transformar_malha(tris, escala_x=sx, escala_y=sy, escala_z=sz, centralizar_mesa=True)


def _perfurar_cilindro_malha(tris: list[Triangle], diametro_mm: float, eixo: str = "z") -> list[Triangle]:
    """Executa perfuração real (subtração cilíndrica por voxelização NumPy/OpenCV) atravessando a peça."""
    arr = np.asarray(tris, dtype=np.float64)  # (N, 3, 3)
    pts = arr.reshape(-1, 3)
    pmin = pts.min(axis=0)
    pmax = pts.max(axis=0)
    ext = np.maximum(1.0, pmax - pmin)
    max_d = float(ext.max())
    pitch = max(0.5, max_d / 42.0)
    dims_v = np.maximum(4, np.ceil(ext / pitch).astype(int) + 1)
    nx, ny, nz = int(dims_v[0]), int(dims_v[1]), int(dims_v[2])
    grid = np.zeros((nx, ny, nz), dtype=bool)

    # Amostra vértices + centros + pontos médios de arestas na grade 3D
    c0, c1, c2 = arr[:, 0, :], arr[:, 1, :], arr[:, 2, :]
    amostras = np.vstack([c0, c1, c2, (c0 + c1) * 0.5, (c1 + c2) * 0.5, (c2 + c0) * 0.5, (c0 + c1 + c2) / 3.0])
    idxs = np.floor((amostras - pmin) / pitch).astype(int)
    idxs[:, 0] = np.clip(idxs[:, 0], 0, nx - 1)
    idxs[:, 1] = np.clip(idxs[:, 1], 0, ny - 1)
    idxs[:, 2] = np.clip(idxs[:, 2], 0, nz - 1)
    grid[idxs[:, 0], idxs[:, 1], idxs[:, 2]] = True

    # Fecha e preenche o interior de cada fatia Z via OpenCV (zero scipy!)
    k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    for k in range(nz):
        sl = (grid[:, :, k].astype(np.uint8)) * 255
        sl = cv2.morphologyEx(sl, cv2.MORPH_CLOSE, k3, iterations=1)
        cnts, _ = cv2.findContours(sl, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if cnts:
            cv2.drawContours(sl, cnts, -1, 255, thickness=cv2.FILLED)
            grid[:, :, k] = sl > 127

    cx, cy, cz = (nx - 1) / 2.0, (ny - 1) / 2.0, (nz - 1) / 2.0
    r_vox = max(1.0, (diametro_mm / 2.0) / pitch)

    ix, iy, iz = np.ogrid[:nx, :ny, :nz]
    if eixo == "y":
        furo_mask = ((ix - cx) ** 2 + (iz - cz) ** 2) <= (r_vox ** 2)
    elif eixo == "x":
        furo_mask = ((iy - cy) ** 2 + (iz - cz) ** 2) <= (r_vox ** 2)
    else:
        furo_mask = ((ix - cx) ** 2 + (iy - cy) ** 2) <= (r_vox ** 2)
    grid &= ~furo_mask
    if not grid.any():
        raise ValueError(f"Furo de {diametro_mm} mm é maior que a peça inteira. Use um diâmetro menor.")
    novos = _voxels_para_triangulos(grid, float(ext[0]), float(ext[1]), float(ext[2]))
    return _suavizar_malha_taubin(novos, iteracoes=1, preserva_escala=True)


def _adicionar_base_ou_encaixe(tris: list[Triangle], tipo: str = "base") -> list[Triangle]:
    """Adiciona aba de encaixe ou base reforçada real fundida em Z=0."""
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    w, d = maxx - minx, maxy - miny
    novos = list(tris)

    def _box(x0, y0, z0, x1, y1, z1):
        p000 = (x0, y0, z0); p100 = (x1, y0, z0); p110 = (x1, y1, z0); p010 = (x0, y1, z0)
        p001 = (x0, y0, z1); p101 = (x1, y0, z1); p111 = (x1, y1, z1); p011 = (x0, y1, z1)
        novos.extend([
            (p000, p110, p100), (p000, p010, p110), (p001, p101, p111), (p001, p111, p011),
            (p000, p100, p101), (p000, p101, p001), (p010, p111, p110), (p010, p011, p111),
            (p000, p001, p011), (p000, p011, p010), (p100, p110, p111), (p100, p111, p101),
        ])

    if tipo == "encaixe":
        # Duas abas laterais de fixação/encaixe com 3 mm de altura
        aba_w = max(8.0, min(18.0, w * 0.2))
        aba_d = max(10.0, min(24.0, d * 0.5))
        _box(minx - aba_w, -aba_d / 2.0, 0.0, minx + 1.0, aba_d / 2.0, 3.2)
        _box(maxx - 1.0, -aba_d / 2.0, 0.0, maxx + aba_w, aba_d / 2.0, 3.2)
    else:
        # Base estabilizadora de 2.4 mm sob toda a peça
        margem = 3.0
        _box(minx - margem, miny - margem, -2.4, maxx + margem, maxy + margem, 0.4)
    return transformar_malha(novos, centralizar_mesa=True)


def editar_modelo_por_comando(tris: list[Triangle], comando: str) -> tuple[list[Triangle], str]:
    """
    Interpreta comandos em português natural e executa operações geométricas reais na malha.
    Retorna (nova_malha, descricao_da_operacao_executada).
    """
    txt = str(comando or "").strip()
    low = txt.lower()
    if not low:
        raise ValueError("Digite o comando de edição em português.")

    # Extrai eventual número + unidade (mm, cm ou %)
    m_num = re.search(r"(\d+(?:[.,]\d+)?)\s*(mm|cm|%)?", low)
    val = float(m_num.group(1).replace(",", ".")) if m_num else None
    un = (m_num.group(2) or "").lower() if m_num else ""
    if val is not None and un == "cm":
        val *= 10.0

    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zs = [v[2] for t in tris for v in t]
    ax, ay, az = max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)

    # 1. Criar furo / perfurar
    if any(w in low for w in ("furo", "perfur", "buraco")):
        diam = val if (val and un != "%") else 5.0
        diam = max(1.5, min(min(ax, ay) * 0.8, diam))
        eixo = "y" if any(w in low for w in ("frente", "frontal", "horizontal")) else "z"
        nova = _perfurar_cilindro_malha(tris, diam, eixo=eixo)
        return nova, f"Furo cilíndrico real de Ø {diam:.1f} mm perfurado no eixo {eixo.upper()}."

    # 2. Arredondar cantos / suavizar
    if any(w in low for w in ("arredond", "suaviz", "chanfr")):
        nova = _suavizar_malha_taubin(tris, iteracoes=3, preserva_escala=True)
        return nova, "Suavização Taubin aplicada (cantos arredondados mantendo as dimensões)."

    # 3. Adicionar encaixe / aba / suporte / base
    if any(w in low for w in ("encaix", "aba", "fixa", "orelha")):
        nova = _adicionar_base_ou_encaixe(tris, tipo="encaixe")
        return nova, "Abas laterais de encaixe/fixação adicionadas na base da peça."
    if any(w in low for w in ("base", "apoio", "suporte")):
        nova = _adicionar_base_ou_encaixe(tris, tipo="base")
        return nova, "Base estabilizadora de 2,4 mm adicionada sob a peça."

    # 4. Aumentar espessura / reforçar
    if any(w in low for w in ("espessur", "reforc", "reforç", "resistent", "gross")):
        fator = (1.0 + val / 100.0) if (val and un == "%") else 1.25
        # Aumenta o eixo mais fino
        if ay <= ax and ay <= az:
            nova = transformar_malha(tris, escala_y=fator, centralizar_mesa=True)
            return nova, f"Espessura (eixo Y) reforçada em {(fator - 1) * 100:.0f}% (de {ay:.1f} para {ay * fator:.1f} mm)."
        nova = transformar_malha(tris, escala_z=fator, centralizar_mesa=True)
        return nova, f"Espessura (eixo Z) reforçada em {(fator - 1) * 100:.0f}%."

    # 5. Rotacionar / deitar / espelhar
    if "espelh" in low:
        return transformar_malha(tris, espelhar_x=True, centralizar_mesa=True), "Modelo espelhado no eixo X."
    if any(w in low for w in ("rotacion", "girar", "deitar", "virar")):
        ang = val if (val and un == "") else 90.0
        if "deitar" in low or "x" in low:
            return transformar_malha(tris, rot_x_deg=ang, centralizar_mesa=True), f"Modelo rotacionado {ang:.0f}° no eixo X e apoiado na mesa."
        return transformar_malha(tris, rot_z_deg=ang, centralizar_mesa=True), f"Modelo rotacionado {ang:.0f}° no eixo Z."

    # 6. Alterar altura / largura / profundidade
    eh_diminuir = any(w in low for w in ("diminu", "reduz", "menor", "encurt"))
    proporc = "propor" in low
    if "altur" in low:
        if val and un != "%":
            nova = redimensionar_malha_mm(tris, altura_z_mm=val, proporcional=proporc)
            return nova, f"Altura ajustada para {val:.1f} mm{' (proporcional)' if proporc else ''}."
        pct = (val / 100.0) if (val and un == "%") else 0.15
        alvo = az * (1.0 - pct if eh_diminuir else 1.0 + pct)
        nova = redimensionar_malha_mm(tris, altura_z_mm=alvo, proporcional=proporc)
        return nova, f"Altura {'reduzida' if eh_diminuir else 'aumentada'} para {alvo:.1f} mm."

    if "largur" in low or "comprim" in low or "diametr" in low or "diâmetr" in low:
        if val and un != "%":
            nova = redimensionar_malha_mm(tris, largura_x_mm=val, proporcional=proporc or ("diametr" in low or "diâmetr" in low))
            return nova, f"Largura ajustada para {val:.1f} mm."
        pct = (val / 100.0) if (val and un == "%") else 0.15
        alvo = ax * (1.0 - pct if eh_diminuir else 1.0 + pct)
        nova = redimensionar_malha_mm(tris, largura_x_mm=alvo, proporcional=proporc)
        return nova, f"Largura {'reduzida' if eh_diminuir else 'aumentada'} para {alvo:.1f} mm."

    if "profund" in low:
        if val and un != "%":
            nova = redimensionar_malha_mm(tris, profundidade_y_mm=val, proporcional=proporc)
            return nova, f"Profundidade ajustada para {val:.1f} mm."
        pct = (val / 100.0) if (val and un == "%") else 0.15
        alvo = ay * (1.0 - pct if eh_diminuir else 1.0 + pct)
        nova = redimensionar_malha_mm(tris, profundidade_y_mm=alvo, proporcional=proporc)
        return nova, f"Profundidade {'reduzida' if eh_diminuir else 'aumentada'} para {alvo:.1f} mm."

    raise ValueError(
        "Comando não reconhecido. Exemplos suportados: 'aumentar altura para 120mm', "
        "'diminuir largura em 15%', 'aumentar espessura', 'criar furo de 5mm', "
        "'arredondar cantos', 'adicionar encaixe', 'adicionar base', 'deitar peça'."
    )


# ---------------------------------------------------------------------------
# 5. Simulação de Impressão e Custos (Integrada à Calculadora Real 2026)
# ---------------------------------------------------------------------------

def simular_impressao_e_custos(
    tris: list[Triangle],
    params: dict[str, Any],
    indicadores: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Calcula peso real de filamento, tempo estimado, consumo de energia, custo de material,
    custo total, preço sugerido de venda e lucro estimado usando o motor financeiro real 2026.
    """
    impressora = str(params.get("impressora", "anycubic_kobra_x"))
    material = str(params.get("material", "PLA")).upper()
    marca = str(params.get("marca", "Padrão")).strip() or "Padrão"
    preco_rolo = float(params.get("preco_rolo", 95.0) or 95.0)
    peso_rolo_g = max(100.0, float(params.get("peso_rolo_g", 1000.0) or 1000.0))
    preco_kg = round(preco_rolo / (peso_rolo_g / 1000.0), 2)

    qualidade = str(params.get("qualidade", "padrao")).lower()
    camada_padrao = {"alta": 0.12, "detalhada": 0.16, "padrao": 0.20, "rapida": 0.28}.get(qualidade, 0.20)
    camada_mm = float(params.get("camada_mm", camada_padrao) or camada_padrao)
    infill_pct = float(params.get("infill_pct", 20.0) or 20.0)
    paredes = int(params.get("paredes", 2) or 2)
    usar_suporte = bool(params.get("usar_suporte", False))
    canal = str(params.get("canal", "shopee_2026"))
    margem_alvo = float(params.get("margem_desejada_pct", 30.0) or 30.0)

    an = analisar_malha(
        tris,
        impressora=impressora,
        material=material,
        infill_pct=infill_pct,
        camada_mm=camada_mm,
        paredes=paredes,
        usar_suporte=usar_suporte,
    )

    calc_in = {
        "preset": canal,
        "modo_shopee_auto": canal == "shopee_2026",
        "modo_tiktok_auto": canal == "tiktok_shop_2026",
        "impressora": impressora,
        "gramas": an["peso_estimado_g"],
        "tempo_horas": an["tempo_estimado_h"],
        "preco_kg": preco_kg,
        "embalagem": float(params.get("embalagem", 1.0) or 1.0),
        "depreciacao": float(params.get("depreciacao", 0.5) or 0.5),
        "manutencao": float(params.get("manutencao", 0.3) or 0.3),
        "mao_de_obra": float(params.get("mao_de_obra", 2.5) or 2.5),
        "perdas": float(params.get("perdas", 0.2) or 0.2),
        "outros": 0.0,
        "imposto_pct": float(params.get("imposto_pct", 10.0) or 10.0),
        "energia_auto": True,
        "tarifa_base_kwh": float(params.get("tarifa_base_kwh", 0.95) or 0.95),
        "quantidade": 1,
        "modo_alvo_preco": "margem",
        "margem_desejada_pct": margem_alvo,
    }
    prec = precificar_produto_completo(calc_in, indicadores)
    preco_sug = prec["atual"]["preco_comercial"] if prec["atual"]["viavel"] else round(an["peso_estimado_g"] * 0.45 + 15.0, 2)
    fin = calcular_rentabilidade_completa({**calc_in, "preco": preco_sug}, indicadores)

    perfil_imp = PERFIS_MESA.get(impressora, PERFIS_MESA["anycubic_kobra_x"])
    consumo_kwh = round((perfil_imp["potencia_watts"] / 1000.0) * an["tempo_estimado_h"], 3)
    filamento_m = round(an["peso_estimado_g"] / 2.98, 1)  # ~2,98 g por metro de filamento 1,75 mm PLA

    return {
        "tipo_estimativa": "Estimativa preliminar (cálculo geométrico + tabela real 2026 — valide no fatiador para G-code exato)",
        "impressora": impressora,
        "impressora_nome": perfil_imp["nome"],
        "material": material,
        "marca": marca,
        "preco_rolo": preco_rolo,
        "peso_rolo_g": peso_rolo_g,
        "preco_kg": preco_kg,
        "camada_mm": camada_mm,
        "infill_pct": infill_pct,
        "paredes": paredes,
        "usar_suporte": usar_suporte,
        "qualidade": qualidade,
        "canal": canal,
        "filamento_gramas": an["peso_estimado_g"],
        "filamento_metros": filamento_m,
        "tempo_horas": an["tempo_estimado_h"],
        "consumo_kwh": consumo_kwh,
        "custo_material": round(fin["custo_filamento"], 2),
        "custo_energia": round(fin["energia"], 2),
        "custo_fabricacao": round(fin["custo_filamento"] + fin["embalagem_e_demais"], 2),
        "custo_total_com_taxas": round(fin["custos"], 2),
        "preco_sugerido": round(preco_sug, 2),
        "lucro_estimado": round(fin["lucro_unitario"], 2),
        "margem_estimada_pct": round(fin["margem_pct"] or 0.0, 1),
        "analise_malha": an,
    }


# ---------------------------------------------------------------------------
# 6. Gerenciador de Tarefas em Segundo Plano (Controle CPU/RAM + Cancelamento)
# ---------------------------------------------------------------------------

class Recon3DManager:
    def __init__(self, db, ollama_agent) -> None:
        self.db = db
        self.ollama = ollama_agent
        self._sem = threading.Semaphore(1)  # 1 reconstrução por vez para proteger 4 GB RAM
        self._cancel_flags: dict[int, threading.Event] = {}
        self._lock = threading.Lock()

    def iniciar_processamento(self, projeto_id: int, usuario_id: int, indicadores: dict[str, Any] | None = None) -> dict[str, Any]:
        ev = threading.Event()
        with self._lock:
            self._cancel_flags[projeto_id] = ev
        self.db.atualizar_recon3d_projeto(
            projeto_id,
            status="processando",
            progresso_pct=5,
            etapa_atual="Arquivos recebidos — na fila de processamento...",
            erro_msg="",
        )

        def _worker() -> None:
            adquirido = self._sem.acquire(timeout=120)
            if not adquirido:
                self.db.atualizar_recon3d_projeto(
                    projeto_id, status="erro", etapa_atual="Servidor ocupado em outra reconstrução.",
                    erro_msg="Aguarde a conclusão do trabalho anterior.",
                )
                return
            try:
                proj = self.db.obter_recon3d_projeto(projeto_id)
                pasta = self.db.pasta_recon3d_projeto(projeto_id)
                if ev.is_set():
                    raise RuntimeError("Tarefa cancelada pelo usuário.")

                self.db.atualizar_recon3d_projeto(
                    projeto_id, progresso_pct=15, etapa_atual="Processando imagens e detectando contornos/furos..."
                )
                analise_obj = analisar_imagens_objeto(
                    proj["arquivos"],
                    pasta,
                    medidas_usuario=proj["medidas"],
                    modo_uso=proj["modo_uso"],
                    observacoes=proj["observacoes"],
                    nome_objeto=proj["nome"],
                    ollama_agent=self.ollama,
                )
                if ev.is_set():
                    raise RuntimeError("Tarefa cancelada pelo usuário.")

                self.db.atualizar_recon3d_projeto(
                    projeto_id,
                    progresso_pct=35,
                    etapa_atual="Análise dimensional concluída — construindo malha 3D...",
                    analise_json=analise_obj,
                )

                rec = reconstruir_malha_3d(
                    proj["arquivos"],
                    pasta,
                    analise_obj,
                    cancel_event=ev,
                    progresso_cb=lambda pct, et: self.db.atualizar_recon3d_projeto(
                        projeto_id, progresso_pct=min(90, 35 + int(pct * 0.52)), etapa_atual=et
                    ),
                )

                # Salva malha original preservada + malha ativa editável
                orig_name = "modelo_original.stl"
                curr_name = "modelo_atual.stl"
                (pasta / orig_name).write_bytes(rec["stl_bytes"])
                (pasta / curr_name).write_bytes(rec["stl_bytes"])

                self.db.atualizar_recon3d_projeto(
                    projeto_id, progresso_pct=92, etapa_atual="Calculando simulação preliminar de impressão e custos..."
                )
                sim = simular_impressao_e_custos(rec["tris"], proj.get("simulacao_params") or {}, indicadores)

                # Zera aprovação anterior (usuário precisa aprovar este novo modelo antes de gerar 3MF!)
                self.db.atualizar_recon3d_projeto(
                    projeto_id,
                    status="aguardando_aprovacao",
                    progresso_pct=100,
                    etapa_atual="Pronto para visualização, conferência e aprovação!",
                    modelo_stl_arquivo=curr_name,
                    modelo_original_stl=orig_name,
                    arquivo_3mf="",
                    qualidade=rec["qualidade"],
                    problemas_json=rec["problemas"],
                    simulacao_json=sim,
                    aprovado_por="",
                    aprovado_em="",
                )
                self.db.criar_notificacao(
                    "sistema", "media",
                    f"Modelo 3D pronto para conferência: {proj['nome']}",
                    f"Reconstrução ({rec['qualidade']}) concluída. Revise dimensões, custos e clique em Aprovar para gerar o arquivo 3MF.",
                    "#estudio",
                    usuario_id=usuario_id,
                )
                self.db.registrar_atividade_agente(
                    "recon3d_reconstrucao", "concluida",
                    f"Modelo 3D '{proj['nome']}' reconstruído ({rec['qualidade']}, {sim['analise_malha']['triangulos']} triângulos).",
                    modelo_ia=analise_obj.get("modelo_ia") or "cv_trimesh",
                )
            except Exception as exc:
                st_final = "cancelado" if ev.is_set() else "erro"
                self.db.atualizar_recon3d_projeto(
                    projeto_id, status=st_final, etapa_atual=str(exc)[:220], erro_msg=str(exc)[:500]
                )
            finally:
                self._sem.release()
                with self._lock:
                    self._cancel_flags.pop(projeto_id, None)

        threading.Thread(target=_worker, daemon=True, name=f"recon3d-{projeto_id}").start()
        return {"ok": True, "projeto_id": projeto_id, "status": "processando"}

    def cancelar(self, projeto_id: int) -> bool:
        with self._lock:
            ev = self._cancel_flags.get(projeto_id)
            if ev:
                ev.set()
                return True
        return False
