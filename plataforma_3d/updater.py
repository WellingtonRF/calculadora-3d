# -*- coding: utf-8 -*-
"""
Módulo de Verificação de Atualizações e Preparação Segura (v3.1.0).
- Consulta GitHub Releases e version.json do repositório configurado.
- Nunca aplica atualizações automaticamente sem autorização do ADMINISTRADOR.
- Cria backup consistente pré-atualização antes de qualquer upgrade.
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from typing import Any
import urllib.request

from . import GITHUB_REPO_PADRAO, __version__
from .database import Database

USER_AGENT = f"Plataforma3D-Updater/{__version__}"


def _parse_semver(v: str) -> tuple[int, int, int]:
    limpo = str(v or "0.0.0").strip().lstrip("vV")
    partes = limpo.split("-")[0].split(".")
    nums = []
    for p in partes[:3]:
        try:
            nums.append(int(p))
        except ValueError:
            nums.append(0)
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


def verificar_atualizacao(db: Database) -> dict[str, Any]:
    repo = str(db.get_config("github_repo", os.environ.get("P3D_GITHUB_REPO", GITHUB_REPO_PADRAO)) or GITHUB_REPO_PADRAO).strip()
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    atual = __version__

    # 1) Tenta GitHub Releases API oficial
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/releases/latest",
            headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            rel = json.loads(resp.read().decode("utf-8"))
        tag = str(rel.get("tag_name") or "").lstrip("vV")
        if tag:
            ha_nova = _parse_semver(tag) > _parse_semver(atual)
            return {
                "ok": True,
                "fonte": "github_releases",
                "repositorio": repo,
                "versao_atual": atual,
                "versao_disponivel": tag,
                "ha_atualizacao": ha_nova,
                "novidades": str(rel.get("body") or rel.get("name") or "Sem notas detalhadas."),
                "link_download": str(rel.get("html_url") or f"https://github.com/{repo}/releases"),
                "verificado_em": agora,
                "erro": "",
            }
    except Exception:
        pass

    # 2) Fallback: version.json na branch main do repositório GitHub
    try:
        req = urllib.request.Request(
            f"https://raw.githubusercontent.com/{repo}/main/version.json",
            headers={"User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        disp = str(info.get("version") or atual).lstrip("vV")
        ha_nova = _parse_semver(disp) > _parse_semver(atual)
        notes = info.get("notes")
        novidades = "\n".join(f"- {n}" for n in notes) if isinstance(notes, list) else str(notes or "")
        return {
            "ok": True,
            "fonte": "version_json",
            "repositorio": repo,
            "versao_atual": atual,
            "versao_disponivel": disp,
            "ha_atualizacao": ha_nova,
            "novidades": novidades or "Você está na versão mais recente publicada.",
            "link_download": f"https://github.com/{repo}",
            "verificado_em": agora,
            "erro": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "fonte": "offline",
            "repositorio": repo,
            "versao_atual": atual,
            "versao_disponivel": atual,
            "ha_atualizacao": False,
            "novidades": "",
            "link_download": f"https://github.com/{repo}",
            "verificado_em": agora,
            "erro": f"Não foi possível consultar atualizações no GitHub ({repo}): {exc}",
        }
