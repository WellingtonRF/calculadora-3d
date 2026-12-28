# -*- coding: utf-8 -*-
"""
Servidor HTTP Multiusuário da Plataforma Inteligente de Impressão 3D.
- Escuta em rede local (0.0.0.0:8080 por padrão) — acessível de qualquer PC/celular na LAN.
- Sessões seguras (HttpOnly, SameSite=Lax), proteção CSRF, Rate-Limiting e RBAC no servidor.
- Serve API REST JSON + Frontend SPA moderno sem dependências externas.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import socket
import sys
import time
from typing import Any
import urllib.parse
import webbrowser

from . import __version__
from .blender_api import PRESETS_BPY, detectar_blender, executar_script_bpy, gerar_script_bpy_com_ia
from .calculator import (
    PRESETS_IMPRESSORA,
    PRESETS_MARKETPLACE,
    calcular_rentabilidade_completa,
    precificar_produto_completo,
    simular_cenarios,
)
from .database import Database, obter_diretorio_base_bundle
from .ollama_agent import OllamaAgent, obter_perfil_ia
from .recon3d_engine import (
    ANGULOS_VALIDOS,
    MAX_IMAGENS_PROJETO,
    MAX_VIDEO_BYTES,
    Recon3DManager,
    decodificar_imagem_segura,
    editar_modelo_por_comando,
    extrair_quadros_video,
    reconhecer_e_medir_foto_automatico,
    redimensionar_malha_mm,
    simular_impressao_e_custos,
    verificar_e_reparar_malha,
)
from .research_engine import CATEGORIAS_RADAR, MATERIAIS_PADRAO, executar_garimpo_filamentos, executar_radar_produtos
from .scheduler import AutomationManager
from .security import (
    MODULOS_CONFIGURAVEIS,
    PERMS_ADMIN_DELEGAVEIS,
    RateLimiter,
    algoritmo_hash_ativo,
    eh_superadmin,
    obter_limites_usuario,
    obter_permissoes_usuario,
    pode_inspecionar_todos,
    tem_permissao_usuario,
)
from .studio_engine import (
    DENSIDADE_MATERIAL,
    PERFIS_MESA,
    abrir_stl_no_fatiador,
    analisar_malha,
    detectar_fatiadores_instalados,
    exportar_3mf,
    exportar_obj,
    exportar_stl_ascii,
    exportar_stl_binario,
    gerar_peca_parametrica,
    parse_malha,
    parse_stl,
    transformar_malha,
    validar_3mf,
)
from .updater import verificar_atualizacao

STATIC_DIR = obter_diretorio_base_bundle() / "plataforma_3d" / "static"
SESSION_COOKIE = "p3d_session"
MAX_BODY_BYTES = 1_048_576  # 1 MB
MAX_STUDIO_BODY_BYTES = 14_000_000  # 14 MB (base64 para STL/OBJ/3MF até ~10 MB)
MAX_RECON_BODY_BYTES = 64_000_000  # 64 MB (base64 para vídeos MP4/MOV até ~45 MB ou múltiplas fotos)


def obter_ip_local() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


class PlataformaContext:
    def __init__(self, db_path: Path | None = None, backup_dir: Path | None = None, iniciar_agendador: bool = True) -> None:
        self.started_at = datetime.now()
        self.db = Database(db_path=db_path, backup_dir=backup_dir)
        self.ollama = OllamaAgent(self.db)
        self.recon3d = Recon3DManager(self.db, self.ollama)
        self.scheduler = AutomationManager(self.db, self.ollama)
        self.rate_api = RateLimiter(max_requests=240, window_seconds=60)
        self.rate_login = RateLimiter(max_requests=15, window_seconds=60)
        if iniciar_agendador:
            self.scheduler.start()

    def close(self) -> None:
        self.scheduler.stop()


def criar_handler(ctx: PlataformaContext):
    class PlatformHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            pass

        def _client_ip(self) -> str:
            return str(self.client_address[0]) if self.client_address else "unknown"

        def _cors_origin(self) -> str:
            origin = (self.headers.get("Origin") or "").strip().rstrip("/")
            if not origin:
                return ""
            permitidas = {
                "https://wellingtonrf.github.io",
                "http://127.0.0.1:8080",
                "http://localhost:8080",
            }
            extras = os.environ.get("P3D_CORS_ORIGINS", "")
            for e in extras.split(","):
                if e.strip():
                    permitidas.add(e.strip().rstrip("/"))
            if (
                origin in permitidas
                or origin.startswith("http://127.0.0.1:")
                or origin.startswith("http://localhost:")
                or origin.startswith("http://192.168.")
                or origin.endswith(".trycloudflare.com")
                or origin.endswith(".github.io")
            ):
                return origin
            return ""

        def _add_cors_headers(self) -> None:
            origin = self._cors_origin()
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Credentials", "true")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-CSRF-Token, X-Session-Token, Authorization")

        def _add_security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self' https: http:",
            )
            self._add_cors_headers()

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._add_security_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _send_json(self, payload: dict, status: int = 200, extra_headers: list[tuple[str, str]] | None = None) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self._add_security_headers()
            if extra_headers:
                for k, v in extra_headers:
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _send_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            if ".." in clean or "\\" in clean:
                self._send_json({"erro": "Caminho inválido."}, status=400)
                return
            target = (STATIC_DIR / clean).resolve()
            if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
                target = STATIC_DIR / "index.html"
            ctype, _ = mimetypes.guess_type(str(target))
            raw = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8" if (ctype or "").startswith("text/") or ctype == "application/javascript" else (ctype or "application/octet-stream"))
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-cache")
            self._add_security_headers()
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self, max_bytes: int = MAX_BODY_BYTES) -> dict:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > max_bytes:
                raise ValueError(f"Corpo da requisição excede o limite máximo ({max_bytes // (1024 * 1024)} MB).")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON inválido: objeto esperado.")
            return data

        def _get_cookie_token(self) -> str:
            hdr_tok = (self.headers.get("X-Session-Token") or "").strip()
            if hdr_tok:
                return hdr_tok
            auth_hdr = (self.headers.get("Authorization") or "").strip()
            if auth_hdr.lower().startswith("bearer "):
                return auth_hdr[7:].strip()
            raw = self.headers.get("Cookie", "")
            if not raw:
                return ""
            c = SimpleCookie()
            c.load(raw)
            morsel = c.get(SESSION_COOKIE)
            return morsel.value if morsel else ""

        def _sessao_atual(self) -> dict | None:
            return ctx.db.obter_sessao(self._get_cookie_token())

        def _exigir_auth(self, permissao: str | None = None, verificar_csrf: bool = False) -> dict | None:
            sess = self._sessao_atual()
            if not sess:
                self._send_json({"erro": "Autenticação necessária."}, status=401)
                return None
            if verificar_csrf:
                hdr = self.headers.get("X-CSRF-Token", "").strip()
                if not hdr or hdr != sess["csrf_token"]:
                    self._send_json({"erro": "Token CSRF inválido ou ausente."}, status=403)
                    return None
            if permissao and not tem_permissao_usuario(sess["usuario"], permissao):
                ctx.db.registrar_auditoria(
                    sess["usuario"]["id"], sess["usuario"]["username"], "acesso_negado",
                    permissao, self._client_ip(), f"Rota {self.path}", resultado="negado",
                )
                self._send_json({"erro": "Sem permissão para esta ação."}, status=403)
                return None
            return sess

        def _verificar_cotas_usuario(self, usuario: dict, bytes_adicionais: int = 0, contar_tarefa: bool = False) -> None:
            if eh_superadmin(usuario):
                return
            lims = obter_limites_usuario(usuario)
            if bytes_adicionais > 0:
                usado_mb = ctx.db.calcular_armazenamento_usuario_mb(usuario["id"])
                novo_mb = usado_mb + (bytes_adicionais / (1024.0 * 1024.0))
                if novo_mb > float(lims["max_armazenamento_mb"]):
                    raise ValueError(
                        f"Limite de armazenamento atingido ({usado_mb:.1f} MB / {lims['max_armazenamento_mb']} MB). "
                        "Solicite aumento de cota ao SUPERADMINISTRADOR ou limpe arquivos antigos."
                    )
            if contar_tarefa:
                hoje = ctx.db.contar_tarefas_hoje_usuario(usuario["id"])
                if hoje >= int(lims["max_tarefas_dia"]):
                    raise ValueError(
                        f"Limite diário de tarefas atingido ({hoje}/{lims['max_tarefas_dia']}). "
                        "Solicite aumento de cota ao SUPERADMINISTRADOR."
                    )

        def _cookie_header(self, token: str, limpar: bool = False) -> list[tuple[str, str]]:
            if limpar:
                return [("Set-Cookie", f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")]
            return [("Set-Cookie", f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400")]

        def do_GET(self) -> None:
            ip = self._client_ip()
            if not ctx.rate_api.permitir(ip):
                self._send_json({"erro": "Muitas requisições. Aguarde alguns segundos."}, status=429)
                return

            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if not path.startswith("/api/"):
                self._send_static(path)
                return

            try:
                if path == "/api/sync/ping":
                    self._send_json({
                        "online": True,
                        "versao": __version__,
                        "servidor_hora": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    })
                    return

                if path == "/api/auth/setup-status":
                    self._send_json({
                        "precisa_setup": ctx.db.contar_usuarios() == 0,
                        "versao": __version__,
                        "hash_algoritmo": algoritmo_hash_ativo(),
                    })
                    return

                if path == "/api/auth/me":
                    sess = self._sessao_atual()
                    if not sess:
                        self._send_json({"autenticado": False, "precisa_setup": ctx.db.contar_usuarios() == 0})
                        return
                    u = sess["usuario"]
                    self._send_json({
                        "autenticado": True,
                        "usuario": u,
                        "csrf_token": sess["csrf_token"],
                        "permissoes": sorted(obter_permissoes_usuario(u)),
                        "modulos_disponiveis": MODULOS_CONFIGURAVEIS,
                        "perms_admin_delegaveis": sorted(PERMS_ADMIN_DELEGAVEIS),
                        "perfil_ia": obter_perfil_ia(u["papel"]),
                        "aviso_transparencia": (
                            "Ambiente privado e isolado por conta. Conforme a política da plataforma e a LGPD, "
                            "atividades de produção e registros de acesso podem ser acompanhados pelo SUPERADMINISTRADOR."
                        ),
                    })
                    return

                if path == "/api/dashboard":
                    sess = self._exigir_auth("dashboard.ver")
                    if not sess:
                        return
                    u = sess["usuario"]
                    ver_todos = pode_inspecionar_todos(u) and (qs.get("escopo") or ["auto"])[0] != "proprio"
                    resumo = ctx.db.resumo_dashboard(u["id"], ver_todos=ver_todos)
                    resumo["indicadores"] = ctx.scheduler.indicadores_cache
                    resumo["ollama"] = ctx.ollama.verificar_status()
                    self._send_json(resumo)
                    return

                if path == "/api/calc/meta":
                    sess = self._exigir_auth("calculadora.usar")
                    if not sess:
                        return
                    self._send_json({
                        "presets": PRESETS_MARKETPLACE,
                        "impressoras": PRESETS_IMPRESSORA,
                        "indicadores": ctx.scheduler.indicadores_cache,
                        "configs": ctx.db.get_all_configs(),
                    })
                    return

                if path == "/api/produtos":
                    sess = self._exigir_auth("produtos.ver")
                    if not sess:
                        return
                    u = sess["usuario"]
                    ver_todos = pode_inspecionar_todos(u) and (qs.get("escopo") or [""])[0] == "todos"
                    self._send_json({"produtos": ctx.db.listar_produtos(usuario_id=u["id"], ver_todos=ver_todos)})
                    return

                if path.startswith("/api/produtos/"):
                    sess = self._exigir_auth("produtos.ver")
                    if not sess:
                        return
                    pid = int(path.rsplit("/", 1)[-1])
                    prod = ctx.db.obter_produto(pid)
                    if not prod or prod.get("excluido_em") or not prod.get("ativo"):
                        self._send_json({"erro": "Produto não encontrado."}, status=404)
                        return
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "produto", pid, prod.get("usuario_id")):
                        ctx.db.registrar_auditoria(
                            sess["usuario"]["id"], sess["usuario"]["username"], "tentativa_idor",
                            f"produto:{pid}", ip, "Tentativa de acessar produto de outro usuário", resultado="negado",
                        )
                        self._send_json({"erro": "Sem permissão para visualizar produto de outro usuário."}, status=403)
                        return
                    self._send_json({"produto": prod})
                    return

                # ---- Estúdio 3D (GET — Isolado por Usuário) ----
                if path == "/api/estudio/meta":
                    sess = self._exigir_auth("estudio.ver")
                    if not sess:
                        return
                    u = sess["usuario"]
                    ver_todos = pode_inspecionar_todos(u) and (qs.get("escopo") or [""])[0] == "todos"
                    self._send_json({
                        "mesas": PERFIS_MESA,
                        "materiais": DENSIDADE_MATERIAL,
                        "modelos": ctx.db.listar_modelos_estudio(usuario_id=u["id"], ver_todos=ver_todos) if tem_permissao_usuario(u, "biblioteca.usar") else [],
                        "fatiadores": detectar_fatiadores_instalados(),
                        "blender": detectar_blender(),
                        "bpy_presets": PRESETS_BPY,
                        "ollama": ctx.ollama.verificar_status(),
                    })
                    return

                if path == "/api/estudio/bpy/meta":
                    sess = self._exigir_auth("estudio.ver")
                    if not sess:
                        return
                    self._send_json({
                        "blender": detectar_blender(),
                        "presets": PRESETS_BPY,
                    })
                    return

                if path == "/api/sistema/atualizacoes":
                    sess = self._exigir_auth("servidor.gerenciar")
                    if not sess:
                        return
                    self._send_json(verificar_atualizacao(ctx.db))
                    return

                if path.startswith("/api/estudio/modelos/") and path.endswith("/download"):
                    sess = self._exigir_auth("biblioteca.usar")
                    if not sess:
                        return
                    mid = int(path.split("/")[-2])
                    meta, raw_bytes = ctx.db.obter_modelo_estudio(mid, usuario=sess["usuario"])
                    fmt = (qs.get("formato") or ["stl_bin"])[0].lower()
                    tris, _ = parse_malha(meta["arquivo_nome"], raw_bytes)
                    if fmt == "3mf":
                        out_bytes = exportar_3mf(tris, meta["nome"], material=meta.get("material", "PLA"))
                        ext = "3mf"
                    elif fmt == "obj":
                        out_bytes = exportar_obj(tris, meta["nome"])
                        ext = "obj"
                    elif fmt == "stl_ascii":
                        out_bytes = exportar_stl_ascii(tris, meta["nome"])
                        ext = "stl"
                    else:
                        out_bytes = exportar_stl_binario(tris, meta["nome"])
                        ext = "stl"
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"], "download_modelo_3d",
                        f"modelo_3d:{mid}", ip, f"{meta['nome']} ({fmt})", resultado="ok",
                    )
                    slug = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in meta["nome"])[:40] or "modelo"
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Disposition", f'attachment; filename="{slug}.{ext}"')
                    self.send_header("Content-Length", str(len(out_bytes)))
                    self._add_security_headers()
                    self.end_headers()
                    self.wfile.write(out_bytes)
                    return

                # ---- IA Modelagem 3D por Imagens (GET — Isolado por Usuário) ----
                if path == "/api/estudio/recon/projetos":
                    sess = self._exigir_auth("estudio.ver")
                    if not sess:
                        return
                    u = sess["usuario"]
                    ver_todos = pode_inspecionar_todos(u) and (qs.get("escopo") or [""])[0] == "todos"
                    projs = ctx.db.listar_recon3d_projetos(
                        apenas_usuario_id=None if ver_todos else u["id"],
                        incluir_compartilhados=not ver_todos,
                        limite=50,
                    )
                    self._send_json({"projetos": projs})
                    return

                if path.startswith("/api/estudio/recon/projetos/") and "/arquivo/" in path:
                    sess = self._exigir_auth("estudio.ver")
                    if not sess:
                        return
                    partes = path.split("/")
                    pid = int(partes[5])
                    nome_arq = urllib.parse.unquote(partes[7])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"]):
                        ctx.db.registrar_auditoria(
                            sess["usuario"]["id"], sess["usuario"]["username"], "tentativa_idor",
                            f"recon3d:{pid}/arquivo", ip, f"Tentativa de baixar arquivo de outro usuário: {nome_arq}", resultado="negado",
                        )
                        self._send_json({"erro": "Sem permissão para acessar arquivos deste projeto."}, status=403)
                        return
                    if "/" in nome_arq or "\\" in nome_arq or ".." in nome_arq:
                        self._send_json({"erro": "Nome de arquivo inválido."}, status=400)
                        return
                    pasta = ctx.db.pasta_recon3d_projeto(pid).resolve()
                    alvo = (pasta / nome_arq).resolve()
                    if alvo.parent != pasta or not alvo.is_file():
                        self._send_json({"erro": "Imagem não encontrada."}, status=404)
                        return
                    raw = alvo.read_bytes()
                    ctype, _ = mimetypes.guess_type(str(alvo))
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", ctype or "image/png")
                    self.send_header("Content-Length", str(len(raw)))
                    self._add_security_headers()
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if path.startswith("/api/estudio/recon/projetos/") and path.endswith("/download-3mf"):
                    sess = self._exigir_auth("estudio.ver")
                    if not sess:
                        return
                    pid = int(path.split("/")[5])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"]):
                        ctx.db.registrar_auditoria(
                            sess["usuario"]["id"], sess["usuario"]["username"], "tentativa_idor",
                            f"recon3d:{pid}/3mf", ip, "Tentativa de baixar 3MF de outro usuário", resultado="negado",
                        )
                        self._send_json({"erro": "Sem permissão para baixar este projeto."}, status=403)
                        return
                    if not proj.get("aprovado_em") or not proj.get("arquivo_3mf"):
                        self._send_json({"erro": "Aprovação obrigatória pendente antes de baixar o arquivo 3MF."}, status=403)
                        return
                    pasta = ctx.db.pasta_recon3d_projeto(pid).resolve()
                    alvo = (pasta / proj["arquivo_3mf"]).resolve()
                    if alvo.parent != pasta or not alvo.is_file():
                        self._send_json({"erro": "Arquivo 3MF não encontrado no servidor."}, status=404)
                        return
                    raw = alvo.read_bytes()
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"], "download_3mf",
                        f"recon3d:{pid}", ip, proj["arquivo_3mf"], resultado="ok",
                    )
                    slug = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in proj["nome"])[:40] or f"modelo_{pid}"
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "model/3mf")
                    self.send_header("Content-Disposition", f'attachment; filename="{slug}.3mf"')
                    self.send_header("Content-Length", str(len(raw)))
                    self._add_security_headers()
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if path.startswith("/api/estudio/recon/projetos/"):
                    sess = self._exigir_auth("estudio.ver")
                    if not sess:
                        return
                    pid = int(path.split("/")[5])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"]):
                        ctx.db.registrar_auditoria(
                            sess["usuario"]["id"], sess["usuario"]["username"], "tentativa_idor",
                            f"recon3d:{pid}", ip, "Tentativa de abrir projeto 3D de outro usuário", resultado="negado",
                        )
                        self._send_json({"erro": "Sem permissão para visualizar este projeto."}, status=403)
                        return
                    stl_b64 = ""
                    if proj.get("modelo_stl_arquivo"):
                        arq_stl = ctx.db.pasta_recon3d_projeto(pid) / proj["modelo_stl_arquivo"]
                        if arq_stl.is_file():
                            stl_b64 = base64.b64encode(arq_stl.read_bytes()).decode("ascii")
                    self._send_json({"projeto": proj, "stl_base64": stl_b64})
                    return

                if path.startswith("/api/estudio/modelos/"):
                    sess = self._exigir_auth("biblioteca.usar")
                    if not sess:
                        return
                    mid = int(path.rsplit("/", 1)[-1])
                    meta, raw_bytes = ctx.db.obter_modelo_estudio(mid, usuario=sess["usuario"])
                    tris, _ = parse_malha(meta["arquivo_nome"], raw_bytes)
                    imp = (qs.get("impressora") or [meta["impressora"]])[0]
                    mat = (qs.get("material") or [meta["material"]])[0]
                    infill = float((qs.get("infill") or ["20"])[0])
                    camada = float((qs.get("camada") or ["0.20"])[0])
                    suporte = (qs.get("suporte") or ["0"])[0] == "1"
                    analise = analisar_malha(tris, impressora=imp, material=mat, infill_pct=infill, camada_mm=camada, usar_suporte=suporte)
                    stl_b64 = base64.b64encode(exportar_stl_binario(tris, meta["nome"])).decode("ascii")
                    self._send_json({"modelo": meta, "analise": analise, "stl_base64": stl_b64})
                    return

                if path == "/api/vendas":
                    sess = self._exigir_auth("vendas.ver")
                    if not sess:
                        return
                    u = sess["usuario"]
                    ver_todos = pode_inspecionar_todos(u) and (qs.get("escopo") or [""])[0] == "todos"
                    self._send_json({"vendas": ctx.db.listar_vendas(usuario_id=u["id"], ver_todos=ver_todos)})
                    return

                if path == "/api/filamentos":
                    sess = self._exigir_auth("garimpo.ver")
                    if not sess:
                        return
                    mat = (qs.get("material") or [""])[0]
                    self._send_json({
                        "materiais": MATERIAIS_PADRAO,
                        "filamentos": ctx.db.listar_filamentos(tipo_material=mat),
                    })
                    return

                if path == "/api/radar":
                    sess = self._exigir_auth("radar.ver")
                    if not sess:
                        return
                    cat = (qs.get("categoria") or [""])[0]
                    self._send_json({
                        "categorias": list(CATEGORIAS_RADAR.keys()),
                        "oportunidades": ctx.db.listar_radar(categoria=cat),
                    })
                    return

                if path == "/api/agente/status":
                    sess = self._exigir_auth("agente.ver")
                    if not sess:
                        return
                    u = sess["usuario"]
                    perfil_ia = obter_perfil_ia(u["papel"])
                    is_adm = perfil_ia["is_admin"]
                    self._send_json({
                        "ollama": ctx.ollama.verificar_status(),
                        "config": ctx.ollama.get_config(),
                        "perfil_ia": perfil_ia,
                        "memoria_stats": ctx.db.estatisticas_memoria_ia(incluir_admin_only=is_adm, usuario_id=u["id"]),
                        "memorias": ctx.db.listar_memorias_ia(incluir_admin_only=is_adm, incluir_pendentes=is_adm, usuario_id=u["id"], limite=80),
                        "colaboradores": ctx.db.listar_colaboradores_ia(incluir_chave_real=False) if is_adm else [],
                        "pesquisas_profundas": ctx.db.listar_pesquisas_profundas(
                            apenas_usuario_id=None if is_adm else u["id"],
                            limite=15,
                        ),
                        "historico": ctx.db.listar_atividades_agente(usuario_id=u["id"], ver_todos=is_adm, limite=50),
                        "relatorios": ctx.db.listar_relatorios(usuario_id=u["id"], ver_todos=is_adm, limite=20),
                    })
                    return

                if path == "/api/agente/colaboradores":
                    sess = self._exigir_auth("agente.configurar")
                    if not sess:
                        return
                    self._send_json({"colaboradores": ctx.db.listar_colaboradores_ia(incluir_chave_real=False)})
                    return

                if path == "/api/agente/memoria":
                    sess = self._exigir_auth("agente.chat")
                    if not sess:
                        return
                    u = sess["usuario"]
                    perfil_ia = obter_perfil_ia(u["papel"])
                    is_adm = perfil_ia["is_admin"]
                    cat = (qs.get("categoria") or [""])[0]
                    self._send_json({
                        "perfil_ia": perfil_ia,
                        "stats": ctx.db.estatisticas_memoria_ia(incluir_admin_only=is_adm, usuario_id=u["id"]),
                        "memorias": ctx.db.listar_memorias_ia(
                            incluir_admin_only=is_adm,
                            incluir_pendentes=is_adm,
                            usuario_id=u["id"],
                            categoria=cat,
                            limite=100,
                        ),
                    })
                    return

                if path == "/api/agente/chat":
                    sess = self._exigir_auth("agente.chat")
                    if not sess:
                        return
                    u = sess["usuario"]
                    perfil_ia = obter_perfil_ia(u["papel"])
                    self._send_json({
                        "mensagens": ctx.db.listar_chat(u["id"]),
                        "perfil_ia": perfil_ia,
                        "ollama": ctx.ollama.verificar_status(),
                        "memoria_stats": ctx.db.estatisticas_memoria_ia(incluir_admin_only=perfil_ia["is_admin"], usuario_id=u["id"]),
                    })
                    return

                if path == "/api/relatorios":
                    sess = self._exigir_auth("relatorios.ver")
                    if not sess:
                        return
                    u = sess["usuario"]
                    self._send_json({"relatorios": ctx.db.listar_relatorios(usuario_id=u["id"], ver_todos=pode_inspecionar_todos(u))})
                    return

                if path == "/api/notificacoes":
                    sess = self._exigir_auth("notificacoes.ver")
                    if not sess:
                        return
                    cat = (qs.get("categoria") or [""])[0]
                    prio = (qs.get("prioridade") or [""])[0]
                    nao_lidas = (qs.get("nao_lidas") or ["0"])[0] == "1"
                    self._send_json({
                        "notificacoes": ctx.db.listar_notificacoes(
                            sess["usuario"]["id"], categoria=cat, prioridade=prio, apenas_nao_lidas=nao_lidas
                        )
                    })
                    return

                if path == "/api/automacoes":
                    sess = self._exigir_auth("automacoes.gerenciar")
                    if not sess:
                        return
                    self._send_json({"automacoes": ctx.db.listar_automacoes()})
                    return

                if path == "/api/backups":
                    sess = self._exigir_auth("backup.gerenciar")
                    if not sess:
                        return
                    self._send_json({"backups": ctx.db.listar_backups()})
                    return

                if path.startswith("/api/backups/download/"):
                    sess = self._exigir_auth("backup.gerenciar")
                    if not sess:
                        return
                    nome_bkp = urllib.parse.unquote(path.rsplit("/", 1)[-1])
                    arq = ctx.db.obter_arquivo_backup(nome_bkp)
                    raw = arq.read_bytes()
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"], "download_backup",
                        "backup", ip, arq.name, resultado="ok",
                    )
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Disposition", f'attachment; filename="{arq.name}"')
                    self.send_header("Content-Length", str(len(raw)))
                    self._add_security_headers()
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if path == "/api/usuarios":
                    sess = self._exigir_auth("usuarios.gerenciar")
                    if not sess:
                        return
                    incluir_exc = (qs.get("incluir_excluidos") or ["0"])[0] == "1"
                    self._send_json({
                        "usuarios": ctx.db.listar_usuarios(incluir_excluidos=incluir_exc),
                        "modulos_disponiveis": MODULOS_CONFIGURAVEIS,
                        "perms_admin_delegaveis": sorted(PERMS_ADMIN_DELEGAVEIS),
                    })
                    return

                # ---- Central de Administração & Monitoramento da Produção (SUPERADMIN / Admin Autorizado) ----
                if path == "/api/admin/central":
                    sess = self._exigir_auth("admin.central")
                    if not sess:
                        return
                    res = ctx.db.resumo_central_admin()
                    res["usuarios"] = ctx.db.listar_usuarios(incluir_excluidos=False)
                    res["ollama"] = ctx.ollama.verificar_status()
                    res["hash_algoritmo"] = algoritmo_hash_ativo()
                    self._send_json(res)
                    return

                if path.startswith("/api/admin/usuarios/") and path.endswith("/detalhes"):
                    sess = self._exigir_auth("producao.monitorar")
                    if not sess:
                        return
                    uid = int(path.split("/")[4])
                    det = ctx.db.detalhes_usuario_admin(uid)
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"], "inspecionar_usuario",
                        f"usuario:{uid}", ip, f"Consulta administrativa da produção de @{det['usuario']['username']}", resultado="ok",
                    )
                    self._send_json(det)
                    return

                if path == "/api/admin/producao":
                    sess = self._exigir_auth("producao.monitorar")
                    if not sess:
                        return
                    uid_s = (qs.get("usuario_id") or [""])[0].strip()
                    uid_f = int(uid_s) if uid_s.isdigit() else None
                    self._send_json({
                        "eventos": ctx.db.listar_producao(
                            usuario_id=uid_f,
                            categoria=(qs.get("categoria") or [""])[0],
                            tipo_operacao=(qs.get("tipo_operacao") or [""])[0],
                            data_inicio=(qs.get("data_inicio") or [""])[0],
                            data_fim=(qs.get("data_fim") or [""])[0],
                            limite=150,
                        ),
                        "usuarios": [{"id": u["id"], "username": u["username"], "nome_completo": u["nome_completo"]} for u in ctx.db.listar_usuarios()],
                    })
                    return

                if path == "/api/admin/sessoes":
                    sess = self._exigir_auth("usuarios.gerenciar")
                    if not sess:
                        return
                    self._send_json({"sessoes": ctx.db.listar_sessoes_ativas()})
                    return

                if path == "/api/auditoria":
                    sess = self._exigir_auth("auditoria.ver")
                    if not sess:
                        return
                    self._send_json({
                        "logs": ctx.db.listar_auditoria(
                            limite=150,
                            username=(qs.get("username") or [""])[0],
                            acao=(qs.get("acao") or [""])[0],
                            resultado=(qs.get("resultado") or [""])[0],
                        )
                    })
                    return

                if path == "/api/seguranca/acessos":
                    sess = self._exigir_auth("auditoria.ver")
                    if not sess:
                        return
                    uid_s = (qs.get("usuario_id") or [""])[0].strip()
                    self._send_json({
                        "acessos": ctx.db.listar_historico_acessos(
                            usuario_id=int(uid_s) if uid_s.isdigit() else None,
                            apenas_suspeitos=(qs.get("suspeitos") or ["0"])[0] == "1",
                            limite=120,
                        )
                    })
                    return

                # ---- Compartilhamento Explícito & Lixeira Reversível ----
                if path == "/api/compartilhamentos":
                    sess = self._exigir_auth("dashboard.ver")
                    if not sess:
                        return
                    u = sess["usuario"]
                    ver_t = eh_superadmin(u) and (qs.get("escopo") or [""])[0] == "todos"
                    self._send_json({
                        "compartilhamentos": ctx.db.listar_compartilhamentos(usuario_id=u["id"], ver_todos=ver_t),
                    })
                    return

                if path == "/api/lixeira":
                    sess = self._exigir_auth("dashboard.ver")
                    if not sess:
                        return
                    self._send_json(ctx.db.listar_lixeira(sess["usuario"]))
                    return

                # ---- Conformidade LGPD ----
                if path == "/api/lgpd/politica":
                    sess = self._exigir_auth("dashboard.ver")
                    if not sess:
                        return
                    self._send_json({
                        "lei": "Lei Geral de Proteção de Dados Pessoais (Lei nº 13.709/2018)",
                        "finalidade": "Gestão operacional de impressão 3D, modelagem, custeio e segurança multiusuário em servidor local privado.",
                        "dados_coletados": ["Nome completo", "Nome de usuário", "E-mail", "Projetos/modelos 3D criados", "Logs de autenticação e auditoria"],
                        "transparencia_monitoramento": (
                            "O SUPERADMINISTRADOR (proprietário do servidor) pode acompanhar atividades de produção, "
                            "auditoria e projetos conforme as regras internas da plataforma. Senhas nunca são visíveis "
                            "(protegidas por Argon2id) e nenhum dado pessoal é enviado para treinamento externo de IA."
                        ),
                        "retencao_logs_dias": int(ctx.db.get_config("lgpd_retencao_logs_dias", 365) or 365),
                        "direitos_titular": [
                            "Exportar todos os seus dados pessoais e projetos em formato JSON",
                            "Solicitar correção ou exclusão de conta ao SUPERADMINISTRADOR",
                            "Ativar autenticação de dois fatores (2FA TOTP) e encerrar sessões",
                        ],
                        "aceito_em": sess["usuario"].get("lgpd_aceite_em") or "",
                    })
                    return

                if path == "/api/lgpd/meus-dados":
                    sess = self._exigir_auth("dashboard.ver")
                    if not sess:
                        return
                    export = ctx.db.exportar_dados_lgpd_usuario(sess["usuario"]["id"])
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"], "lgpd_exportar_dados",
                        "lgpd", ip, "Titular exportou cópia dos próprios dados", resultado="ok",
                    )
                    self._send_json(export)
                    return

                if path == "/api/config":
                    sess = self._exigir_auth("servidor.gerenciar")
                    if not sess:
                        return
                    self._send_json({"configs": ctx.db.get_all_configs()})
                    return

                if path == "/api/servidor/status":
                    sess = self._exigir_auth("servidor.gerenciar")
                    if not sess:
                        return
                    db_size = ctx.db.db_path.stat().st_size if ctx.db.db_path.exists() else 0
                    uptime_seg = int((datetime.now() - ctx.started_at).total_seconds())
                    self._send_json({
                        "versao": __version__,
                        "lan_ip": obter_ip_local(),
                        "iniciado_em": ctx.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                        "uptime_segundos": uptime_seg,
                        "banco_caminho": str(ctx.db.db_path),
                        "dados_dir": str(ctx.db.db_path.parent),
                        "backups_dir": str(ctx.db.backup_dir),
                        "modelos_dir": str(ctx.db.pasta_modelos_3d()),
                        "banco_tamanho_kb": round(db_size / 1024.0, 1),
                        "hash_algoritmo": algoritmo_hash_ativo(),
                        "criptografia_segredos": "Encrypt-then-MAC (HMAC-SHA256, chave local fora do repositório)",
                        "ollama": ctx.ollama.verificar_status(),
                        "backups_qtd": len(ctx.db.listar_backups()),
                    })
                    return

                self._send_json({"erro": "Rota não encontrada."}, status=404)
            except PermissionError as exc:
                sess_tmp = self._sessao_atual()
                if sess_tmp:
                    ctx.db.registrar_auditoria(
                        sess_tmp["usuario"]["id"], sess_tmp["usuario"]["username"], "tentativa_idor",
                        path, ip, str(exc), resultado="negado",
                    )
                self._send_json({"erro": str(exc)}, status=403)
            except ValueError as exc:
                self._send_json({"erro": str(exc)}, status=404 if "não encontrado" in str(exc).lower() else 400)
            except Exception as exc:
                self._send_json({"erro": str(exc)}, status=500)

        def do_POST(self) -> None:
            self._handle_mutation("POST")

        def do_PUT(self) -> None:
            self._handle_mutation("PUT")

        def do_DELETE(self) -> None:
            self._handle_mutation("DELETE")

        def _handle_mutation(self, method: str) -> None:
            ip = self._client_ip()
            if not ctx.rate_api.permitir(ip):
                self._send_json({"erro": "Muitas requisições. Aguarde alguns segundos."}, status=429)
                return

            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            try:
                max_b = (
                    MAX_RECON_BODY_BYTES if path.startswith("/api/estudio/recon/")
                    else (MAX_STUDIO_BODY_BYTES if path.startswith("/api/estudio/") else MAX_BODY_BYTES)
                )
                body = self._read_json(max_bytes=max_b) if method in ("POST", "PUT") else {}

                # ---- Setup inicial do primeiro SUPERADMINISTRADOR (apenas quando 0 usuários) ----
                if path == "/api/auth/setup-admin" and method == "POST":
                    if ctx.db.contar_usuarios() > 0:
                        self._send_json({"erro": "O SUPERADMINISTRADOR inicial já foi configurado."}, status=403)
                        return
                    user = ctx.db.criar_usuario(
                        body.get("username", ""),
                        body.get("email", ""),
                        body.get("nome_completo", ""),
                        body.get("senha", ""),
                        papel="SUPERADMINISTRADOR",
                    )
                    ctx.db.registrar_auditoria(user["id"], user["username"], "setup_superadmin", "usuarios", ip, "Proprietário SUPERADMINISTRADOR criado", resultado="ok")
                    auth = ctx.db.autenticar(user["username"], body.get("senha", ""), ip=ip, user_agent=self.headers.get("User-Agent", ""))
                    self._send_json(
                        {"ok": True, "usuario": auth["usuario"], "csrf_token": auth["csrf_token"], "session_token": auth["token"]},
                        extra_headers=self._cookie_header(auth["token"]),
                    )
                    return

                # ---- Login (com suporte a 2FA TOTP RFC 6238) ----
                if path == "/api/auth/login" and method == "POST":
                    if not ctx.rate_login.permitir(f"login:{ip}"):
                        self._send_json({"erro": "Muitas tentativas de login deste IP. Aguarde 1 minuto."}, status=429)
                        return
                    auth = ctx.db.autenticar(
                        body.get("login", ""),
                        body.get("senha", ""),
                        ip=ip,
                        user_agent=self.headers.get("User-Agent", ""),
                        totp_codigo=str(body.get("totp_codigo", "") or ""),
                    )
                    if auth.get("requer_2fa"):
                        self._send_json({"ok": False, "requer_2fa": True, "mensagem": auth["mensagem"]}, status=200)
                        return
                    self._send_json(
                        {"ok": True, "usuario": auth["usuario"], "csrf_token": auth["csrf_token"], "session_token": auth["token"]},
                        extra_headers=self._cookie_header(auth["token"]),
                    )
                    return

                # ---- Autenticação de Dois Fatores (2FA TOTP) ----
                if path == "/api/auth/2fa/iniciar" and method == "POST":
                    sess = self._exigir_auth(verificar_csrf=True)
                    if not sess:
                        return
                    setup = ctx.db.iniciar_configuracao_2fa(sess["usuario"]["id"])
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "2fa_iniciar", "auth", ip, "Configuração 2FA TOTP iniciada", resultado="ok")
                    self._send_json({"ok": True, **setup})
                    return

                if path == "/api/auth/2fa/confirmar" and method == "POST":
                    sess = self._exigir_auth(verificar_csrf=True)
                    if not sess:
                        return
                    res = ctx.db.confirmar_ativacao_2fa(sess["usuario"]["id"], str(body.get("codigo", "")))
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "2fa_ativado", "auth", ip, "Autenticação 2FA ativada com sucesso", resultado="ok")
                    self._send_json(res)
                    return

                if path == "/api/auth/2fa/desativar" and method == "POST":
                    sess = self._exigir_auth(verificar_csrf=True)
                    if not sess:
                        return
                    res = ctx.db.desativar_2fa(sess["usuario"]["id"])
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "2fa_desativado", "auth", ip, "Autenticação 2FA desativada", resultado="ok")
                    self._send_json(res)
                    return

                # ---- Sincronização em Lote do Cache Offline (Idempotente) ----
                if path == "/api/sync/lote" and method == "POST":
                    sess = self._exigir_auth(verificar_csrf=True)
                    if not sess:
                        return
                    ops = body.get("operacoes") or []
                    if not isinstance(ops, list) or len(ops) > 200:
                        raise ValueError("Envie uma lista válida de até 200 operações para sincronizar.")
                    u = sess["usuario"]
                    papel = u["papel"]
                    perfil_ia = obter_perfil_ia(papel)
                    resultados: list[dict] = []
                    qtd_ok = 0
                    qtd_dup = 0
                    qtd_err = 0

                    for op in ops:
                        tx_id = str(op.get("client_tx_id") or "").strip()
                        tipo = str(op.get("tipo") or "").strip()
                        payload_op = op.get("payload") or {}
                        criado_cli = str(op.get("criado_em") or "")
                        if not tx_id or not tipo:
                            qtd_err += 1
                            resultados.append({"client_tx_id": tx_id, "status": "erro", "erro": "Operação sem client_tx_id ou tipo."})
                            continue

                        prev = ctx.db.sync_ja_processada(tx_id)
                        if prev:
                            qtd_dup += 1
                            resultados.append({"client_tx_id": tx_id, "status": "ja_sincronizado", "recurso_id": prev.get("recurso_id")})
                            continue

                        try:
                            recurso_id = None
                            if tipo == "criar_produto":
                                if not tem_permissao_usuario(u, "produtos.editar"):
                                    raise PermissionError("Sem permissão para cadastrar produtos.")
                                prod = ctx.db.salvar_produto(payload_op, usuario_id=u["id"], usuario=u)
                                recurso_id = prod["id"]
                            elif tipo == "registrar_venda":
                                if not tem_permissao_usuario(u, "vendas.registrar"):
                                    raise PermissionError("Sem permissão para registrar vendas.")
                                venda = ctx.db.registrar_venda(payload_op, usuario_id=u["id"])
                                recurso_id = venda["id"]
                            elif tipo == "ensinar_ia":
                                if not tem_permissao_usuario(u, "agente.chat"):
                                    raise PermissionError("Sem permissão para ensinar a IA.")
                                is_adm = perfil_ia["is_admin"]
                                esc_req = str(payload_op.get("escopo", "COMPARTILHADO")).upper()
                                esc = "ADMIN_ONLY" if (is_adm and esc_req == "ADMIN_ONLY") else ("COMPARTILHADO" if is_adm else "PRIVADO_USUARIO")
                                mem = ctx.db.salvar_memoria_ia(
                                    categoria=str(payload_op.get("categoria", "regra_negocio")),
                                    chave=str(payload_op.get("chave") or f"sync_{tx_id[:16]}"),
                                    conteudo=str(payload_op.get("conteudo", "")),
                                    fonte="sync_offline",
                                    escopo=esc,
                                    status="ativo" if is_adm else "pendente_aprovacao",
                                    confianca=0.95 if is_adm else 0.78,
                                    criado_por=u["username"],
                                    usuario_id=u["id"],
                                )
                                recurso_id = mem["id"]
                            elif tipo == "marcar_notif_lida":
                                if not tem_permissao_usuario(u, "notificacoes.ver"):
                                    raise PermissionError("Sem permissão para notificações.")
                                nid = payload_op.get("id")
                                ctx.db.marcar_notificacao_lida(int(nid) if nid is not None else None, u["id"])
                            else:
                                raise ValueError(f"Tipo de operação offline não suportado: {tipo}")

                            ctx.db.registrar_sync_transacao(tx_id, u["id"], tipo, recurso_id, criado_cli)
                            qtd_ok += 1
                            resultados.append({"client_tx_id": tx_id, "status": "sincronizado", "recurso_id": recurso_id})
                        except Exception as exc_op:
                            qtd_err += 1
                            resultados.append({"client_tx_id": tx_id, "status": "erro", "erro": str(exc_op)})

                    if qtd_ok > 0:
                        ctx.db.registrar_auditoria(
                            u["id"], u["username"], "sync_offline_lote", "sistema", ip,
                            f"{qtd_ok} sincronizado(s), {qtd_dup} duplicado(s), {qtd_err} erro(s)",
                        )
                        ctx.db.criar_notificacao(
                            "sistema", "media",
                            f"Cache offline transferido ({qtd_ok} registro(s))",
                            f"Dados salvos offline por {u['username']} foram transferidos com segurança para o banco local.",
                            "#dashboard",
                        )
                    self._send_json({
                        "ok": True,
                        "sincronizados": qtd_ok,
                        "duplicados": qtd_dup,
                        "erros": qtd_err,
                        "resultados": resultados,
                    })
                    return

                # ---- Logout ----
                if path == "/api/auth/logout" and method == "POST":
                    sess = self._sessao_atual()
                    if sess:
                        ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "logout", "auth", ip, "")
                    ctx.db.encerrar_sessao(self._get_cookie_token())
                    self._send_json({"ok": True}, extra_headers=self._cookie_header("", limpar=True))
                    return

                # ---- Trocar própria senha ----
                if path == "/api/auth/change-password" and method == "POST":
                    sess = self._exigir_auth(verificar_csrf=True)
                    if not sess:
                        return
                    nova = str(body.get("nova_senha", ""))
                    ctx.db.atualizar_usuario(sess["usuario"]["id"], nova_senha=nova, precisa_trocar_senha=False)
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "alterar_senha", "auth", ip, "Senha atualizada pelo próprio usuário")
                    self._send_json({"ok": True}, extra_headers=self._cookie_header("", limpar=True))
                    return

                # ---- Calculadora ----
                if path == "/api/calc/calcular" and method == "POST":
                    sess = self._exigir_auth("calculadora.usar", verificar_csrf=True)
                    if not sess:
                        return
                    res = calcular_rentabilidade_completa(body, ctx.scheduler.indicadores_cache)
                    self._send_json({"resultado": res})
                    return

                if path == "/api/calc/precificar" and method == "POST":
                    sess = self._exigir_auth("calculadora.usar", verificar_csrf=True)
                    if not sess:
                        return
                    rel = precificar_produto_completo(body, ctx.scheduler.indicadores_cache)
                    self._send_json({"precificacao": rel})
                    return

                if path == "/api/calc/simular" and method == "POST":
                    sess = self._exigir_auth("calculadora.usar", verificar_csrf=True)
                    if not sess:
                        return
                    precos_kg = [float(x) for x in body.get("precos_kg", [75, 95, 115])]
                    precos_v = [float(x) for x in body.get("precos_venda", [29.90, 39.90, 49.90])]
                    cen = simular_cenarios(body.get("params", {}), precos_kg, precos_v, ctx.scheduler.indicadores_cache)
                    self._send_json({"cenarios": cen})
                    return

                # ---- Estúdio 3D (POST / DELETE) ----
                if path == "/api/estudio/upload" and method == "POST":
                    sess = self._exigir_auth("estudio.ver", verificar_csrf=True)
                    if not sess:
                        return
                    nome_arq = str(body.get("nome_arquivo") or "modelo.stl")
                    b64 = str(body.get("conteudo_base64") or "")
                    if not b64:
                        raise ValueError("Nenhum arquivo enviado.")
                    raw = base64.b64decode(b64)
                    tris, fmt = parse_malha(nome_arq, raw)
                    tris = transformar_malha(tris, centralizar_mesa=True)
                    analise = analisar_malha(
                        tris,
                        impressora=str(body.get("impressora", "anycubic_kobra_x")),
                        material=str(body.get("material", "PLA")),
                        infill_pct=float(body.get("infill_pct", 20)),
                        camada_mm=float(body.get("camada_mm", 0.20)),
                        paredes=int(body.get("paredes", 2)),
                        usar_suporte=bool(body.get("usar_suporte", False)),
                    )
                    stl_b64 = base64.b64encode(exportar_stl_binario(tris, nome_arq)).decode("ascii")
                    self._send_json({"ok": True, "formato_origem": fmt, "analise": analise, "stl_base64": stl_b64})
                    return

                if path == "/api/estudio/gerar" and method == "POST":
                    sess = self._exigir_auth("estudio.ver", verificar_csrf=True)
                    if not sess:
                        return
                    tris, nome_gerado = gerar_peca_parametrica(str(body.get("tipo", "organizador")), body)
                    analise = analisar_malha(
                        tris,
                        impressora=str(body.get("impressora", "anycubic_kobra_x")),
                        material=str(body.get("material", "PLA")),
                        infill_pct=float(body.get("infill_pct", 20)),
                        camada_mm=float(body.get("camada_mm", 0.20)),
                        paredes=int(body.get("paredes", 2)),
                        usar_suporte=bool(body.get("usar_suporte", False)),
                    )
                    stl_b64 = base64.b64encode(exportar_stl_binario(tris, nome_gerado)).decode("ascii")
                    self._send_json({"ok": True, "nome": nome_gerado, "analise": analise, "stl_base64": stl_b64})
                    return

                if path == "/api/estudio/transformar" and method == "POST":
                    sess = self._exigir_auth("estudio.ver", verificar_csrf=True)
                    if not sess:
                        return
                    b64 = str(body.get("stl_base64") or "")
                    if not b64:
                        raise ValueError("Carregue ou gere um modelo 3D primeiro.")
                    tris, _ = parse_malha("modelo.stl", base64.b64decode(b64))
                    tris = transformar_malha(
                        tris,
                        escala_x=float(body.get("escala_x", 1.0)),
                        escala_y=float(body.get("escala_y", 1.0)),
                        escala_z=float(body.get("escala_z", 1.0)),
                        rot_x_deg=float(body.get("rot_x_deg", 0.0)),
                        rot_y_deg=float(body.get("rot_y_deg", 0.0)),
                        rot_z_deg=float(body.get("rot_z_deg", 0.0)),
                        espelhar_x=bool(body.get("espelhar_x", False)),
                        centralizar_mesa=bool(body.get("centralizar_mesa", True)),
                    )
                    analise = analisar_malha(
                        tris,
                        impressora=str(body.get("impressora", "anycubic_kobra_x")),
                        material=str(body.get("material", "PLA")),
                        infill_pct=float(body.get("infill_pct", 20)),
                        camada_mm=float(body.get("camada_mm", 0.20)),
                        paredes=int(body.get("paredes", 2)),
                        usar_suporte=bool(body.get("usar_suporte", False)),
                    )
                    stl_b64 = base64.b64encode(exportar_stl_binario(tris, "editado")).decode("ascii")
                    self._send_json({"ok": True, "analise": analise, "stl_base64": stl_b64})
                    return

                if path == "/api/estudio/converter" and method == "POST":
                    sess = self._exigir_auth("conversao.usar", verificar_csrf=True)
                    if not sess:
                        return
                    self._verificar_cotas_usuario(sess["usuario"], contar_tarefa=True)
                    b64 = str(body.get("stl_base64") or "")
                    if not b64:
                        raise ValueError("Nenhum modelo carregado para converter.")
                    nome = str(body.get("nome") or "modelo_3d")
                    fmt = str(body.get("formato_destino") or "stl_bin").lower()
                    tris, _ = parse_malha("modelo.stl", base64.b64decode(b64))
                    if fmt == "3mf":
                        out_bytes = exportar_3mf(tris, nome)
                        ext = "3mf"
                    elif fmt == "obj":
                        out_bytes = exportar_obj(tris, nome)
                        ext = "obj"
                    elif fmt == "stl_ascii":
                        out_bytes = exportar_stl_ascii(tris, nome)
                        ext = "stl"
                    else:
                        out_bytes = exportar_stl_binario(tris, nome)
                        ext = "stl"
                    ctx.db.registrar_evento_producao(
                        sess["usuario"]["id"], sess["usuario"]["username"], "conversao_3d",
                        categoria="estudio_3d", titulo=f"{nome} -> .{ext}", detalhes=f"{len(out_bytes)} bytes",
                    )
                    slug = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in nome)[:40] or "modelo_3d"
                    self._send_json({
                        "ok": True,
                        "nome_arquivo": f"{slug}.{ext}",
                        "formato": fmt,
                        "tamanho_bytes": len(out_bytes),
                        "conteudo_base64": base64.b64encode(out_bytes).decode("ascii"),
                    })
                    return

                if path == "/api/estudio/salvar" and method == "POST":
                    sess = self._exigir_auth("estudio.editar", verificar_csrf=True)
                    if not sess:
                        return
                    b64 = str(body.get("stl_base64") or "")
                    if not b64:
                        raise ValueError("Carregue ou gere um modelo antes de salvar.")
                    nome = str(body.get("nome") or "Modelo 3D").strip()
                    categoria = str(body.get("categoria") or "Personalizado").strip()
                    raw = base64.b64decode(b64)
                    self._verificar_cotas_usuario(sess["usuario"], bytes_adicionais=len(raw), contar_tarefa=True)
                    tris, _ = parse_malha("modelo.stl", raw)
                    analise = analisar_malha(
                        tris,
                        impressora=str(body.get("impressora", "anycubic_kobra_x")),
                        material=str(body.get("material", "PLA")),
                        infill_pct=float(body.get("infill_pct", 20)),
                        camada_mm=float(body.get("camada_mm", 0.20)),
                        paredes=int(body.get("paredes", 2)),
                        usar_suporte=bool(body.get("usar_suporte", False)),
                    )
                    salvo = ctx.db.salvar_modelo_estudio(
                        usuario_id=sess["usuario"]["id"],
                        nome=nome,
                        categoria=categoria,
                        formato="stl",
                        conteudo_bytes=exportar_stl_binario(tris, nome),
                        analise=analise,
                    )
                    ctx.db.registrar_evento_producao(
                        sess["usuario"]["id"], sess["usuario"]["username"], "salvar_modelo_3d",
                        categoria="estudio_3d", recurso_tipo="modelo_3d", recurso_id=salvo["id"], titulo=salvo["nome"],
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "salvar_modelo_estudio", "estudio_3d", ip, f"ID {salvo['id']} - {salvo['nome']}", resultado="ok",
                    )
                    self._send_json({"ok": True, "modelo": salvo, "modelos": ctx.db.listar_modelos_estudio(usuario_id=sess["usuario"]["id"], ver_todos=False)})
                    return

                if path.startswith("/api/estudio/modelos/") and method == "DELETE":
                    sess = self._exigir_auth("estudio.editar", verificar_csrf=True)
                    if not sess:
                        return
                    mid = int(path.rsplit("/", 1)[-1])
                    ctx.db.excluir_modelo_estudio(mid, usuario=sess["usuario"], definitivo=False)
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "excluir_modelo_estudio", f"modelo_3d:{mid}", ip, f"Enviado para lixeira (ID {mid})", resultado="ok",
                    )
                    self._send_json({"ok": True, "modelos": ctx.db.listar_modelos_estudio(usuario_id=sess["usuario"]["id"], ver_todos=False)})
                    return

                if path == "/api/estudio/abrir-fatiador" and method == "POST":
                    sess = self._exigir_auth("estudio.editar", verificar_csrf=True)
                    if not sess:
                        return
                    b64 = str(body.get("stl_base64") or "")
                    if not b64:
                        raise ValueError("Carregue ou gere uma peça antes de enviar ao fatiador.")
                    fid = str(body.get("fatiador_id") or "")
                    nome = str(body.get("nome") or "peca_3d")
                    res = abrir_stl_no_fatiador(fid, base64.b64decode(b64), nome, ctx.db.pasta_modelos_3d() / "export_fatiador")
                    ctx.db.registrar_evento_producao(
                        sess["usuario"]["id"], sess["usuario"]["username"], "abrir_fatiador",
                        categoria="impressao", titulo=nome, detalhes=res["fatiador"],
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "abrir_fatiador", "estudio_3d", ip, f"{res['fatiador']} -> {nome}", resultado="ok",
                    )
                    self._send_json({"ok": True, **res})
                    return

                # ---- Blender Python API (bpy) no Estúdio 3D ----
                if path == "/api/estudio/bpy/executar" and method == "POST":
                    sess = self._exigir_auth("estudio.editar", verificar_csrf=True)
                    if not sess:
                        return
                    self._verificar_cotas_usuario(sess["usuario"], contar_tarefa=True)
                    codigo = str(body.get("codigo") or "")
                    stl_b64_in = str(body.get("stl_base64") or "")
                    stl_raw = base64.b64decode(stl_b64_in) if stl_b64_in else None
                    res = executar_script_bpy(
                        codigo,
                        stl_raw,
                        nome_objeto=str(body.get("nome") or "Cube"),
                        impressora=str(body.get("impressora", "anycubic_kobra_x")),
                        material=str(body.get("material", "PLA")),
                        infill_pct=float(body.get("infill_pct", 20)),
                        camada_mm=float(body.get("camada_mm", 0.20)),
                        paredes=int(body.get("paredes", 2)),
                        usar_suporte=bool(body.get("usar_suporte", False)),
                    )
                    ctx.db.registrar_evento_producao(
                        sess["usuario"]["id"], sess["usuario"]["username"], "executar_bpy",
                        categoria="estudio_3d", titulo=str(body.get("nome") or "Script bpy"),
                        detalhes=f"{res['motor']} ({res['duracao_ms']} ms)",
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "executar_bpy", "estudio_3d", ip, f"{res['motor']} ({len(codigo)} chars)", resultado="ok",
                    )
                    self._send_json(res)
                    return

                if path == "/api/estudio/bpy/gerar-ia" and method == "POST":
                    sess = self._exigir_auth("estudio.editar", verificar_csrf=True)
                    if not sess:
                        return
                    res = gerar_script_bpy_com_ia(
                        ctx.ollama,
                        sess["usuario"],
                        str(body.get("pedido") or ""),
                        analise_atual=body.get("analise"),
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "gerar_script_bpy_ia", "estudio_3d", ip, f"Modelo: {res['modelo']}", resultado="ok",
                    )
                    self._send_json(res)
                    return

                if path == "/api/sistema/preparar-atualizacao" and method == "POST":
                    sess = self._exigir_auth("servidor.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    bkp = ctx.db.criar_backup(f"pre_update_v{__version__}")
                    info = verificar_atualizacao(ctx.db)
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "preparar_atualizacao", "sistema", ip, f"Backup: {bkp['arquivo']}",
                    )
                    self._send_json({"ok": True, "backup": bkp, "atualizacao": info})
                    return

                # ---- IA Modelagem 3D por Imagens (POST / DELETE — Isolado por Usuário) ----
                if path == "/api/estudio/recon/projetos" and method == "POST":
                    sess = self._exigir_auth("ia_modelagem.usar", verificar_csrf=True)
                    if not sess:
                        return
                    self._verificar_cotas_usuario(sess["usuario"], contar_tarefa=True)
                    proj = ctx.db.criar_recon3d_projeto(
                        sess["usuario"]["id"],
                        sess["usuario"]["username"],
                        body.get("nome", "Objeto Reconstruído 3D"),
                        modo_uso=body.get("modo_uso", "visual"),
                        observacoes=body.get("observacoes", ""),
                        medidas=body.get("medidas") or {},
                    )
                    ctx.db.registrar_evento_producao(
                        sess["usuario"]["id"], sess["usuario"]["username"], "recon3d_criar",
                        categoria="ia_modelagem", recurso_tipo="recon3d", recurso_id=proj["id"], titulo=proj["nome"],
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "recon3d_criar", f"recon3d:{proj['id']}", ip, f"Projeto #{proj['id']} - {proj['nome']}", resultado="ok",
                    )
                    self._send_json({"ok": True, "projeto": proj})
                    return

                if path.startswith("/api/estudio/recon/projetos/") and method == "DELETE":
                    sess = self._exigir_auth("ia_modelagem.usar", verificar_csrf=True)
                    if not sess:
                        return
                    pid = int(path.split("/")[5])
                    ctx.db.excluir_recon3d_projeto(pid, usuario=sess["usuario"], definitivo=False)
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "excluir_projeto_recon3d", f"recon3d:{pid}", ip, f"Projeto #{pid} movido para lixeira", resultado="ok",
                    )
                    self._send_json({"ok": True})
                    return

                if path.startswith("/api/estudio/recon/projetos/") and path.endswith("/midia") and method == "POST":
                    sess = self._exigir_auth("ia_modelagem.usar", verificar_csrf=True)
                    if not sess:
                        return
                    pid = int(path.split("/")[5])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"], exigir_escrita=True):
                        raise PermissionError("Sem permissão para enviar arquivos neste projeto.")

                    pasta = ctx.db.pasta_recon3d_projeto(pid)
                    arquivos = list(proj["arquivos"])
                    tipo_midia = str(body.get("tipo", "imagem")).lower()
                    nome_orig = str(body.get("nome_arquivo", "midia.png"))
                    b64 = str(body.get("conteudo_base64", ""))
                    if not b64:
                        raise ValueError("Conteúdo do arquivo vazio.")
                    if "," in b64[:80]:
                        b64 = b64.split(",", 1)[1]
                    raw = base64.b64decode(b64)
                    self._verificar_cotas_usuario(sess["usuario"], bytes_adicionais=len(raw))

                    novos_itens: list[dict] = []
                    if tipo_midia == "video" or nome_orig.lower().endswith((".mp4", ".mov", ".webm", ".avi", ".mkv")):
                        if len(raw) > MAX_VIDEO_BYTES:
                            raise ValueError("Vídeo excede o limite de 45 MB.")
                        ext = nome_orig.lower().rsplit(".", 1)[-1] if "." in nome_orig else "mp4"
                        if ext not in ("mp4", "mov", "webm", "avi", "mkv"):
                            ext = "mp4"
                        vid_name = f"video_orig_{int(time.time())}.{ext}"
                        vid_path = pasta / vid_name
                        vid_path.write_bytes(raw)
                        quadros = extrair_quadros_video(vid_path, pasta, max_quadros=8)
                        novos_itens.extend(quadros)
                    else:
                        if len(arquivos) >= MAX_IMAGENS_PROJETO:
                            raise ValueError(f"Máximo de {MAX_IMAGENS_PROJETO} imagens por projeto atingido.")
                        ang = str(body.get("angulo", "frente")).lower()
                        if ang not in ANGULOS_VALIDOS:
                            ang = "extra"
                        _, png_limpo = decodificar_imagem_segura(raw, max_lado=960)
                        img_name = f"foto_{len(arquivos) + 1:02d}_{ang}_{int(time.time()) % 10000}.png"
                        (pasta / img_name).write_bytes(png_limpo)
                        novos_itens.append({
                            "arquivo": img_name,
                            "angulo": ang,
                            "origem": "foto",
                            "nome_original": nome_orig[:80],
                        })

                    arquivos.extend(novos_itens)
                    arquivos_final = arquivos[:MAX_IMAGENS_PROJETO]
                    auto_rec = None
                    if body.get("auto_reconhecer", True):
                        try:
                            auto_rec = reconhecer_e_medir_foto_automatico(
                                pasta,
                                arquivos_final,
                                nome_atual=proj.get("nome", ""),
                                observacoes=proj.get("observacoes", ""),
                                ollama_agent=ctx.ollama,
                            )
                        except Exception:
                            auto_rec = None

                    upd_k: dict[str, Any] = {
                        "arquivos_json": arquivos_final,
                        "status": "rascunho",
                        "etapa_atual": (
                            f"IA reconheceu '{auto_rec['objeto_nome']}' ({auto_rec['medidas_auto_mm']['largura_mm']}×{auto_rec['medidas_auto_mm']['profundidade_mm']}×{auto_rec['medidas_auto_mm']['altura_mm']} mm) automaticamente!"
                            if auto_rec else f"{len(arquivos_final)} imagem(ns) pronta(s) para análise e reconstrução 3D."
                        ),
                    }
                    if auto_rec:
                        # Preenche medidas automaticamente se o usuário ainda não digitou medidas manuais
                        meds_atuais = dict(proj.get("medidas") or {})
                        if not any(meds_atuais.get(k) for k in ("altura_mm", "largura_mm", "profundidade_mm", "diametro_mm")):
                            ma = auto_rec["medidas_auto_mm"]
                            meds_atuais.update({
                                "altura_mm": ma["altura_mm"],
                                "largura_mm": ma["largura_mm"],
                                "profundidade_mm": ma["profundidade_mm"],
                            })
                            if ma.get("diametro_mm"):
                                meds_atuais["diametro_mm"] = ma["diametro_mm"]
                            if ma.get("espessura_mm"):
                                meds_atuais["espessura_mm"] = ma["espessura_mm"]
                            upd_k["medidas_json"] = meds_atuais
                        if proj.get("nome", "").lower() in ("meu objeto 3d", "objeto reconstruído 3d", ""):
                            upd_k["nome"] = auto_rec["objeto_nome"]
                        analise_prev = dict(proj.get("analise") or {})
                        analise_prev["auto_reconhecimento"] = auto_rec
                        upd_k["analise_json"] = analise_prev

                    proj_upd = ctx.db.atualizar_recon3d_projeto(pid, **upd_k)
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "upload_midia_recon3d", f"recon3d:{pid}", ip, f"{len(novos_itens)} arquivo(s) ({len(raw)} bytes)", resultado="ok",
                    )
                    self._send_json({"ok": True, "adicionados": novos_itens, "auto_reconhecimento": auto_rec, "projeto": proj_upd})
                    return

                if path.startswith("/api/estudio/recon/projetos/") and path.endswith("/auto-reconhecer") and method == "POST":
                    sess = self._exigir_auth("ia_modelagem.usar", verificar_csrf=True)
                    if not sess:
                        return
                    pid = int(path.split("/")[5])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"], exigir_escrita=True):
                        raise PermissionError("Sem permissão para analisar este projeto.")
                    pasta = ctx.db.pasta_recon3d_projeto(pid)
                    auto_rec = reconhecer_e_medir_foto_automatico(
                        pasta,
                        proj["arquivos"],
                        nome_atual=str(body.get("nome") or proj.get("nome", "")),
                        observacoes=str(body.get("observacoes") or proj.get("observacoes", "")),
                        ollama_agent=ctx.ollama,
                    )
                    analise_prev = dict(proj.get("analise") or {})
                    analise_prev["auto_reconhecimento"] = auto_rec
                    proj_upd = ctx.db.atualizar_recon3d_projeto(
                        pid,
                        analise_json=analise_prev,
                        etapa_atual=f"IA reconheceu '{auto_rec['objeto_nome']}' automaticamente ({auto_rec['motor_visao']}).",
                    )
                    self._send_json({"ok": True, "auto_reconhecimento": auto_rec, "projeto": proj_upd})
                    return

                if path.startswith("/api/estudio/recon/projetos/") and path.endswith("/medidas") and method == "POST":
                    sess = self._exigir_auth("ia_modelagem.usar", verificar_csrf=True)
                    if not sess:
                        return
                    pid = int(path.split("/")[5])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"], exigir_escrita=True):
                        raise PermissionError("Sem permissão para alterar medidas deste projeto.")
                    upd_campos: dict[str, Any] = {"medidas_json": body.get("medidas") or {}}
                    if "nome" in body and body["nome"]:
                        upd_campos["nome"] = body["nome"]
                    if "modo_uso" in body and body["modo_uso"]:
                        upd_campos["modo_uso"] = body["modo_uso"]
                    if "observacoes" in body:
                        upd_campos["observacoes"] = body["observacoes"]
                    proj_upd = ctx.db.atualizar_recon3d_projeto(pid, **upd_campos)
                    self._send_json({"ok": True, "projeto": proj_upd})
                    return

                if path.startswith("/api/estudio/recon/projetos/") and path.endswith("/processar") and method == "POST":
                    sess = self._exigir_auth("ia_modelagem.usar", verificar_csrf=True)
                    if not sess:
                        return
                    pid = int(path.split("/")[5])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"], exigir_escrita=True):
                        raise PermissionError("Sem permissão para processar este projeto.")
                    self._verificar_cotas_usuario(sess["usuario"], contar_tarefa=True)
                    if not proj["arquivos"]:
                        raise ValueError("Envie pelo menos uma foto ou vídeo antes de reconstruir o modelo 3D.")
                    if body.get("medidas"):
                        ctx.db.atualizar_recon3d_projeto(pid, medidas_json=body["medidas"])
                    if body.get("simulacao_params"):
                        ctx.db.atualizar_recon3d_projeto(pid, simulacao_params_json=body["simulacao_params"])
                    res = ctx.recon3d.iniciar_processamento(pid, sess["usuario"]["id"], ctx.scheduler.indicadores_cache)
                    ctx.db.registrar_evento_producao(
                        sess["usuario"]["id"], sess["usuario"]["username"], "recon3d_processar",
                        categoria="ia_modelagem", recurso_tipo="recon3d", recurso_id=pid, titulo=proj["nome"], status="processando",
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "recon3d_processar", f"recon3d:{pid}", ip, f"Projeto #{pid}", resultado="ok",
                    )
                    self._send_json(res)
                    return

                if path.startswith("/api/estudio/recon/projetos/") and path.endswith("/cancelar") and method == "POST":
                    sess = self._exigir_auth("ia_modelagem.usar", verificar_csrf=True)
                    if not sess:
                        return
                    pid = int(path.split("/")[5])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"], exigir_escrita=True):
                        raise PermissionError("Sem permissão para cancelar este projeto.")
                    ok_c = ctx.recon3d.cancelar(pid)
                    self._send_json({"ok": True, "cancelado": ok_c})
                    return

                if path.startswith("/api/estudio/recon/projetos/") and path.endswith("/editar") and method == "POST":
                    sess = self._exigir_auth("ia_modelagem.usar", verificar_csrf=True)
                    if not sess:
                        return
                    pid = int(path.split("/")[5])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"], exigir_escrita=True):
                        raise PermissionError("Sem permissão para editar este projeto.")
                    pasta = ctx.db.pasta_recon3d_projeto(pid)
                    arq_curr = pasta / (proj.get("modelo_stl_arquivo") or "modelo_atual.stl")
                    arq_orig = pasta / (proj.get("modelo_original_stl") or "modelo_original.stl")
                    if not arq_curr.is_file():
                        raise ValueError("Construa o modelo 3D antes de editar.")

                    acao = str(body.get("acao", "comando")).lower()
                    if acao == "restaurar_original":
                        if not arq_orig.is_file():
                            raise ValueError("Backup do modelo original não encontrado.")
                        tris_novos = parse_stl(arq_orig.read_bytes())
                        desc_ed = "Modelo restaurado para a versão original reconstruída."
                    elif acao == "dimensoes":
                        tris_atual = parse_stl(arq_curr.read_bytes())
                        tris_novos = redimensionar_malha_mm(
                            tris_atual,
                            largura_x_mm=body.get("largura_x_mm"),
                            profundidade_y_mm=body.get("profundidade_y_mm"),
                            altura_z_mm=body.get("altura_z_mm"),
                            proporcional=bool(body.get("proporcional", True)),
                        )
                        desc_ed = (
                            f"Dimensões ajustadas manualmente "
                            f"(L={body.get('largura_x_mm') or 'auto'} / P={body.get('profundidade_y_mm') or 'auto'} / "
                            f"A={body.get('altura_z_mm') or 'auto'} mm, proporcional={bool(body.get('proporcional', True))})."
                        )
                    else:
                        tris_atual = parse_stl(arq_curr.read_bytes())
                        tris_novos, desc_ed = editar_modelo_por_comando(tris_atual, str(body.get("comando", "")))

                    verif = verificar_e_reparar_malha(tris_novos, proj.get("analise") or {})
                    stl_bytes = exportar_stl_binario(verif["tris"], proj["nome"])
                    arq_curr.write_bytes(stl_bytes)
                    sim = simular_impressao_e_custos(verif["tris"], proj.get("simulacao_params") or {}, ctx.scheduler.indicadores_cache)

                    hist = list(proj.get("historico_edicoes") or [])
                    hist.append({
                        "data": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "usuario": sess["usuario"]["username"],
                        "acao": desc_ed,
                    })
                    proj_upd = ctx.db.atualizar_recon3d_projeto(
                        pid,
                        status="aguardando_aprovacao",
                        etapa_atual=desc_ed,
                        arquivo_3mf="",
                        aprovado_por="",
                        aprovado_em="",
                        qualidade=verif["qualidade"],
                        problemas_json=verif["problemas"],
                        simulacao_json=sim,
                        historico_edicoes_json=hist[-30:],
                    )
                    ctx.db.registrar_evento_producao(
                        sess["usuario"]["id"], sess["usuario"]["username"], "editar_modelo_3d",
                        categoria="ia_modelagem", recurso_tipo="recon3d", recurso_id=pid, titulo=proj["nome"], detalhes=desc_ed,
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "editar_modelo_3d", f"recon3d:{pid}", ip, desc_ed, resultado="ok",
                    )
                    self._send_json({
                        "ok": True,
                        "descricao": desc_ed,
                        "projeto": proj_upd,
                        "stl_base64": base64.b64encode(stl_bytes).decode("ascii"),
                    })
                    return

                if path.startswith("/api/estudio/recon/projetos/") and path.endswith("/simular") and method == "POST":
                    sess = self._exigir_auth("ia_modelagem.usar", verificar_csrf=True)
                    if not sess:
                        return
                    pid = int(path.split("/")[5])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"], exigir_escrita=False):
                        raise PermissionError("Sem permissão para simular este projeto.")
                    pasta = ctx.db.pasta_recon3d_projeto(pid)
                    arq_curr = pasta / (proj.get("modelo_stl_arquivo") or "modelo_atual.stl")
                    if not arq_curr.is_file():
                        raise ValueError("Reconstrua o modelo 3D antes de simular custos.")
                    tris = parse_stl(arq_curr.read_bytes())
                    sim = simular_impressao_e_custos(tris, body, ctx.scheduler.indicadores_cache)
                    proj_upd = ctx.db.atualizar_recon3d_projeto(
                        pid,
                        simulacao_params_json=body,
                        simulacao_json=sim,
                    )
                    self._send_json({"ok": True, "simulacao": sim, "projeto": proj_upd})
                    return

                if path.startswith("/api/estudio/recon/projetos/") and path.endswith("/aprovar-gerar-3mf") and method == "POST":
                    sess = self._exigir_auth("ia_modelagem.usar", verificar_csrf=True)
                    if not sess:
                        return
                    if not body.get("confirmado_pelo_usuario"):
                        raise ValueError("Aprovação explícita obrigatória antes de gerar o arquivo 3MF.")
                    pid = int(path.split("/")[5])
                    proj = ctx.db.obter_recon3d_projeto(pid)
                    if not ctx.db.usuario_pode_acessar_recurso(sess["usuario"], "recon3d", pid, proj["usuario_id"], exigir_escrita=True):
                        raise PermissionError("Sem permissão para aprovar este projeto.")
                    pasta = ctx.db.pasta_recon3d_projeto(pid)
                    arq_curr = pasta / (proj.get("modelo_stl_arquivo") or "modelo_atual.stl")
                    if not arq_curr.is_file():
                        raise ValueError("Modelo 3D ainda não foi reconstruído.")

                    tris = parse_stl(arq_curr.read_bytes())
                    verif = verificar_e_reparar_malha(tris, proj.get("analise") or {})
                    sim = proj.get("simulacao") or simular_impressao_e_custos(verif["tris"], proj.get("simulacao_params") or {}, ctx.scheduler.indicadores_cache)

                    bytes_3mf = exportar_3mf(
                        verif["tris"],
                        proj["nome"],
                        material=sim.get("material", "PLA"),
                        impressora=sim.get("impressora_nome", "Anycubic Kobra X"),
                        observacoes=proj.get("observacoes", ""),
                    )
                    val_3mf = validar_3mf(bytes_3mf)
                    if not val_3mf.get("valido"):
                        raise RuntimeError(f"Falha na validação de integridade do arquivo 3MF: {val_3mf.get('erro')}")

                    nome_3mf = f"modelo_aprovado_p{pid}.3mf"
                    (pasta / nome_3mf).write_bytes(bytes_3mf)

                    agora_ap = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    proj_upd = ctx.db.atualizar_recon3d_projeto(
                        pid,
                        status="concluido_3mf",
                        etapa_atual=f"Arquivo 3MF gerado e validado ({val_3mf['triangulos']} triângulos, {val_3mf['dim_x_mm']}×{val_3mf['dim_y_mm']}×{val_3mf['dim_z_mm']} mm).",
                        arquivo_3mf=nome_3mf,
                        validacao_3mf_json=val_3mf,
                        aprovado_por=sess["usuario"]["username"],
                        aprovado_em=agora_ap,
                    )
                    if tem_permissao_usuario(sess["usuario"], "estudio.editar"):
                        try:
                            ctx.db.salvar_modelo_estudio(
                                usuario_id=sess["usuario"]["id"],
                                nome=proj["nome"],
                                categoria="IA Imagens 3D",
                                formato="stl",
                                conteudo_bytes=exportar_stl_binario(verif["tris"], proj["nome"]),
                                analise=sim.get("analise_malha") or analisar_malha(verif["tris"]),
                            )
                        except Exception:
                            pass
                    ctx.db.registrar_evento_producao(
                        sess["usuario"]["id"], sess["usuario"]["username"], "recon3d_aprovar_3mf",
                        categoria="ia_modelagem", recurso_tipo="recon3d", recurso_id=pid, titulo=proj["nome"],
                        detalhes=f"{nome_3mf} ({val_3mf['tamanho_bytes']} bytes)",
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "recon3d_aprovar_3mf", f"recon3d:{pid}", ip,
                        f"Projeto #{pid} aprovado -> {nome_3mf} ({val_3mf['tamanho_bytes']} bytes)", resultado="ok",
                    )
                    self._send_json({
                        "ok": True,
                        "validacao_3mf": val_3mf,
                        "download_url": f"/api/estudio/recon/projetos/{pid}/download-3mf",
                        "projeto": proj_upd,
                    })
                    return

                if path == "/api/estudio/analisar-ia" and method == "POST":
                    sess = self._exigir_auth("estudio.ver", verificar_csrf=True)
                    if not sess:
                        return
                    analise = body.get("analise") or {}
                    nome = str(body.get("nome") or "Peça 3D")
                    pergunta = str(body.get("pergunta") or "Analise a preparação de impressão desta peça e dê recomendações práticas.")
                    infill = float(body.get("infill_pct", 20))
                    camada = float(body.get("camada_mm", 0.20))
                    suporte = bool(body.get("usar_suporte", False))
                    imp_id = str(analise.get("impressora", "anycubic_kobra_x"))
                    imp_nome = PERFIS_MESA.get(imp_id, {}).get("nome", imp_id)
                    try:
                        res = ctx.ollama.analisar_peca_estudio(
                            sess["usuario"],
                            nome,
                            analise,
                            pergunta,
                            infill_pct=infill,
                            camada_mm=camada,
                            usar_suporte=suporte,
                            imp_nome=imp_nome,
                        )
                        self._send_json(res)
                    except RuntimeError as exc:
                        self._send_json({"ok": False, "usou_ollama": False, "erro": str(exc)}, status=503)
                    return

                # ---- Produtos (Isolado por Usuário + Soft-Delete) ----
                if path == "/api/produtos" and method == "POST":
                    sess = self._exigir_auth("produtos.editar", verificar_csrf=True)
                    if not sess:
                        return
                    prod = ctx.db.salvar_produto(body, usuario_id=sess["usuario"]["id"], usuario=sess["usuario"])
                    ctx.db.registrar_evento_producao(
                        sess["usuario"]["id"], sess["usuario"]["username"], "salvar_produto",
                        categoria="produtos", recurso_tipo="produto", recurso_id=prod["id"], titulo=prod["nome"],
                    )
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "salvar_produto", f"produto:{prod['id']}", ip, f"ID {prod['id']} - {prod['nome']}", resultado="ok")
                    margem_min = float(ctx.db.get_config("margem_minima_alerta_pct", 20.0) or 20.0)
                    if prod["preco_venda"] > 0 and prod["margem_pct"] < margem_min:
                        ctx.db.criar_notificacao(
                            "rentabilidade", "alta", f"Margem baixa em {prod['nome']}",
                            f"Margem cadastrada de {prod['margem_pct']:.1f}% está abaixo do mínimo configurado ({margem_min:.1f}%).",
                            "#produtos", usuario_id=sess["usuario"]["id"],
                        )
                    self._send_json({"ok": True, "produto": prod})
                    return

                if path.startswith("/api/produtos/") and method == "DELETE":
                    sess = self._exigir_auth("produtos.editar", verificar_csrf=True)
                    if not sess:
                        return
                    pid = int(path.rsplit("/", 1)[-1])
                    ctx.db.excluir_produto(pid, usuario=sess["usuario"], definitivo=False)
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "excluir_produto", f"produto:{pid}", ip, f"Movido para lixeira (ID {pid})", resultado="ok")
                    self._send_json({"ok": True})
                    return

                # ---- Vendas (Isolado por Usuário) ----
                if path == "/api/vendas" and method == "POST":
                    sess = self._exigir_auth("vendas.registrar", verificar_csrf=True)
                    if not sess:
                        return
                    v = ctx.db.registrar_venda(body, usuario_id=sess["usuario"]["id"])
                    ctx.db.registrar_evento_producao(
                        sess["usuario"]["id"], sess["usuario"]["username"], "registrar_venda",
                        categoria="vendas", recurso_tipo="venda", recurso_id=v["id"], titulo=f"{v['produto_nome']} x{v['quantidade']}",
                    )
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "registrar_venda", "vendas", ip, f"ID {v['id']} - {v['produto_nome']} x{v['quantidade']}", resultado="ok")
                    self._send_json({"ok": True, "venda": v})
                    return

                # ---- Garimpo de Filamentos ----
                if path == "/api/filamentos/pesquisar" and method == "POST":
                    sess = self._exigir_auth("garimpo.executar", verificar_csrf=True)
                    if not sess:
                        return
                    mats = body.get("materiais") or ["PLA", "PETG", "ABS", "TPU"]
                    res = executar_garimpo_filamentos(ctx.db, materiais=mats, usuario_id=sess["usuario"]["id"])
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "garimpo_filamentos", "filamentos", ip, f"Materiais: {mats}")
                    self._send_json({"ok": True, "resultado": res})
                    return

                # ---- Radar de Produtos Vencedores ----
                if path == "/api/radar/pesquisar" and method == "POST":
                    sess = self._exigir_auth("radar.executar", verificar_csrf=True)
                    if not sess:
                        return
                    cats = body.get("categorias") or list(CATEGORIAS_RADAR.keys())[:4]
                    res = executar_radar_produtos(ctx.db, ollama_agent=ctx.ollama, categorias=cats, usuario_id=sess["usuario"]["id"])
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "radar_produtos", "radar", ip, f"Categorias: {cats}")
                    self._send_json({"ok": True, "resultado": res})
                    return

                # ---- Agente IA (Ollama Real + Memória + Pesquisa + 100%/70%) ----
                if path == "/api/agente/config" and method == "POST":
                    sess = self._exigir_auth("agente.configurar", verificar_csrf=True)
                    if not sess:
                        return
                    u = sess["usuario"]["username"]
                    for k in ("ollama_url", "ollama_modelo", "ollama_temperatura", "ollama_max_tokens", "ollama_num_ctx", "ollama_timeout_seg"):
                        if k in body:
                            ctx.db.set_config(k, body[k], u)
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], u, "configurar_ollama", "agente", ip, json.dumps({k: body.get(k) for k in ("ollama_url", "ollama_modelo")}))
                    self._send_json({"ok": True, "ollama": ctx.ollama.verificar_status(), "config": ctx.ollama.get_config()})
                    return

                if path == "/api/agente/testar" and method == "POST":
                    sess = self._exigir_auth("agente.configurar", verificar_csrf=True)
                    if not sess:
                        return
                    res = ctx.ollama.testar_comunicacao(url_override=body.get("url"), modelo_override=body.get("modelo"))
                    self._send_json(res)
                    return

                if path == "/api/agente/baixar-modelo" and method == "POST":
                    sess = self._exigir_auth("agente.configurar", verificar_csrf=True)
                    if not sess:
                        return
                    st = ctx.ollama.iniciar_download_modelo(body.get("modelo", ""), sess["usuario"]["username"])
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "baixar_modelo_ollama", "agente", ip, body.get("modelo", ""))
                    self._send_json({"ok": True, "pull_status": st})
                    return

                if path == "/api/agente/decidir" and method == "POST":
                    sess = self._exigir_auth("agente.aprovar", verificar_csrf=True)
                    if not sess:
                        return
                    item = ctx.db.decidir_recomendacao_agente(int(body["id"]), str(body["decisao"]), sess["usuario"]["username"])
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], f"recomendacao_{body['decisao']}", "agente", ip, f"ID {body['id']}")
                    self._send_json({"ok": True, "item": item})
                    return

                if path == "/api/agente/chat" and method == "POST":
                    sess = self._exigir_auth("agente.chat", verificar_csrf=True)
                    if not sess:
                        return
                    try:
                        res = ctx.ollama.chat_usuario(
                            sess["usuario"],
                            body.get("mensagem", ""),
                            forcar_pesquisa=bool(body.get("pesquisar_web", False)),
                        )
                        self._send_json({"ok": True, **res})
                    except RuntimeError as exc:
                        self._send_json({"ok": False, "usou_ollama": False, "erro": str(exc)}, status=503)
                    return

                if path == "/api/agente/chat/limpar" and method == "POST":
                    sess = self._exigir_auth("agente.chat", verificar_csrf=True)
                    if not sess:
                        return
                    ctx.db.limpar_chat(sess["usuario"]["id"])
                    self._send_json({"ok": True})
                    return

                if path == "/api/agente/feedback" and method == "POST":
                    sess = self._exigir_auth("agente.chat", verificar_csrf=True)
                    if not sess:
                        return
                    res = ctx.db.registrar_feedback_ia(
                        int(body["chat_id"]),
                        sess["usuario"]["id"],
                        int(body.get("avaliacao", 1)),
                        str(body.get("correcao", "")),
                        sess["usuario"]["papel"],
                        sess["usuario"]["username"],
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "feedback_ia", "agente", ip, f"chat_id={body['chat_id']} av={res['avaliacao']}",
                    )
                    self._send_json(res)
                    return

                if path == "/api/agente/memoria" and method == "POST":
                    sess = self._exigir_auth("agente.chat", verificar_csrf=True)
                    if not sess:
                        return
                    perfil_ia = obter_perfil_ia(sess["usuario"]["papel"])
                    is_adm = perfil_ia["is_admin"]
                    escopo_req = str(body.get("escopo", "COMPARTILHADO")).upper()
                    escopo = "ADMIN_ONLY" if (is_adm and escopo_req == "ADMIN_ONLY") else ("COMPARTILHADO" if is_adm else "PRIVADO_USUARIO")
                    conteudo = str(body.get("conteudo", "")).strip()
                    cat = str(body.get("categoria", "regra_negocio")).strip() or "regra_negocio"
                    chave = str(body.get("chave", "")).strip() or f"manual_{int(time.time())}"
                    mem = ctx.db.salvar_memoria_ia(
                        categoria=cat,
                        chave=chave,
                        conteudo=conteudo,
                        fonte="ensino_admin" if is_adm else "sugestao_usuario",
                        escopo=escopo,
                        status="ativo" if is_adm else "pendente_aprovacao",
                        confianca=0.98 if is_adm else 0.78,
                        criado_por=sess["usuario"]["username"],
                        usuario_id=sess["usuario"]["id"],
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "ensinar_ia", "ia_memoria", ip, f"ID {mem['id']} ({mem['escopo']}/{mem['status']})",
                    )
                    self._send_json({"ok": True, "memoria": mem})
                    return

                if path == "/api/agente/memoria/gerenciar" and method == "POST":
                    sess = self._exigir_auth("agente.aprovar", verificar_csrf=True)
                    if not sess:
                        return
                    mid = int(body["id"])
                    acao = str(body["acao"])
                    upd = ctx.db.gerenciar_memoria_ia(mid, acao)
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        f"memoria_{acao}", "ia_memoria", ip, f"ID {mid}",
                    )
                    self._send_json({"ok": True, "memoria": upd})
                    return

                if path == "/api/agente/pesquisa-profunda" and method == "POST":
                    sess = self._exigir_auth("agente.chat", verificar_csrf=True)
                    if not sess:
                        return
                    try:
                        res = ctx.ollama.pesquisa_profunda_multi_ia(
                            sess["usuario"],
                            body.get("consulta", ""),
                            objetivo=str(body.get("objetivo", "valor_e_acessibilidade")),
                            usar_colaboradores=bool(body.get("usar_colaboradores", True)),
                        )
                        ctx.db.registrar_auditoria(
                            sess["usuario"]["id"], sess["usuario"]["username"],
                            "pesquisa_profunda_ia", "agente", ip, str(body.get("consulta", ""))[:120],
                        )
                        self._send_json(res)
                    except RuntimeError as exc:
                        self._send_json({"ok": False, "erro": str(exc)}, status=503)
                    return

                if path == "/api/agente/consolidar-aprendizado" and method == "POST":
                    sess = self._exigir_auth("agente.configurar", verificar_csrf=True)
                    if not sess:
                        return
                    res = ctx.ollama.consolidar_aprendizado_sistema(sess["usuario"])
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "consolidar_aprendizado", "ia_memoria", ip, f"{res['padroes_consolidados']} padrões",
                    )
                    self._send_json(res)
                    return

                if path == "/api/agente/colaboradores" and method == "POST":
                    sess = self._exigir_auth("agente.configurar", verificar_csrf=True)
                    if not sess:
                        return
                    colab = ctx.db.salvar_colaborador_ia(body)
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "salvar_colaborador_ia", "ia_colaboradores", ip, f"{colab['nome']} ({colab['provedor']}:{colab['modelo']})",
                    )
                    self._send_json({"ok": True, "colaborador": colab})
                    return

                if path == "/api/agente/colaboradores/testar" and method == "POST":
                    sess = self._exigir_auth("agente.configurar", verificar_csrf=True)
                    if not sess:
                        return
                    res = ctx.ollama.testar_colaborador_ia(int(body["id"]))
                    self._send_json(res)
                    return

                if path.startswith("/api/agente/colaboradores/") and method == "DELETE":
                    sess = self._exigir_auth("agente.configurar", verificar_csrf=True)
                    if not sess:
                        return
                    cid = int(path.rsplit("/", 1)[-1])
                    ctx.db.excluir_colaborador_ia(cid)
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"],
                        "excluir_colaborador_ia", "ia_colaboradores", ip, f"ID {cid}",
                    )
                    self._send_json({"ok": True})
                    return

                if path == "/api/relatorios/gerar" and method == "POST":
                    sess = self._exigir_auth("relatorios.gerar", verificar_csrf=True)
                    if not sess:
                        return
                    tipo = str(body.get("tipo", "diario"))
                    rel = ctx.ollama.analisar_operacao_e_gerar_relatorio(tipo=tipo, gerado_por=sess["usuario"]["username"])
                    self._send_json({"ok": True, "relatorio": rel})
                    return

                # ---- Notificações ----
                if path == "/api/notificacoes/ler" and method == "POST":
                    sess = self._exigir_auth("notificacoes.ver", verificar_csrf=True)
                    if not sess:
                        return
                    nid = body.get("id")
                    ctx.db.marcar_notificacao_lida(int(nid) if nid is not None else None, sess["usuario"]["id"])
                    self._send_json({"ok": True})
                    return

                # ---- Automações ----
                if path == "/api/automacoes" and method == "POST":
                    sess = self._exigir_auth("automacoes.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    aut = ctx.db.atualizar_automacao(
                        str(body["chave_tarefa"]),
                        ativa=body.get("ativa"),
                        intervalo_minutos=body.get("intervalo_minutos"),
                    )
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "configurar_automacao", "automacoes", ip, str(body["chave_tarefa"]))
                    self._send_json({"ok": True, "automacao": aut})
                    return

                if path == "/api/automacoes/executar" and method == "POST":
                    sess = self._exigir_auth("automacoes.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    chave = str(body.get("chave_tarefa", ""))
                    res = ctx.scheduler.executar_tarefa(chave, origem=sess["usuario"]["username"])
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "executar_automacao", "automacoes", ip, f"{chave}: {res.get('status')}")
                    self._send_json(res)
                    return

                # ---- Backups (SQLite + Pacote Completo ZIP) ----
                if path == "/api/backups" and method == "POST":
                    sess = self._exigir_auth("backup.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    bkp = ctx.db.criar_backup("manual")
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "criar_backup", "backup", ip, bkp["arquivo"], resultado="ok")
                    self._send_json({"ok": True, "backup": bkp, "backups": ctx.db.listar_backups()})
                    return

                if path == "/api/backups/completo-zip" and method == "POST":
                    sess = self._exigir_auth("backup.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    bkp = ctx.db.criar_backup_completo_zip("completo")
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"], "criar_backup_completo", "backup", ip,
                        f"{bkp['arquivo']} ({bkp['arquivos_incluidos']} arquivo(s))", resultado="ok",
                    )
                    self._send_json({"ok": True, "backup": bkp, "backups": ctx.db.listar_backups()})
                    return

                if path == "/api/backups/restaurar" and method == "POST":
                    sess = self._exigir_auth("backup.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    res = ctx.db.restaurar_backup(str(body.get("arquivo", "")))
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "restaurar_backup", "backup", ip, res["restaurado"], resultado="ok")
                    self._send_json({"ok": True, **res})
                    return

                # ---- Compartilhamento Explícito ----
                if path == "/api/compartilhamentos" and method == "POST":
                    sess = self._exigir_auth("compartilhamento.usar", verificar_csrf=True)
                    if not sess:
                        return
                    tipo_r = str(body.get("recurso_tipo", "")).strip()
                    rid = int(body.get("recurso_id", 0))
                    dest_id = body.get("destinatario_id")
                    dest_user = str(body.get("destinatario_username", "")).strip().lower()
                    if not dest_id and dest_user:
                        encontrado = next((x for x in ctx.db.listar_usuarios() if x["username"].lower() == dest_user), None)
                        if not encontrado:
                            raise ValueError(f"Usuário '{dest_user}' não encontrado.")
                        dest_id = encontrado["id"]
                    if not dest_id:
                        raise ValueError("Informe o usuário destinatário para compartilhar.")

                    # Verifica se quem compartilha é o dono ou SUPERADMINISTRADOR
                    prop_id = None
                    if tipo_r == "produto":
                        p = ctx.db.obter_produto(rid)
                        if not p:
                            raise ValueError("Produto não encontrado.")
                        prop_id = p.get("usuario_id")
                    elif tipo_r == "modelo_3d":
                        meta, _ = ctx.db.obter_modelo_estudio(rid, usuario=sess["usuario"])
                        prop_id = meta.get("usuario_id")
                    elif tipo_r == "recon3d":
                        pr = ctx.db.obter_recon3d_projeto(rid)
                        prop_id = pr.get("usuario_id")
                    else:
                        raise ValueError("Tipo de recurso inválido.")

                    if not eh_superadmin(sess["usuario"]) and int(prop_id or 0) != int(sess["usuario"]["id"]):
                        raise PermissionError("Somente o proprietário ou o SUPERADMINISTRADOR pode compartilhar este item.")

                    comp = ctx.db.compartilhar_recurso(
                        tipo_r, rid, int(prop_id or sess["usuario"]["id"]), int(dest_id),
                        permissao=str(body.get("permissao", "leitura")),
                        criado_por=sess["usuario"]["username"],
                    )
                    ctx.db.registrar_auditoria(
                        sess["usuario"]["id"], sess["usuario"]["username"], "compartilhar_recurso",
                        f"{tipo_r}:{rid}", ip, f"Compartilhado com usuário ID {dest_id} ({comp['permissao']})", resultado="ok",
                    )
                    self._send_json({"ok": True, "compartilhamento": comp})
                    return

                if path.startswith("/api/compartilhamentos/") and method == "DELETE":
                    sess = self._exigir_auth("dashboard.ver", verificar_csrf=True)
                    if not sess:
                        return
                    cid = int(path.rsplit("/", 1)[-1])
                    ctx.db.revogar_compartilhamento(cid, sess["usuario"])
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "revogar_compartilhamento", f"comp:{cid}", ip, f"ID {cid}", resultado="ok")
                    self._send_json({"ok": True})
                    return

                # ---- Lixeira (Recuperação de Exclusão Reversível) ----
                if path == "/api/lixeira/restaurar" and method == "POST":
                    sess = self._exigir_auth("dashboard.ver", verificar_csrf=True)
                    if not sess:
                        return
                    tipo_r = str(body.get("recurso_tipo", ""))
                    rid = int(body.get("recurso_id", 0))
                    ctx.db.restaurar_da_lixeira(tipo_r, rid, sess["usuario"])
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "restaurar_lixeira", f"{tipo_r}:{rid}", ip, "Item restaurado", resultado="ok")
                    self._send_json({"ok": True})
                    return

                # ---- LGPD Aceite ----
                if path == "/api/lgpd/aceitar" and method == "POST":
                    sess = self._exigir_auth("dashboard.ver", verificar_csrf=True)
                    if not sess:
                        return
                    dt = ctx.db.registrar_aceite_lgpd(sess["usuario"]["id"])
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "lgpd_aceite", "lgpd", ip, "Ciência da política de privacidade e monitoramento", resultado="ok")
                    self._send_json({"ok": True, "aceito_em": dt})
                    return

                # ---- Encerramento Remoto de Sessões (Admin) ----
                if path.startswith("/api/admin/sessoes/") and method == "DELETE":
                    sess = self._exigir_auth("usuarios.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    sid = int(path.rsplit("/", 1)[-1])
                    ok_kill = ctx.db.encerrar_sessao_por_id(sid)
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "encerrar_sessao_remota", f"sessao:{sid}", ip, f"Sessão #{sid} encerrada", resultado="ok")
                    self._send_json({"ok": ok_kill})
                    return

                # ---- Configurações gerais ----
                if path == "/api/config" and method == "POST":
                    sess = self._exigir_auth("servidor.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    u = sess["usuario"]["username"]
                    permitidas = {
                        "preco_ref_pla_kg", "preco_ref_petg_kg", "preco_ref_abs_kg", "preco_ref_tpu_kg",
                        "margem_minima_alerta_pct", "tarifa_base_kwh", "mao_de_obra_hora",
                        "imposto_padrao_pct", "embalagem_padrao", "depreciacao_padrao",
                        "manutencao_padrao", "perdas_padrao", "backups_retencao",
                        "lgpd_retencao_logs_dias", "politica_compartilhamento",
                    }
                    for k, v in body.items():
                        if k in permitidas:
                            ctx.db.set_config(k, v, u)
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], u, "atualizar_config", "configuracoes", ip, ",".join(k for k in body if k in permitidas), resultado="ok")
                    self._send_json({"ok": True, "configs": ctx.db.get_all_configs()})
                    return

                # ---- Usuários (SUPERADMIN / Admin autorizado) ----
                if path == "/api/usuarios" and method == "POST":
                    sess = self._exigir_auth("usuarios.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    u = ctx.db.criar_usuario(
                        body.get("username", ""),
                        body.get("email", ""),
                        body.get("nome_completo", ""),
                        body.get("senha", ""),
                        papel=body.get("papel", "USUARIO"),
                        precisa_trocar_senha=bool(body.get("precisa_trocar_senha", False)),
                        permissoes=body.get("permissoes"),
                        limites=body.get("limites"),
                        criador=sess["usuario"],
                    )
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "criar_usuario", "usuarios", ip, f"{u['username']} ({u['papel']})", resultado="ok")
                    self._send_json({"ok": True, "usuario": u})
                    return

                if path.startswith("/api/usuarios/") and method == "PUT":
                    sess = self._exigir_auth("usuarios.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    uid = int(path.rsplit("/", 1)[-1])
                    u = ctx.db.atualizar_usuario(
                        uid,
                        executor=sess["usuario"],
                        nome_completo=body.get("nome_completo"),
                        email=body.get("email"),
                        papel=body.get("papel"),
                        ativo=body.get("ativo"),
                        status_conta=body.get("status_conta"),
                        nova_senha=body.get("nova_senha"),
                        desbloquear=bool(body.get("desbloquear", False)),
                        precisa_trocar_senha=body.get("precisa_trocar_senha"),
                        permissoes=body.get("permissoes"),
                        limites=body.get("limites"),
                        excluir_reversivel=body.get("excluir_reversivel"),
                    )
                    acao_log = "atualizar_usuario"
                    if body.get("nova_senha"):
                        acao_log = "redefinir_senha_admin"
                    elif body.get("permissoes") is not None:
                        acao_log = "alterar_permissoes"
                    elif body.get("status_conta") in ("bloqueado", "suspenso") or body.get("ativo") is False:
                        acao_log = "bloquear_conta"
                    elif body.get("excluir_reversivel") is True:
                        acao_log = "excluir_conta_reversivel"
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], acao_log, f"usuario:{uid}", ip, f"@{u['username']} ({u['papel']} / {u['status_conta']})", resultado="ok")
                    self._send_json({"ok": True, "usuario": u})
                    return

                if path.startswith("/api/usuarios/") and method == "DELETE":
                    sess = self._exigir_auth("usuarios.gerenciar", verificar_csrf=True)
                    if not sess:
                        return
                    uid = int(path.rsplit("/", 1)[-1])
                    u = ctx.db.atualizar_usuario(uid, executor=sess["usuario"], excluir_reversivel=True)
                    ctx.db.registrar_auditoria(sess["usuario"]["id"], sess["usuario"]["username"], "excluir_conta_reversivel", f"usuario:{uid}", ip, f"@{u['username']} excluído de forma reversível", resultado="ok")
                    self._send_json({"ok": True, "usuario": u})
                    return

                self._send_json({"erro": "Rota não encontrada."}, status=404)
            except PermissionError as exc:
                sess_tmp = self._sessao_atual()
                if sess_tmp:
                    ctx.db.registrar_auditoria(
                        sess_tmp["usuario"]["id"], sess_tmp["usuario"]["username"], "tentativa_idor",
                        path, ip, str(exc), resultado="negado",
                    )
                self._send_json({"erro": str(exc)}, status=403)
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                self._send_json({"erro": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"erro": f"Erro interno: {exc}"}, status=500)

    return PlatformHandler


def iniciar_servidor(host: str = "0.0.0.0", porta: int = 8080, abrir_navegador: bool = True) -> None:
    ctx = PlataformaContext()
    server = ThreadingHTTPServer((host, porta), criar_handler(ctx))
    lan_ip = obter_ip_local()
    url_local = f"http://127.0.0.1:{porta}"
    url_lan = f"http://{lan_ip}:{porta}"

    print("\n============================================================")
    print(f"  PLATAFORMA 3D INTELIGENTE v{__version__} (SERVIDOR LOCAL + IA)")
    print("============================================================")
    print(f"  Acesso neste computador:  {url_local}")
    print(f"  Acesso na rede local:     {url_lan}")
    print(f"  Banco de dados SQLite:    {ctx.db.db_path}")
    print(f"  Hash de senhas:           {algoritmo_hash_ativo()}")
    st_ol = ctx.ollama.verificar_status()
    print(f"  Ollama ({st_ol['url']}): {'ONLINE' if st_ol['online'] else 'OFFLINE'} ({len(st_ol['modelos'])} modelo(s))")
    print("  Pressione Ctrl+C para encerrar com segurança.")
    print("============================================================\n")

    if abrir_navegador:
        webbrowser.open(url_local)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando servidor com segurança...")
    finally:
        ctx.close()
        server.server_close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Plataforma Inteligente de Impressão 3D com Ollama")
    parser.add_argument("--host", default=os.environ.get("P3D_HOST", "0.0.0.0"), help="Endereço bind (padrão: 0.0.0.0 para LAN).")
    parser.add_argument("--porta", type=int, default=int(os.environ.get("P3D_PORT", "8080")), help="Porta HTTP (padrão: 8080).")
    parser.add_argument("--no-browser", action="store_true", help="Não abre o navegador ao iniciar.")
    parser.add_argument("--portatil", action="store_true", help="Armazena dados em dados_portatil ao lado do executável.")
    args = parser.parse_args(argv)
    iniciar_servidor(host=args.host, porta=args.porta, abrir_navegador=not args.no_browser)
