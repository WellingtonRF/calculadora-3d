# -*- coding: utf-8 -*-
"""
Calculadora Inteligente de Rentabilidade (Integrada ao motor legado 2026).
Preserva integralmente Shopee 2026, TikTok Shop 2026, Mercado Livre, Venda Direta,
Anycubic Kobra X (110W), Creality Ender 3 (125W) e indicadores ao vivo (ANEEL/Dólar/IPCA),
e acrescenta mão de obra, manutenção separada, rentabilidade por hora e simulação de cenários.
"""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path
import sys
from typing import Any

if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    BASE_DIR = Path(getattr(sys, "_MEIPASS"))
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
LEGACY_SCRIPT = BASE_DIR / "calculadora_impressao_3d (1).py"


def _carregar_motor_legado():
    spec = importlib.util.spec_from_file_location("calc3d_legado", LEGACY_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


_LEGADO = _carregar_motor_legado()

PRESETS_MARKETPLACE = _LEGADO.PRESETS_MARKETPLACE
PRESETS_IMPRESSORA = _LEGADO.PRESETS_IMPRESSORA
FALLBACK_INDICADORES = _LEGADO.FALLBACK_INDICADORES
buscar_indicadores_atuais = _LEGADO.buscar_indicadores_atuais
tarifas_shopee_2026 = _LEGADO.tarifas_shopee_2026
tarifas_tiktok_2026 = _LEGADO.tarifas_tiktok_2026
arredondar_comercial = _LEGADO.arredondar_comercial
moeda = _LEGADO.moeda
percentual_br = _LEGADO.percentual_br


def calcular_rentabilidade_completa(params: dict[str, Any], indicadores: dict | None = None) -> dict[str, Any]:
    """
    Calcula todos os componentes da Seção 5:
    filamento, energia, tempo, depreciação, manutenção, embalagem, mão de obra,
    perdas, taxas de marketplace, impostos, custo total, lucro líquido, margem,
    rentabilidade por hora (R$/h) e ROI (%).
    """
    ind = indicadores or FALLBACK_INDICADORES
    manutencao = float(params.get("manutencao", 0.30))
    mao_de_obra_hora = float(params.get("mao_de_obra_hora", 0.0))
    tempo_mao_obra_min = float(params.get("tempo_mao_obra_min", 0.0))
    mao_de_obra_fixa = float(params.get("mao_de_obra", 0.0))
    if mao_de_obra_fixa <= 0 and mao_de_obra_hora > 0 and tempo_mao_obra_min > 0:
        mao_de_obra = round((tempo_mao_obra_min / 60.0) * mao_de_obra_hora, 4)
    else:
        mao_de_obra = mao_de_obra_fixa

    if any((not math.isfinite(v)) or v < 0 for v in (manutencao, mao_de_obra)):
        raise ValueError("Manutenção e mão de obra devem ser números finitos e não negativos.")

    outros_base = float(params.get("outros", 0.0))
    params_legado = dict(params)
    # Soma manutenção + mão de obra no bloco operacional sem perder o detalhamento separado
    params_legado["outros"] = outros_base + manutencao + mao_de_obra

    # Resolve potência automática da impressora se não for personalizada
    imp_id = params.get("impressora", "anycubic_kobra_x")
    if imp_id in PRESETS_IMPRESSORA and imp_id != "personalizada" and not params.get("potencia_custom"):
        params_legado["potencia_watts"] = PRESETS_IMPRESSORA[imp_id]["potencia_watts"]

    base = _LEGADO.calcular_metricas(params_legado, ind)
    tempo_h = float(params_legado.get("tempo_horas", 0.0))
    lucro_u = float(base["lucro_unitario"])
    custo_u = float(base["custos"])
    rentabilidade_hora = round(lucro_u / tempo_h, 2) if tempo_h > 0 else 0.0
    roi_pct = round((lucro_u / custo_u) * 100.0, 1) if custo_u > 0 else 0.0

    base.update({
        "impressora": imp_id,
        "tempo_horas": tempo_h,
        "peso_g": float(params_legado.get("gramas", 0.0)),
        "preco_kg": float(params_legado.get("preco_kg", 95.0)),
        "embalagem": float(params_legado.get("embalagem", 1.0)),
        "depreciacao": float(params_legado.get("depreciacao", 0.5)),
        "manutencao": round(manutencao, 2),
        "mao_de_obra": round(mao_de_obra, 2),
        "perdas": float(params_legado.get("perdas", 0.2)),
        "outros_puros": round(outros_base, 2),
        "taxas_marketplace_total": round(
            base["taxa_fixa"] + base["valor_comissao"] + base.get("valor_frete_tiktok", 0.0) + base.get("valor_afiliado", 0.0),
            2,
        ),
        "rentabilidade_hora": rentabilidade_hora,
        "roi_pct": roi_pct,
    })
    return base


def precificar_produto_completo(params: dict[str, Any], indicadores: dict | None = None) -> dict[str, Any]:
    """Precificação reversa pelo peso integrando manutenção e mão de obra em todos os canais."""
    ind = indicadores or FALLBACK_INDICADORES
    manutencao = float(params.get("manutencao", 0.30))
    mao_de_obra_hora = float(params.get("mao_de_obra_hora", 0.0))
    tempo_mao_obra_min = float(params.get("tempo_mao_obra_min", 0.0))
    mao_de_obra = float(params.get("mao_de_obra", 0.0))
    if mao_de_obra <= 0 and mao_de_obra_hora > 0 and tempo_mao_obra_min > 0:
        mao_de_obra = (tempo_mao_obra_min / 60.0) * mao_de_obra_hora

    p_leg = dict(params)
    p_leg["outros"] = float(params.get("outros", 0.0)) + manutencao + mao_de_obra
    imp_id = params.get("impressora", "anycubic_kobra_x")
    if imp_id in PRESETS_IMPRESSORA and imp_id != "personalizada" and not params.get("potencia_custom"):
        p_leg["potencia_watts"] = PRESETS_IMPRESSORA[imp_id]["potencia_watts"]

    rel = _LEGADO.calcular_preco_por_peso(p_leg, ind)
    rel["manutencao"] = round(manutencao, 2)
    rel["mao_de_obra"] = round(mao_de_obra, 2)
    return rel


def simular_cenarios(
    params: dict[str, Any],
    precos_filamento_kg: list[float],
    precos_venda: list[float],
    indicadores: dict | None = None,
) -> list[dict[str, Any]]:
    """Simula matriz de rentabilidade variando preço do filamento e preço de venda."""
    ind = indicadores or FALLBACK_INDICADORES
    cenarios = []
    for p_kg in precos_filamento_kg[:6]:
        for p_venda in precos_venda[:6]:
            p_sim = dict(params, preco_kg=float(p_kg), preco=float(p_venda))
            r = calcular_rentabilidade_completa(p_sim, ind)
            cenarios.append({
                "preco_kg": round(float(p_kg), 2),
                "preco_venda": round(float(p_venda), 2),
                "custo_total": round(r["custos"], 2),
                "lucro_liquido": round(r["lucro_unitario"], 2),
                "margem_pct": round(r["margem_pct"], 1) if r["margem_pct"] is not None else 0.0,
                "rentabilidade_hora": r["rentabilidade_hora"],
            })
    return cenarios
