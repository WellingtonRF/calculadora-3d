# -*- coding: utf-8 -*-
"""
Módulo Backend do ESTÚDIO 3D (Integrado à Plataforma 3D existente).
- Parser real de STL (Binário e ASCII) e OBJ (Wavefront).
- Conversor real entre STL Binário, STL ASCII e OBJ.
- Gerador paramétrico de peças 3D sólidas (caixa/organizador, suporte celular,
  chaveiro/placa com furo, vaso geométrico) com malha triangular fechada.
- Transformações geométricas reais (escala X/Y/Z, rotação X/Y/Z, centralizar/apoiar Z=0, espelhar).
- Análise de geometria real (bounding box mm, volume exato via soma de tetraedros assinados,
  validação no volume da Anycubic Kobra X e Creality Ender 3, estimativa real de peso/tempo).
- Zero dependências externas (Python stdlib puro).
"""

from __future__ import annotations

import glob
import io
import math
import os
from pathlib import Path
import struct
import subprocess
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

# Densidades reais em g/cm³
DENSIDADE_MATERIAL: dict[str, float] = {
    "PLA": 1.24,
    "PLA+": 1.24,
    "PETG": 1.27,
    "ABS": 1.04,
    "TPU": 1.21,
}

# Volumes de impressão reais (mm) e velocidade média volumétrica efetiva (cm³/h)
PERFIS_MESA: dict[str, dict[str, Any]] = {
    "anycubic_kobra_x": {
        "nome": "Anycubic Kobra X",
        "x_mm": 250.0,
        "y_mm": 250.0,
        "z_mm": 250.0,
        "fluxo_cm3_h": 28.0,  # High-speed FDM
        "potencia_watts": 110.0,
    },
    "creality_ender_3": {
        "nome": "Creality Ender 3",
        "x_mm": 220.0,
        "y_mm": 220.0,
        "z_mm": 250.0,
        "fluxo_cm3_h": 14.0,  # FDM clássica
        "potencia_watts": 125.0,
    },
    "personalizada": {
        "nome": "Outra Impressora",
        "x_mm": 220.0,
        "y_mm": 220.0,
        "z_mm": 220.0,
        "fluxo_cm3_h": 18.0,
        "potencia_watts": 150.0,
    },
}

MAX_TRIANGLES = 120_000
MAX_FILE_BYTES = 15 * 1024 * 1024  # 15 MB

Triangle = tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]


def _normal_triangulo(v1: tuple[float, float, float], v2: tuple[float, float, float], v3: tuple[float, float, float]) -> tuple[float, float, float]:
    ux, uy, uz = v2[0] - v1[0], v2[1] - v1[1], v2[2] - v1[2]
    vx, vy, vz = v3[0] - v1[0], v3[1] - v1[1], v3[2] - v1[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    mag = math.sqrt(nx * nx + ny * ny + nz * nz)
    if mag < 1e-12:
        return (0.0, 0.0, 1.0)
    return (nx / mag, ny / mag, nz / mag)


def parse_stl(data: bytes) -> list[Triangle]:
    """Lê STL Binário ou STL ASCII em lista de triângulos."""
    if len(data) < 15:
        raise ValueError("Arquivo STL vazio ou corrompido.")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Arquivo excede o limite máximo de 15 MB.")

    # Checa se é STL binário pelo tamanho esperado (84 + 50 * n_tri)
    is_binary = False
    if len(data) >= 84:
        n_tri = struct.unpack_from("<I", data, 80)[0]
        if 84 + n_tri * 50 == len(data) and n_tri > 0:
            is_binary = True

    if is_binary:
        n_tri = struct.unpack_from("<I", data, 80)[0]
        if n_tri > MAX_TRIANGLES:
            raise ValueError(f"Modelo excede o limite de {MAX_TRIANGLES} triângulos ({n_tri}).")
        tris: list[Triangle] = []
        offset = 84
        for _ in range(n_tri):
            vals = struct.unpack_from("<12fH", data, offset)
            offset += 50
            tris.append(((vals[3], vals[4], vals[5]), (vals[6], vals[7], vals[8]), (vals[9], vals[10], vals[11])))
        return tris

    # STL ASCII
    text = data.decode("utf-8", errors="ignore")
    tris = []
    verts: list[tuple[float, float, float]] = []
    for line in text.splitlines():
        s = line.strip()
        if s.lower().startswith("vertex "):
            parts = s.split()
            if len(parts) >= 4:
                verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
                if len(verts) == 3:
                    tris.append((verts[0], verts[1], verts[2]))
                    verts = []
                    if len(tris) > MAX_TRIANGLES:
                        raise ValueError(f"Modelo excede o limite de {MAX_TRIANGLES} triângulos.")
    if not tris:
        raise ValueError("Nenhum triângulo válido encontrado no arquivo STL.")
    return tris


def parse_obj(data: bytes) -> list[Triangle]:
    """Lê Wavefront OBJ (triângulos e polígonos convertidos via fan triangulation)."""
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Arquivo excede o limite máximo de 15 MB.")
    text = data.decode("utf-8", errors="ignore")
    vertices: list[tuple[float, float, float]] = []
    tris: list[Triangle] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("v "):
            p = s.split()
            if len(p) >= 4:
                vertices.append((float(p[1]), float(p[2]), float(p[3])))
        elif s.startswith("f "):
            p = s.split()[1:]
            idxs: list[int] = []
            for tok in p:
                raw_idx = tok.split("/")[0]
                if not raw_idx:
                    continue
                i = int(raw_idx)
                idx = i - 1 if i > 0 else len(vertices) + i
                if 0 <= idx < len(vertices):
                    idxs.append(idx)
            for k in range(1, len(idxs) - 1):
                tris.append((vertices[idxs[0]], vertices[idxs[k]], vertices[idxs[k + 1]]))
                if len(tris) > MAX_TRIANGLES:
                    raise ValueError(f"Modelo excede o limite de {MAX_TRIANGLES} triângulos.")
    if not tris:
        raise ValueError("Nenhuma face válida encontrada no arquivo OBJ.")
    return tris


def parse_3mf(data: bytes) -> list[Triangle]:
    """Lê um arquivo 3MF padrão (OPC ZIP + 3D/3dmodel.model) em lista de triângulos (em mm)."""
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Arquivo 3MF excede o limite máximo de 15 MB.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("Arquivo 3MF inválido ou corrompido (ZIP).") from exc

    with zf:
        model_path = next((n for n in zf.namelist() if n.lower().endswith(".model")), None)
        if not model_path:
            raise ValueError("Arquivo 3MF não contém malha .model válida.")
        xml_bytes = zf.read(model_path)

    root = ET.fromstring(xml_bytes)
    unit = (root.attrib.get("unit") or "millimeter").lower()
    fator = {
        "micron": 0.001, "millimeter": 1.0, "centimeter": 10.0,
        "inch": 25.4, "foot": 304.8, "meter": 1000.0,
    }.get(unit, 1.0)

    tris: list[Triangle] = []
    for elem in root.iter():
        if elem.tag.endswith("mesh"):
            verts: list[tuple[float, float, float]] = []
            for ch in elem:
                if ch.tag.endswith("vertices"):
                    for v in ch:
                        verts.append((
                            float(v.attrib["x"]) * fator,
                            float(v.attrib["y"]) * fator,
                            float(v.attrib["z"]) * fator,
                        ))
                elif ch.tag.endswith("triangles"):
                    for t in ch:
                        v1 = int(t.attrib["v1"])
                        v2 = int(t.attrib["v2"])
                        v3 = int(t.attrib["v3"])
                        if 0 <= v1 < len(verts) and 0 <= v2 < len(verts) and 0 <= v3 < len(verts):
                            tris.append((verts[v1], verts[v2], verts[v3]))
                            if len(tris) > MAX_TRIANGLES:
                                raise ValueError(f"Modelo 3MF excede o limite de {MAX_TRIANGLES} triângulos.")
    if not tris:
        raise ValueError("Nenhum triângulo válido encontrado no arquivo 3MF.")
    return tris


def parse_malha(nome_arquivo: str, data: bytes) -> tuple[list[Triangle], str]:
    ext = nome_arquivo.lower().rsplit(".", 1)[-1] if "." in nome_arquivo else ""
    if ext == "3mf":
        return parse_3mf(data), "3mf"
    if ext == "obj":
        return parse_obj(data), "obj"
    if ext == "stl":
        return parse_stl(data), "stl"
    # Tenta autodetectar
    if data[:2] == b"PK":
        try:
            return parse_3mf(data), "3mf"
        except Exception:
            pass
    try:
        return parse_stl(data), "stl"
    except Exception:
        return parse_obj(data), "obj"


def exportar_stl_binario(tris: list[Triangle], titulo: str = "Plataforma3D Estudio") -> bytes:
    header = titulo.encode("ascii", errors="ignore")[:80].ljust(80, b"\0")
    out = bytearray(header)
    out.extend(struct.pack("<I", len(tris)))
    for v1, v2, v3 in tris:
        n = _normal_triangulo(v1, v2, v3)
        out.extend(struct.pack("<12fH", n[0], n[1], n[2], v1[0], v1[1], v1[2], v2[0], v2[1], v2[2], v3[0], v3[1], v3[2], 0))
    return bytes(out)


def exportar_stl_ascii(tris: list[Triangle], nome: str = "modelo_3d") -> bytes:
    limpo = "".join(c if c.isalnum() or c == "_" else "_" for c in nome)[:40] or "modelo_3d"
    linhas = [f"solid {limpo}"]
    for v1, v2, v3 in tris:
        n = _normal_triangulo(v1, v2, v3)
        linhas.append(f"  facet normal {n[0]:.6f} {n[1]:.6f} {n[2]:.6f}")
        linhas.append("    outer loop")
        linhas.append(f"      vertex {v1[0]:.6f} {v1[1]:.6f} {v1[2]:.6f}")
        linhas.append(f"      vertex {v2[0]:.6f} {v2[1]:.6f} {v2[2]:.6f}")
        linhas.append(f"      vertex {v3[0]:.6f} {v3[1]:.6f} {v3[2]:.6f}")
        linhas.append("    endloop")
        linhas.append("  endfacet")
    linhas.append(f"endsolid {limpo}\n")
    return "\n".join(linhas).encode("utf-8")


def exportar_obj(tris: list[Triangle], nome: str = "modelo_3d") -> bytes:
    limpo = "".join(c if c.isalnum() or c == "_" else "_" for c in nome)[:40] or "modelo_3d"
    vert_map: dict[tuple[float, float, float], int] = {}
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    for v1, v2, v3 in tris:
        f_idx = []
        for v in (v1, v2, v3):
            key = (round(v[0], 5), round(v[1], 5), round(v[2], 5))
            idx = vert_map.get(key)
            if idx is None:
                verts.append(key)
                idx = len(verts)
                vert_map[key] = idx
            f_idx.append(idx)
        faces.append((f_idx[0], f_idx[1], f_idx[2]))
    linhas = [f"# Exportado pela Plataforma 3D - Estudio 3D", f"o {limpo}"]
    linhas.extend(f"v {x:.5f} {y:.5f} {z:.5f}" for x, y, z in verts)
    linhas.extend(f"f {a} {b} {c}" for a, b, c in faces)
    return ("\n".join(linhas) + "\n").encode("utf-8")


def exportar_3mf(
    tris: list[Triangle],
    nome: str = "modelo_3d",
    *,
    material: str = "PLA",
    impressora: str = "Anycubic Kobra X",
    cor_hex: str = "#2563EB",
    observacoes: str = "",
) -> bytes:
    """
    Gera um arquivo .3MF oficial (Especificação Core 3MF / OPC ZIP) em milímetros,
    compatível com OrcaSlicer, Bambu Studio, Anycubic Slicer Next, Creality Print,
    PrusaSlicer, UltiMaker Cura e Visualizador 3D do Windows.
    Preserva unidades (millimeter), metadados, material/cor base e escala real.
    """
    if not tris:
        raise ValueError("Não é possível gerar 3MF de uma malha vazia.")

    # Dedup de vértices para malha compacta e manifold limpa
    vert_map: dict[tuple[float, float, float], int] = {}
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    for v1, v2, v3 in tris:
        idxs = []
        for v in (v1, v2, v3):
            key = (round(float(v[0]), 4), round(float(v[1]), 4), round(float(v[2]), 4))
            idx = vert_map.get(key)
            if idx is None:
                idx = len(verts)
                verts.append(key)
                vert_map[key] = idx
            idxs.append(idx)
        # Remove triângulos degenerados
        if idxs[0] != idxs[1] and idxs[1] != idxs[2] and idxs[2] != idxs[0]:
            faces.append((idxs[0], idxs[1], idxs[2]))

    if not faces:
        raise ValueError("Malha não possui triângulos válidos após limpeza.")

    def _xml_esc(txt: str) -> str:
        return (
            str(txt or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    cor_limpa = cor_hex if (len(cor_hex) in (7, 9) and cor_hex.startswith("#")) else "#2563EB"
    if len(cor_limpa) == 7:
        cor_limpa += "FF"

    verts_xml = "\n".join(f'          <vertex x="{x:.4f}" y="{y:.4f}" z="{z:.4f}" />' for x, y, z in verts)
    tris_xml = "\n".join(f'          <triangle v1="{a}" v2="{b}" v3="{c}" />' for a, b, c in faces)

    model_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xml:lang="pt-BR" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
  <metadata name="Title">{_xml_esc(nome[:120])}</metadata>
  <metadata name="Application">Plataforma 3D Inteligente - IA Modelagem 3D por Imagens</metadata>
  <metadata name="Description">{_xml_esc(observacoes[:240] or f"Modelo 3D reconstruido para impressao ({material} / {impressora})")}</metadata>
  <metadata name="Material">{_xml_esc(material)}</metadata>
  <metadata name="Printer">{_xml_esc(impressora)}</metadata>
  <resources>
    <basematerials id="2">
      <base name="{_xml_esc(material)}" displaycolor="{cor_limpa}" />
    </basematerials>
    <object id="1" name="{_xml_esc(nome[:80])}" type="model" pid="2" pindex="0">
      <mesh>
        <vertices>
{verts_xml}
        </vertices>
        <triangles>
{tris_xml}
        </triangles>
      </mesh>
    </object>
  </resources>
  <build>
    <item objectid="1" />
  </build>
</model>
'''

    content_types = '''<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml" />
  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml" />
</Types>
'''

    rels_xml = '''<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" />
</Relationships>
'''

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", rels_xml.encode("utf-8"))
        zf.writestr("3D/3dmodel.model", model_xml.encode("utf-8"))
    return buf.getvalue()


def validar_3mf(data: bytes) -> dict[str, Any]:
    """Valida abertura, estrutura OPC/XML, unidade em mm e integridade dos triângulos do .3MF."""
    if not data or len(data) < 100:
        return {"valido": False, "erro": "Arquivo 3MF vazio ou incompleto."}
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            nomes = set(zf.namelist())
            if "[Content_Types].xml" not in nomes or "_rels/.rels" not in nomes:
                return {"valido": False, "erro": "Estrutura OPC obrigatória ([Content_Types].xml / _rels/.rels) ausente."}
            if not any(n.lower().endswith(".model") for n in nomes):
                return {"valido": False, "erro": "Arquivo 3D/3dmodel.model ausente."}
            bad = zf.testzip()
            if bad is not None:
                return {"valido": False, "erro": f"Entrada ZIP corrompida: {bad}"}
        tris = parse_3mf(data)
        xs = [v[0] for t in tris for v in t]
        ys = [v[1] for t in tris for v in t]
        zs = [v[2] for t in tris for v in t]
        return {
            "valido": True,
            "tamanho_bytes": len(data),
            "triangulos": len(tris),
            "unidade": "millimeter",
            "dim_x_mm": round(max(xs) - min(xs), 2),
            "dim_y_mm": round(max(ys) - min(ys), 2),
            "dim_z_mm": round(max(zs) - min(zs), 2),
        }
    except Exception as exc:
        return {"valido": False, "erro": str(exc)}


def transformar_malha(
    tris: list[Triangle],
    *,
    escala_x: float = 1.0,
    escala_y: float = 1.0,
    escala_z: float = 1.0,
    rot_x_deg: float = 0.0,
    rot_y_deg: float = 0.0,
    rot_z_deg: float = 0.0,
    espelhar_x: bool = False,
    centralizar_mesa: bool = True,
) -> list[Triangle]:
    """Aplica escala, rotação Euler XYZ, espelhamento e apoio na mesa (Z=0)."""
    sx = (-abs(escala_x) if espelhar_x else abs(escala_x)) or 1.0
    sy = abs(escala_y) or 1.0
    sz = abs(escala_z) or 1.0
    rx, ry, rz = math.radians(rot_x_deg), math.radians(rot_y_deg), math.radians(rot_z_deg)
    cx, snx = math.cos(rx), math.sin(rx)
    cy, sny = math.cos(ry), math.sin(ry)
    cz, snz = math.cos(rz), math.sin(rz)

    def _xform(v: tuple[float, float, float]) -> tuple[float, float, float]:
        x, y, z = v[0] * sx, v[1] * sy, v[2] * sz
        # Rot X
        y1 = y * cx - z * snx
        z1 = y * snx + z * cx
        # Rot Y
        x2 = x * cy + z1 * sny
        z2 = -x * sny + z1 * cy
        # Rot Z
        x3 = x2 * cz - y1 * snz
        y3 = x2 * snz + y1 * cz
        return (x3, y3, z2)

    novos: list[Triangle] = []
    for v1, v2, v3 in tris:
        a, b, c = _xform(v1), _xform(v2), _xform(v3)
        novos.append((a, c, b) if espelhar_x else (a, b, c))

    if centralizar_mesa and novos:
        xs = [v[0] for t in novos for v in t]
        ys = [v[1] for t in novos for v in t]
        zs = [v[2] for t in novos for v in t]
        mx = (min(xs) + max(xs)) / 2.0
        my = (min(ys) + max(ys)) / 2.0
        minz = min(zs)
        novos = [
            ((a[0] - mx, a[1] - my, a[2] - minz), (b[0] - mx, b[1] - my, b[2] - minz), (c[0] - mx, c[1] - my, c[2] - minz))
            for a, b, c in novos
        ]
    return novos


def analisar_malha(
    tris: list[Triangle],
    *,
    impressora: str = "anycubic_kobra_x",
    material: str = "PLA",
    infill_pct: float = 20.0,
    camada_mm: float = 0.20,
    paredes: int = 2,
    usar_suporte: bool = False,
) -> dict[str, Any]:
    """Calcula dimensões reais, volume exato, peso de filamento e tempo estimado de impressão."""
    if not tris:
        raise ValueError("Malha vazia.")
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zs = [v[2] for t in tris for v in t]
    dim_x = round(max(xs) - min(xs), 2)
    dim_y = round(max(ys) - min(ys), 2)
    dim_z = round(max(zs) - min(zs), 2)

    # Volume exato via soma dos volumes assinados dos tetraedros (mm³ -> cm³)
    vol_mm3 = 0.0
    area_mm2 = 0.0
    for a, b, c in tris:
        vol_mm3 += (
            a[0] * (b[1] * c[2] - b[2] * c[1])
            - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0])
        ) / 6.0
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        cx, cy, cz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        area_mm2 += 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)

    vol_solido_cm3 = abs(vol_mm3) / 1000.0
    area_cm2 = area_mm2 / 100.0

    # Volume real extrudado (casca + preenchimento interno + suportes opcionais)
    espessura_casca_cm = max(1, int(paredes)) * 0.042  # bico 0.4 mm ≈ 0.042 cm por parede
    vol_casca_cm3 = min(vol_solido_cm3, area_cm2 * espessura_casca_cm)
    vol_miolo_cm3 = max(0.0, vol_solido_cm3 - vol_casca_cm3)
    infill_f = max(0.0, min(1.0, float(infill_pct) / 100.0))
    vol_efetivo_cm3 = vol_casca_cm3 + vol_miolo_cm3 * infill_f
    if usar_suporte:
        vol_efetivo_cm3 *= 1.15

    densidade = DENSIDADE_MATERIAL.get(material.upper(), 1.24)
    peso_g = round(max(0.5, vol_efetivo_cm3 * densidade), 1)

    perfil = PERFIS_MESA.get(impressora, PERFIS_MESA["anycubic_kobra_x"])
    cabe_na_mesa = (dim_x <= perfil["x_mm"]) and (dim_y <= perfil["y_mm"]) and (dim_z <= perfil["z_mm"])

    # Fator de altura de camada (0.20 mm = referência 1.0; 0.12 mm demora ~1.55x; 0.28 mm ~0.78x)
    cam = max(0.08, min(0.40, float(camada_mm)))
    fator_camada = 0.20 / cam
    # Overhead de deslocamento/aquecimento
    tempo_h = round(max(0.15, (vol_efetivo_cm3 / perfil["fluxo_cm3_h"]) * fator_camada + 0.12), 2)

    # Preview simplificado para o renderizador 3D do navegador (amostragem uniforme até 2500 triângulos)
    max_prev = 2500
    step = max(1, len(tris) // max_prev)
    preview_tris = [
        [
            [round(a[0], 2), round(a[1], 2), round(a[2], 2)],
            [round(b[0], 2), round(b[1], 2), round(b[2], 2)],
            [round(c[0], 2), round(c[1], 2), round(c[2], 2)],
        ]
        for a, b, c in tris[::step][:max_prev]
    ]

    return {
        "triangulos": len(tris),
        "dim_x_mm": dim_x,
        "dim_y_mm": dim_y,
        "dim_z_mm": dim_z,
        "volume_solido_cm3": round(vol_solido_cm3, 2),
        "volume_extrudado_cm3": round(vol_efetivo_cm3, 2),
        "area_cm2": round(area_cm2, 1),
        "peso_estimado_g": peso_g,
        "tempo_estimado_h": tempo_h,
        "impressora": impressora,
        "mesa_mm": [perfil["x_mm"], perfil["y_mm"], perfil["z_mm"]],
        "cabe_na_mesa": cabe_na_mesa,
        "material": material.upper(),
        "preview_tris": preview_tris,
    }


# ---------------------------------------------------------------------------
# Gerador Paramétrico de Modelos 3D Reais (Malhas Sólidas Fechadas)
# ---------------------------------------------------------------------------

def _adicionar_caixa(tris: list[Triangle], x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> None:
    p000 = (x0, y0, z0); p100 = (x1, y0, z0); p110 = (x1, y1, z0); p010 = (x0, y1, z0)
    p001 = (x0, y0, z1); p101 = (x1, y0, z1); p111 = (x1, y1, z1); p011 = (x0, y1, z1)
    # Fundo (-Z) e Topo (+Z)
    tris.extend([(p000, p110, p100), (p000, p010, p110), (p001, p101, p111), (p001, p111, p011)])
    # Frente (-Y) e Trás (+Y)
    tris.extend([(p000, p100, p101), (p000, p101, p001), (p010, p111, p110), (p010, p011, p111)])
    # Esquerda (-X) e Direita (+X)
    tris.extend([(p000, p001, p011), (p000, p011, p010), (p100, p110, p111), (p100, p111, p101)])


def gerar_peca_parametrica(tipo: str, params: dict[str, Any]) -> tuple[list[Triangle], str]:
    """Gera malha 3D real em milímetros para o Configurador de Peças."""
    tris: list[Triangle] = []
    t = str(tipo or "organizador").lower()

    if t == "organizador":
        w = max(25.0, min(220.0, float(params.get("largura_mm", 100))))
        d = max(25.0, min(220.0, float(params.get("profundidade_mm", 80))))
        h = max(15.0, min(180.0, float(params.get("altura_mm", 55))))
        wall = max(1.6, min(8.0, float(params.get("parede_mm", 3.0))))
        divisoes = max(1, min(4, int(params.get("divisoes", 2))))
        # Base + 4 paredes
        _adicionar_caixa(tris, 0, 0, 0, w, d, wall)
        _adicionar_caixa(tris, 0, 0, wall, w, wall, h)
        _adicionar_caixa(tris, 0, d - wall, wall, w, d, h)
        _adicionar_caixa(tris, 0, wall, wall, wall, d - wall, h)
        _adicionar_caixa(tris, w - wall, wall, wall, w, d - wall, h)
        # Divisórias internas
        if divisoes > 1:
            passo = (w - 2 * wall) / divisoes
            for i in range(1, divisoes):
                xd = wall + i * passo - wall / 2.0
                _adicionar_caixa(tris, xd, wall, wall, xd + wall, d - wall, h - 4.0)
        return transformar_malha(tris, centralizar_mesa=True), f"organizador_{int(w)}x{int(d)}x{int(h)}mm"

    if t == "suporte_celular":
        w = max(45.0, min(120.0, float(params.get("largura_mm", 72))))
        d = max(60.0, min(140.0, float(params.get("profundidade_mm", 90))))
        h = max(55.0, min(150.0, float(params.get("altura_mm", 95))))
        esp = max(2.5, min(8.0, float(params.get("parede_mm", 4.0))))
        # Base horizontal + apoio frontal (lábio) + encosto traseiro + 2 nervuras laterais
        _adicionar_caixa(tris, 0, 0, 0, w, d, esp)
        _adicionar_caixa(tris, 0, 0, esp, w, esp * 1.4, esp + 16.0)
        _adicionar_caixa(tris, 0, d * 0.58, esp, w, d * 0.58 + esp * 1.3, h)
        _adicionar_caixa(tris, 0, d * 0.58 + esp * 1.3, esp, esp, d, h * 0.55)
        _adicionar_caixa(tris, w - esp, d * 0.58 + esp * 1.3, esp, w, d, h * 0.55)
        return transformar_malha(tris, centralizar_mesa=True), f"suporte_celular_{int(w)}x{int(h)}mm"

    if t == "chaveiro_placa":
        w = max(25.0, min(180.0, float(params.get("largura_mm", 65))))
        d = max(15.0, min(100.0, float(params.get("profundidade_mm", 28))))
        h = max(2.0, min(12.0, float(params.get("altura_mm", 4.0))))
        borda = max(1.6, min(5.0, float(params.get("parede_mm", 2.4))))
        # Corpo principal + moldura em relevo + alça com abertura
        _adicionar_caixa(tris, 10.0, 0, 0, w, d, h * 0.65)
        _adicionar_caixa(tris, 10.0, 0, h * 0.65, w, borda, h)
        _adicionar_caixa(tris, 10.0, d - borda, h * 0.65, w, d, h)
        _adicionar_caixa(tris, w - borda, borda, h * 0.65, w, d - borda, h)
        _adicionar_caixa(tris, 10.0, borda, h * 0.65, 10.0 + borda, d - borda, h)
        # Alça do chaveiro (anel quadrado com furo central)
        cy = d / 2.0
        _adicionar_caixa(tris, 0, cy - 6.0, 0, 10.0, cy - 2.5, h * 0.65)
        _adicionar_caixa(tris, 0, cy + 2.5, 0, 10.0, cy + 6.0, h * 0.65)
        _adicionar_caixa(tris, 0, cy - 2.5, 0, 3.2, cy + 2.5, h * 0.65)
        return transformar_malha(tris, centralizar_mesa=True), f"placa_chaveiro_{int(w)}x{int(d)}mm"

    if t == "vaso_geometrico":
        diam = max(35.0, min(200.0, float(params.get("largura_mm", 90))))
        h = max(40.0, min(220.0, float(params.get("altura_mm", 120))))
        lados = max(5, min(24, int(params.get("lados", 8))))
        wall = max(2.0, min(8.0, float(params.get("parede_mm", 3.2))))
        r_ext = diam / 2.0
        r_int = max(8.0, r_ext - wall)
        # Anéis verticais com leve torção geométrica
        niveis = 5
        for lvl in range(niveis):
            z0 = (h / niveis) * lvl
            z1 = (h / niveis) * (lvl + 1)
            f0 = 1.0 + 0.14 * math.sin((lvl / niveis) * math.pi)
            f1 = 1.0 + 0.14 * math.sin(((lvl + 1) / niveis) * math.pi)
            tw0 = (lvl / niveis) * (math.pi / lados)
            tw1 = ((lvl + 1) / niveis) * (math.pi / lados)
            for i in range(lados):
                a0 = 2.0 * math.pi * i / lados
                a1 = 2.0 * math.pi * ((i + 1) % lados) / lados
                # Face externa
                p00 = (r_ext * f0 * math.cos(a0 + tw0), r_ext * f0 * math.sin(a0 + tw0), z0)
                p10 = (r_ext * f0 * math.cos(a1 + tw0), r_ext * f0 * math.sin(a1 + tw0), z0)
                p01 = (r_ext * f1 * math.cos(a0 + tw1), r_ext * f1 * math.sin(a0 + tw1), z1)
                p11 = (r_ext * f1 * math.cos(a1 + tw1), r_ext * f1 * math.sin(a1 + tw1), z1)
                tris.extend([(p00, p10, p11), (p00, p11, p01)])
                # Face interna
                q00 = (r_int * f0 * math.cos(a0 + tw0), r_int * f0 * math.sin(a0 + tw0), max(wall, z0))
                q10 = (r_int * f0 * math.cos(a1 + tw0), r_int * f0 * math.sin(a1 + tw0), max(wall, z0))
                q01 = (r_int * f1 * math.cos(a0 + tw1), r_int * f1 * math.sin(a0 + tw1), z1)
                q11 = (r_int * f1 * math.cos(a1 + tw1), r_int * f1 * math.sin(a1 + tw1), z1)
                if z1 > wall:
                    tris.extend([(q00, q11, q10), (q00, q01, q11)])
                if lvl == 0:
                    tris.append(((0.0, 0.0, 0.0), p10, p00))
                    tris.append(((0.0, 0.0, wall), (r_int * math.cos(a0), r_int * math.sin(a0), wall), (r_int * math.cos(a1), r_int * math.sin(a1), wall)))
                if lvl == niveis - 1:
                    tris.extend([(p01, p11, q11), (p01, q11, q01)])
        return transformar_malha(tris, centralizar_mesa=True), f"vaso_geometrico_{int(diam)}x{int(h)}mm"

    raise ValueError(f"Tipo de peça paramétrica inválido: {tipo}")


# ---------------------------------------------------------------------------
# Integração Real com Fatiadores Instalados no Windows
# ---------------------------------------------------------------------------

_PADROES_FATIADORES: list[tuple[str, str, list[str]]] = [
    ("orcaslicer", "OrcaSlicer", [
        r"C:\Program Files\OrcaSlicer\orca-slicer.exe",
        r"C:\Program Files (x86)\OrcaSlicer\orca-slicer.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\OrcaSlicer\orca-slicer.exe"),
    ]),
    ("bambu_studio", "Bambu Studio", [
        r"C:\Program Files\Bambu Studio\bambu-studio.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Bambu Studio\bambu-studio.exe"),
    ]),
    ("anycubic_slicer", "Anycubic Slicer / Next", [
        r"C:\Program Files\AnycubicSlicerNext\AnycubicSlicerNext.exe",
        r"C:\Program Files\AnycubicSlicer\AnycubicSlicer.exe",
        r"C:\Program Files\AnycubicPhotonWorkshop*\AnycubicSlicer*.exe",
    ]),
    ("creality_print", "Creality Print", [
        r"C:\Program Files\Creality\Creality Print*\CrealityPrint.exe",
        r"C:\Program Files (x86)\Creality\Creality Print*\CrealityPrint.exe",
    ]),
    ("prusaslicer", "PrusaSlicer", [
        r"C:\Program Files\Prusa3D\PrusaSlicer\prusa-slicer.exe",
        r"C:\Program Files (x86)\Prusa3D\PrusaSlicer\prusa-slicer.exe",
    ]),
    ("cura", "UltiMaker Cura", [
        r"C:\Program Files\UltiMaker Cura*\UltiMaker-Cura.exe",
        r"C:\Program Files\Ultimaker Cura*\Cura.exe",
    ]),
]


def detectar_fatiadores_instalados() -> list[dict[str, Any]]:
    """Detecta fatiadores 3D realmente instalados no servidor Windows (sem dados fictícios)."""
    encontrados: list[dict[str, Any]] = []
    for fid, nome, padroes in _PADROES_FATIADORES:
        caminho = ""
        for pad in padroes:
            hits = glob.glob(pad)
            for h in hits:
                if Path(h).is_file():
                    caminho = str(Path(h).resolve())
                    break
            if caminho:
                break
        encontrados.append({
            "id": fid,
            "nome": nome,
            "instalado": bool(caminho),
            "caminho": caminho,
        })
    return encontrados


def abrir_stl_no_fatiador(fatiador_id: str, stl_bytes: bytes, nome_peca: str, pasta_export: Path) -> dict[str, Any]:
    """Salva o STL em disco e abre exclusivamente em um fatiador detectado na whitelist."""
    fatiadores = {f["id"]: f for f in detectar_fatiadores_instalados()}
    alvo = fatiadores.get(fatiador_id)
    if not alvo or not alvo["instalado"]:
        raise ValueError("Fatiador selecionado não está instalado neste computador servidor.")

    pasta_export.mkdir(parents=True, exist_ok=True)
    slug = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in nome_peca)[:40] or "peca_3d"
    arq = (pasta_export / f"{slug}.stl").resolve()
    arq.write_bytes(stl_bytes)

    # Lança exclusivamente o executável verificado passando o arquivo STL (shell=False)
    subprocess.Popen([alvo["caminho"], str(arq)], shell=False)
    return {"fatiador": alvo["nome"], "arquivo_stl": str(arq)}
