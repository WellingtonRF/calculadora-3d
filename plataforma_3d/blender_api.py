# -*- coding: utf-8 -*-
"""
Motor REAL da Blender Python API (bpy) para o Estúdio 3D.
- Detecta automaticamente o Blender instalado no Windows (ex.: Blender 5.3) e executa
  scripts `import bpy` reais em modo headless (`blender --background --factory-startup`).
- Sandbox AST obrigatório: bloqueia qualquer import/chamada de sistema operacional, rede
  ou leitura/escrita fora da pasta temporária isolada da execução.
- Suporta edição direta de vértices (`bpy.data.objects["Cube"].data.vertices[0].co.x += 1.0`),
  operadores `bpy.ops.mesh.*`, modificadores (Bevel, Solidify, Boolean, Subsurf, Array) e `bmesh`.
- Inclui fallback embutido (Trimesh/NumPy) caso o servidor ainda não tenha Blender instalado,
  informando sempre com transparência qual motor executou o script.
"""

from __future__ import annotations

import ast
import base64
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any

import numpy as np
import trimesh

from .studio_engine import (
    Triangle,
    analisar_malha,
    exportar_stl_binario,
    parse_stl,
    transformar_malha,
)

MODULOS_PERMITIDOS_BPY = {"bpy", "bmesh", "math", "mathutils", "random", "itertools"}

NOMES_BLOQUEADOS_AST = {
    "__import__", "eval", "exec", "compile", "open", "input", "breakpoint",
    "globals", "locals", "vars", "getattr", "setattr", "delattr",
    "__subclasses__", "__globals__", "__builtins__", "__loader__", "__spec__",
    "__code__", "__closure__", "system", "popen", "spawn", "unlink",
    "rmdir", "rmtree", "chdir", "listdir", "environ", "getenv",
}

ATRIBUTOS_BPY_BLOQUEADOS = {
    "open_mainfile", "save_as_mainfile", "save_mainfile", "read_homefile",
    "addon_install", "addon_enable", "driver_namespace", "python_file_run",
    "reload", "link", "append",
}

PRESETS_BPY: list[dict[str, str]] = [
    {
        "id": "mover_vertice_cube",
        "nome": "Mover Vértice 0 do Cube (+X)",
        "descricao": "Move o vértice 0 do objeto Cube em +1.0 mm no eixo X (exemplo direto da API bpy).",
        "codigo": (
            "import bpy\n"
            'bpy.data.objects["Cube"].data.vertices[0].co.x += 1.0\n'
        ),
    },
    {
        "id": "chanfro_bevel",
        "nome": "Arredondar Cantos (Modificador Bevel)",
        "descricao": "Aplica chanfro suave de 2 mm em todas as arestas da peça ativa.",
        "codigo": (
            "import bpy\n"
            'obj = bpy.data.objects["Cube"]\n'
            'mod = obj.modifiers.new(name="Chanfro", type="BEVEL")\n'
            "mod.width = 2.0\n"
            "mod.segments = 3\n"
        ),
    },
    {
        "id": "furo_booleano",
        "nome": "Criar Furo Central de 8 mm (Boolean)",
        "descricao": "Perfura o centro da peça com um cilindro de 8 mm de diâmetro usando operação booleana real.",
        "codigo": (
            "import bpy\n"
            'alvo = bpy.data.objects["Cube"]\n'
            "bpy.ops.mesh.primitive_cylinder_add(vertices=36, radius=4.0, depth=200.0, location=alvo.location)\n"
            "furo = bpy.context.active_object\n"
            'furo.name = "Furo_8mm"\n'
            'mod = alvo.modifiers.new(name="FuroBool", type="BOOLEAN")\n'
            'mod.operation = "DIFFERENCE"\n'
            "mod.object = furo\n"
            "bpy.context.view_layer.objects.active = alvo\n"
            'bpy.ops.object.modifier_apply(modifier="FuroBool")\n'
            "bpy.data.objects.remove(furo, do_unlink=True)\n"
        ),
    },
    {
        "id": "suporte_parametrico",
        "nome": "Criar Suporte Funcional (60×40×30 mm)",
        "descricao": "Cria uma peça paramétrica limpa do zero em milímetros usando bmesh + bpy.",
        "codigo": (
            "import bpy\n"
            "for o in list(bpy.data.objects):\n"
            "    bpy.data.objects.remove(o, do_unlink=True)\n"
            "bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 15))\n"
            "base = bpy.context.active_object\n"
            'base.name = "Cube"\n'
            "base.scale = (60.0, 40.0, 30.0)\n"
            'mod = base.modifiers.new(name="Bevel", type="BEVEL")\n'
            "mod.width = 1.5\n"
            "mod.segments = 3\n"
        ),
    },
    {
        "id": "engrenagem_simples",
        "nome": "Engrenagem / Polia Cilíndrica (Ø50 mm)",
        "descricao": "Cria uma polia/anel com furo central de 10 mm pronta para impressão 3D.",
        "codigo": (
            "import bpy\n"
            "for o in list(bpy.data.objects):\n"
            "    bpy.data.objects.remove(o, do_unlink=True)\n"
            "bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=25.0, depth=12.0, location=(0, 0, 6))\n"
            "disco = bpy.context.active_object\n"
            'disco.name = "Cube"\n'
            "bpy.ops.mesh.primitive_cylinder_add(vertices=36, radius=5.0, depth=30.0, location=(0, 0, 6))\n"
            "eixo = bpy.context.active_object\n"
            'mod = disco.modifiers.new(name="FuroEixo", type="BOOLEAN")\n'
            'mod.operation = "DIFFERENCE"\n'
            "mod.object = eixo\n"
            "bpy.context.view_layer.objects.active = disco\n"
            'bpy.ops.object.modifier_apply(modifier="FuroEixo")\n'
            "bpy.data.objects.remove(eixo, do_unlink=True)\n"
        ),
    },
]


def detectar_blender(caminho_custom: str = "") -> dict[str, Any]:
    """Detecta o executável real do Blender no servidor Windows/Linux."""
    candidatos: list[Path] = []
    if caminho_custom:
        candidatos.append(Path(caminho_custom))
    env_p = os.environ.get("BLENDER_PATH", "").strip()
    if env_p:
        candidatos.append(Path(env_p))

    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Blender Foundation"
    if pf.is_dir():
        encontrados = sorted(pf.glob("Blender*/blender.exe"), reverse=True)
        candidatos.extend(encontrados)

    pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Blender Foundation"
    if pf86.is_dir():
        candidatos.extend(sorted(pf86.glob("Blender*/blender.exe"), reverse=True))

    which_b = shutil.which("blender")
    if which_b:
        candidatos.append(Path(which_b))

    for cand in candidatos:
        if cand.is_file():
            versao = ""
            try:
                r = subprocess.run([str(cand), "--version"], capture_output=True, text=True, timeout=8)
                primeira = (r.stdout or "").splitlines()[0].strip() if (r.stdout or "").splitlines() else ""
                versao = primeira
            except Exception:
                versao = cand.parent.name
            return {
                "instalado": True,
                "caminho": str(cand),
                "versao": versao or "Blender",
            }
    return {"instalado": False, "caminho": "", "versao": ""}


def validar_script_bpy(codigo: str) -> str:
    """
    Valida estaticamente o script Python via AST antes de rodar no Blender.
    Impede acesso ao SO, rede, leitura/gravação de arquivos ou código arbitrário perigoso.
    """
    src = str(codigo or "").strip()
    if not src:
        raise ValueError("Informe o código Python (bpy) para executar.")
    if len(src) > 25_000:
        raise ValueError("Script excede o limite de 25 KB.")

    try:
        tree = ast.parse(src, mode="exec")
    except SyntaxError as exc:
        raise ValueError(f"Erro de sintaxe Python na linha {exc.lineno}: {exc.msg}") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                raiz = alias.name.split(".")[0]
                if raiz not in MODULOS_PERMITIDOS_BPY:
                    raise PermissionError(
                        f"Import '{alias.name}' bloqueado por segurança. "
                        f"Permitidos apenas módulos 3D: {', '.join(sorted(MODULOS_PERMITIDOS_BPY))}."
                    )
        elif isinstance(node, ast.ImportFrom):
            raiz = (node.module or "").split(".")[0]
            if raiz not in MODULOS_PERMITIDOS_BPY:
                raise PermissionError(
                    f"Import de '{node.module}' bloqueado por segurança. "
                    f"Permitidos apenas módulos 3D: {', '.join(sorted(MODULOS_PERMITIDOS_BPY))}."
                )
        elif isinstance(node, ast.Name):
            if node.id in NOMES_BLOQUEADOS_AST or (node.id.startswith("__") and node.id.endswith("__")):
                raise PermissionError(f"Identificador '{node.id}' bloqueado pela sandbox de segurança.")
        elif isinstance(node, ast.Attribute):
            if node.attr in NOMES_BLOQUEADOS_AST or node.attr in ATRIBUTOS_BPY_BLOQUEADOS:
                raise PermissionError(f"Operação '.{node.attr}' bloqueada pela sandbox de segurança.")
            if node.attr.startswith("__") and node.attr.endswith("__"):
                raise PermissionError(f"Acesso a atributo interno '.{node.attr}' bloqueado.")

    return src


# Wrapper executado dentro do Blender headless real
_BLENDER_RUNNER_TEMPLATE = r'''
import bpy, json, math, os, sys, traceback

cfg_path = sys.argv[sys.argv.index("--") + 1]
with open(cfg_path, "r", encoding="utf-8") as f:
    cfg = json.load(f)

in_stl = cfg.get("in_stl", "")
out_stl = cfg["out_stl"]
out_meta = cfg["out_meta"]
user_code = cfg["user_code"]
orig_name = cfg.get("nome_objeto") or "Cube"

# Limpa cena inicial
bpy.ops.wm.read_factory_settings(use_empty=True)

# Carrega a malha atual do Estúdio 3D (ou cria Cube padrão 20x20x20 mm se vazio)
if in_stl and os.path.isfile(in_stl):
    if hasattr(bpy.ops.wm, "stl_import"):
        bpy.ops.wm.stl_import(filepath=in_stl)
    elif hasattr(bpy.ops.import_mesh, "stl"):
        bpy.ops.import_mesh.stl(filepath=in_stl)
    mesh_objs = [o for o in bpy.data.objects if o.type == "MESH"]
    if mesh_objs:
        mesh_objs[0].name = "Cube"
        bpy.context.view_layer.objects.active = mesh_objs[0]
        mesh_objs[0].select_set(True)
else:
    bpy.ops.mesh.primitive_cube_add(size=20.0, location=(0.0, 0.0, 10.0))
    obj = bpy.context.active_object
    obj.name = "Cube"

# Executa o script bpy validado em namespace seguro
logs = []
def _safe_print(*args, **kwargs):
    logs.append(" ".join(str(a) for a in args))

safe_globals = {
    "__builtins__": {
        "abs": abs, "min": min, "max": max, "sum": sum, "len": len, "range": range,
        "enumerate": enumerate, "zip": zip, "list": list, "tuple": tuple, "dict": dict,
        "set": set, "int": int, "float": float, "str": str, "bool": bool, "round": round,
        "sorted": sorted, "reversed": reversed, "any": any, "all": all, "print": _safe_print,
        "isinstance": isinstance, "Exception": Exception, "ValueError": ValueError,
        "__import__": __import__,
    },
    "bpy": bpy,
    "math": math,
}

erro = ""
try:
    exec(compile(user_code, "<estudio_bpy>", "exec"), safe_globals)
    bpy.context.view_layer.update()
except Exception:
    erro = traceback.format_exc()

# Aplica transformações e coleta metadados reais dos objetos da cena
objetos_info = []
mesh_objs = [o for o in bpy.data.objects if o.type == "MESH"]
if not erro and mesh_objs:
    bpy.ops.object.select_all(action="DESELECT")
    depsgraph = bpy.context.evaluated_depsgraph_get()
    for o in mesh_objs:
        o.select_set(True)
        ev = o.evaluated_get(depsgraph)
        me = ev.to_mesh()
        objetos_info.append({
            "nome": o.name,
            "vertices": len(me.vertices),
            "faces": len(me.polygons),
            "dimensoes_mm": [round(float(d), 2) for d in o.dimensions],
            "localizacao_mm": [round(float(v), 2) for v in o.location],
        })
        ev.to_mesh_clear()
    bpy.context.view_layer.objects.active = mesh_objs[0]

    # Exporta STL real com modificadores aplicados
    if hasattr(bpy.ops.wm, "stl_export"):
        bpy.ops.wm.stl_export(filepath=out_stl, export_selected_objects=True, apply_modifiers=True)
    elif hasattr(bpy.ops.export_mesh, "stl"):
        bpy.ops.export_mesh.stl(filepath=out_stl, use_selection=True, use_mesh_modifiers=True)

with open(out_meta, "w", encoding="utf-8") as f:
    json.dump({"ok": not erro and os.path.isfile(out_stl), "erro": erro, "logs": logs, "objetos": objetos_info}, f, ensure_ascii=False)
'''


def _executar_bpy_embutido(
    codigo: str,
    stl_base_bytes: bytes | None,
    *,
    impressora: str,
    material: str,
    infill_pct: float,
    camada_mm: float,
    paredes: int,
    usar_suporte: bool,
) -> dict[str, Any]:
    """
    Motor bpy embutido (Trimesh + NumPy) caso o Blender não esteja instalado no computador.
    Suporta `bpy.data.objects["Cube"].data.vertices[i].co.x/y/z += ...`, scale, location e primitivas básicas.
    """
    t0 = time.monotonic()

    class _Vec3:
        def __init__(self, arr: np.ndarray, idx: int) -> None:
            self._arr = arr
            self._idx = idx

        @property
        def x(self) -> float: return float(self._arr[self._idx, 0])
        @x.setter
        def x(self, v: float) -> None: self._arr[self._idx, 0] = float(v)
        @property
        def y(self) -> float: return float(self._arr[self._idx, 1])
        @y.setter
        def y(self, v: float) -> None: self._arr[self._idx, 1] = float(v)
        @property
        def z(self) -> float: return float(self._arr[self._idx, 2])
        @z.setter
        def z(self, v: float) -> None: self._arr[self._idx, 2] = float(v)

    class _Vert:
        def __init__(self, arr: np.ndarray, idx: int) -> None:
            self.co = _Vec3(arr, idx)

    class _VertList:
        def __init__(self, arr: np.ndarray) -> None:
            self._arr = arr
        def __len__(self) -> int: return len(self._arr)
        def __getitem__(self, i: int) -> _Vert: return _Vert(self._arr, i)
        def __iter__(self):
            for i in range(len(self._arr)):
                yield _Vert(self._arr, i)

    class _MeshData:
        def __init__(self, mesh: trimesh.Trimesh) -> None:
            self.mesh = mesh
            self.vertices = _VertList(mesh.vertices)

    class _Obj:
        def __init__(self, name: str, mesh: trimesh.Trimesh) -> None:
            self.name = name
            self.type = "MESH"
            self.data = _MeshData(mesh)
            self.scale = [1.0, 1.0, 1.0]
            self.location = [0.0, 0.0, 0.0]

    if stl_base_bytes:
        mesh_init = trimesh.load(file_obj=trimesh.util.wrap_as_stream(stl_base_bytes), file_type="stl")
        if isinstance(mesh_init, trimesh.Scene):
            mesh_init = trimesh.util.concatenate(tuple(mesh_init.geometry.values()))
        mesh_init = trimesh.Trimesh(vertices=np.array(mesh_init.vertices, dtype=np.float64), faces=np.array(mesh_init.faces))
    else:
        mesh_init = trimesh.creation.box(extents=(20.0, 20.0, 20.0))
        mesh_init.apply_translation([0.0, 0.0, 10.0])

    objs_map: dict[str, _Obj] = {"Cube": _Obj("Cube", mesh_init)}

    class _FakeObjects(dict):
        def remove(self, obj, do_unlink=True):
            self.pop(obj.name, None)

    fake_objs = _FakeObjects(objs_map)

    class _FakeContext:
        active_object = objs_map["Cube"]

    class _FakeMeshOps:
        def primitive_cube_add(self, size=20.0, location=(0, 0, 0)):
            m = trimesh.creation.box(extents=(float(size), float(size), float(size)))
            m.apply_translation([float(c) for c in location])
            o = _Obj("Cube", m)
            fake_objs[o.name] = o
            _FakeContext.active_object = o

        def primitive_cylinder_add(self, vertices=32, radius=10.0, depth=20.0, location=(0, 0, 0)):
            m = trimesh.creation.cylinder(radius=float(radius), height=float(depth), sections=int(vertices))
            m.apply_translation([float(c) for c in location])
            o = _Obj("Cylinder", m)
            fake_objs[o.name] = o
            _FakeContext.active_object = o

    class _FakeBpy:
        class data:
            objects = fake_objs
        class ops:
            mesh = _FakeMeshOps()
        context = _FakeContext()

    logs: list[str] = []
    ns = {
        "__builtins__": {
            "abs": abs, "min": min, "max": max, "sum": sum, "len": len, "range": range,
            "enumerate": enumerate, "list": list, "tuple": tuple, "int": int, "float": float,
            "str": str, "round": round, "print": lambda *a: logs.append(" ".join(str(x) for x in a)),
            "__import__": lambda name, *a, **kw: _FakeBpy if name == "bpy" else (math if name == "math" else (_ for _ in ()).throw(PermissionError(f"Módulo '{name}' não disponível no modo embutido."))),
        },
        "bpy": _FakeBpy,
        "math": math,
    }
    exec(compile(codigo, "<estudio_bpy_embutido>", "exec"), ns)

    meshes = []
    objetos_info = []
    for o in fake_objs.values():
        m = o.data.mesh.copy()
        sx, sy, sz = [float(v) for v in o.scale]
        if (sx, sy, sz) != (1.0, 1.0, 1.0):
            m.apply_scale([sx, sy, sz])
        lx, ly, lz = [float(v) for v in o.location]
        if (lx, ly, lz) != (0.0, 0.0, 0.0):
            m.apply_translation([lx, ly, lz])
        meshes.append(m)
        ext = m.bounding_box.extents
        objetos_info.append({
            "nome": o.name,
            "vertices": int(len(m.vertices)),
            "faces": int(len(m.faces)),
            "dimensoes_mm": [round(float(e), 2) for e in ext],
            "localizacao_mm": [round(lx, 2), round(ly, 2), round(lz, 2)],
        })

    if not meshes:
        raise ValueError("O script não deixou nenhum objeto 3D na cena.")
    final_m = trimesh.util.concatenate(meshes) if len(meshes) > 1 else meshes[0]
    stl_out = final_m.export(file_type="stl")
    tris = parse_stl(stl_out)
    tris = transformar_malha(tris, centralizar_mesa=True)
    stl_bin = exportar_stl_binario(tris, "modelo_bpy")
    analise = analisar_malha(
        tris, impressora=impressora, material=material,
        infill_pct=infill_pct, camada_mm=camada_mm, paredes=paredes, usar_suporte=usar_suporte,
    )
    return {
        "ok": True,
        "motor": "Motor bpy Embutido (Trimesh/NumPy — Blender não encontrado no servidor)",
        "usou_blender_nativo": False,
        "analise": analise,
        "stl_base64": base64.b64encode(stl_bin).decode("ascii"),
        "objetos": objetos_info,
        "logs": logs,
        "duracao_ms": int((time.monotonic() - t0) * 1000),
    }


def executar_script_bpy(
    codigo: str,
    stl_base_bytes: bytes | None = None,
    *,
    nome_objeto: str = "Cube",
    impressora: str = "anycubic_kobra_x",
    material: str = "PLA",
    infill_pct: float = 20.0,
    camada_mm: float = 0.20,
    paredes: int = 2,
    usar_suporte: bool = False,
    blender_path_custom: str = "",
    timeout_seg: int = 45,
) -> dict[str, Any]:
    """Executa um script `import bpy` de forma segura usando Blender nativo (ou fallback embutido)."""
    src = validar_script_bpy(codigo)
    bl = detectar_blender(blender_path_custom)

    if not bl["instalado"]:
        return _executar_bpy_embutido(
            src, stl_base_bytes,
            impressora=impressora, material=material,
            infill_pct=infill_pct, camada_mm=camada_mm,
            paredes=paredes, usar_suporte=usar_suporte,
        )

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="p3d_bpy_") as tmpdir:
        tmp = Path(tmpdir)
        runner_py = tmp / "runner.py"
        cfg_json = tmp / "cfg.json"
        in_stl = tmp / "entrada.stl"
        out_stl = tmp / "saida.stl"
        out_meta = tmp / "meta.json"

        runner_py.write_text(_BLENDER_RUNNER_TEMPLATE, encoding="utf-8")
        if stl_base_bytes:
            in_stl.write_bytes(stl_base_bytes)

        cfg_json.write_text(
            json.dumps({
                "in_stl": str(in_stl) if stl_base_bytes else "",
                "out_stl": str(out_stl),
                "out_meta": str(out_meta),
                "user_code": src,
                "nome_objeto": nome_objeto,
            }, ensure_ascii=False),
            encoding="utf-8",
        )

        proc = subprocess.run(
            [bl["caminho"], "--background", "--factory-startup", "--python", str(runner_py), "--", str(cfg_json)],
            cwd=str(tmp),
            capture_output=True,
            text=True,
            timeout=timeout_seg,
        )

        if not out_meta.is_file():
            err_tail = (proc.stderr or proc.stdout or "Sem saída do Blender")[-500:]
            raise RuntimeError(f"Blender não concluiu a execução: {err_tail}")

        meta = json.loads(out_meta.read_text(encoding="utf-8"))
        if meta.get("erro"):
            raise ValueError(f"Erro no script bpy:\n{meta['erro'][-800:]}")
        if not meta.get("ok") or not out_stl.is_file():
            raise ValueError("O script bpy não gerou nenhuma malha 3D exportável na cena.")

        stl_bytes = out_stl.read_bytes()
        tris = parse_stl(stl_bytes)
        # Mantém posição relativa na mesa apoiada em Z=0
        tris = transformar_malha(tris, centralizar_mesa=True)
        stl_final = exportar_stl_binario(tris, nome_objeto or "modelo_bpy")
        analise = analisar_malha(
            tris,
            impressora=impressora,
            material=material,
            infill_pct=infill_pct,
            camada_mm=camada_mm,
            paredes=paredes,
            usar_suporte=usar_suporte,
        )

    return {
        "ok": True,
        "motor": f"{bl['versao']} Nativo (API bpy real)",
        "usou_blender_nativo": True,
        "blender_versao": bl["versao"],
        "analise": analise,
        "stl_base64": base64.b64encode(stl_final).decode("ascii"),
        "objetos": meta.get("objetos") or [],
        "logs": meta.get("logs") or [],
        "duracao_ms": int((time.monotonic() - t0) * 1000),
    }


def gerar_script_bpy_com_ia(
    ollama_agent,
    usuario: dict,
    pedido: str,
    analise_atual: dict | None = None,
) -> dict[str, Any]:
    """Usa IA real (Colaborador Gemini/GPT/Claude ou Ollama local) para gerar script `import bpy` pronto."""
    req_txt = str(pedido or "").strip()
    if not req_txt:
        raise ValueError("Descreva o que deseja modelar ou alterar usando a API bpy.")

    dims = ""
    if analise_atual:
        dims = (
            f"Peça atual na cena (objeto 'Cube'): {analise_atual.get('dim_x_mm', 0)} x "
            f"{analise_atual.get('dim_y_mm', 0)} x {analise_atual.get('dim_z_mm', 0)} mm, "
            f"{analise_atual.get('triangulos', 0)} triângulos."
        )

    sys_prompt = (
        "Você é um engenheiro especialista em Blender Python API (bpy) para impressão 3D em milímetros (1 unidade = 1 mm).\n"
        "Regras obrigatórias:\n"
        "1. Responda APENAS com código Python limpo dentro de um bloco ```python ... ```.\n"
        "2. Use somente módulos permitidos: bpy, bmesh, math, mathutils.\n"
        "3. O objeto carregado na cena sempre se chama \"Cube\" (bpy.data.objects[\"Cube\"]).\n"
        "4. Nunca use os, sys, subprocess ou open.\n"
        "5. Para criar peça nova do zero, remova os objetos antigos e crie o novo objeto com dimensões em milímetros.\n"
    )
    user_prompt = f"{dims}\nPedido do usuário: {req_txt}\nGere o script `import bpy` completo e funcional:"

    modelo_usado = ""
    raw_resp = ""

    # Prefere IA colaboradora ativa (Gemini/OpenAI/Claude) se configurada, com fallback para Ollama local real
    colabs = ollama_agent.db.listar_colaboradores_ia(apenas_ativos=True, incluir_chave_real=True)
    for col in colabs[:1]:
        try:
            raw_resp = ollama_agent.chamar_colaborador_ia(col, sys_prompt, user_prompt, max_tokens=520)
            modelo_usado = f"{col['nome']} ({col['modelo']})"
            break
        except Exception:
            pass

    if not raw_resp:
        st = ollama_agent.verificar_status()
        modelo = st["modelo_configurado"] or (st["modelos"][0]["name"] if st["modelos"] else "")
        if not st["online"] or not modelo:
            raise RuntimeError("Nenhuma IA (Ollama ou Colaborador) disponível para gerar script bpy.")
        raw_resp = ollama_agent.gerar_chat(sys_prompt, user_prompt, modelo_override=modelo, max_tokens=360, num_ctx=1024)
        modelo_usado = f"Ollama ({modelo})"

    m = re.search(r"```(?:python)?\s*(.*?)```", raw_resp, re.DOTALL | re.IGNORECASE)
    codigo = (m.group(1) if m else raw_resp).strip()
    if "import bpy" not in codigo:
        codigo = "import bpy\n" + codigo

    # Valida na sandbox AST antes de devolver ao usuário
    validar_script_bpy(codigo)
    return {"ok": True, "codigo": codigo, "modelo": modelo_usado}
