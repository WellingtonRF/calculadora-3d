#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Calculadora de Rentabilidade para Impressão 3D (v2.0)
- Corrige validações, formatação PT-BR, valores não finitos (NaN/Inf) e EOFError.
- Acompanha indicadores atuais em tempo real (Bandeira ANEEL, Dólar USD/BRL, IPCA/Selic).
- Presets atualizados (2026) de marketplaces brasileiros (Shopee com faixas dinâmicas,
  Mercado Livre Clássico/Premium, Venda Direta) e cálculo de energia por kWh.
- Salva automaticamente seus valores atuais (config_atual.json) e histórico (historico_calculos.csv).
- Possui modo terminal (CLI) e interface web visual local (--web).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
from datetime import datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import socket
import sys
import urllib.error
import urllib.request
import webbrowser

APP_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
CONFIG_FILE = APP_DIR / "config_atual.json"
CACHE_FILE = APP_DIR / "dados_mercado_cache.json"
HIST_FILE = APP_DIR / "historico_calculos.csv"

CACHE_TTL_HOURS = 6
USER_AGENT = "CalculadoraImpressao3D/2.0"

# Padrão brasileiro de milhar sem vírgula: ex. 1.000, 12.500, 1.000.000
# Não casa com 0.300 ou 24.90 (mantidos como decimais).
_BR_THOUSANDS_RE = re.compile(r"^[+-]?[1-9]\d{0,2}(\.\d{3})+$")

FALLBACK_INDICADORES = {
    "atualizado_em": "2026-12-01T00:00:00",
    "fonte_status": "referencia_local",
    "dolar_brl": 5.75,
    "dolar_variacao_pct": 0.0,
    "dolar_data": "Referência local",
    "ipca_pct": 4.82,
    "selic_pct": 13.75,
    "cdi_pct": 13.65,
    "bandeira_nome": "Verde",
    "bandeira_competencia": "2026-11",
    "bandeira_adicional_mwh": 0.0,
    "bandeira_adicional_kwh": 0.0,
    "tarifa_base_kwh_br": 0.95,
    "erros": [],
}

PRESETS_MARKETPLACE = {
    "shopee_2026": {
        "nome": "Shopee Brasil (Tabela vigente out/2026 - faixa automática)",
        "modo_shopee_auto": True,
        "shopee_cpf_alto_volume": False,
        "modo_tiktok_auto": False,
        "tiktok_programa_frete": True,
        "tiktok_afiliado_pct": 0.0,
        "comissao_pct": 20.0,
        "taxa_fixa": 4.50,
        "descricao": "≤ R$ 79,99: 20% + R$ 4,50 | R$ 80–99,99: 14% + R$ 16 | R$ 100–199,99: 14% + R$ 20 | ≥ R$ 200: 14% + R$ 26",
    },
    "tiktok_shop_2026": {
        "nome": "TikTok Shop Brasil (Tabela vigente 2026 - faixa automática)",
        "modo_shopee_auto": False,
        "shopee_cpf_alto_volume": False,
        "modo_tiktok_auto": True,
        "tiktok_programa_frete": True,
        "tiktok_afiliado_pct": 0.0,
        "comissao_pct": 10.0,
        "taxa_fixa": 4.00,
        "descricao": "< R$ 50: 10% + R$ 4,00 | ≥ R$ 50: 6% + R$ 6,00 | Programa de Frete: +6% (teto R$ 50/item) + afiliado opcional",
    },
    "ml_classico_2026": {
        "nome": "Mercado Livre Clássico (ref. 2026)",
        "modo_shopee_auto": False,
        "shopee_cpf_alto_volume": False,
        "modo_tiktok_auto": False,
        "tiktok_programa_frete": False,
        "tiktok_afiliado_pct": 0.0,
        "comissao_pct": 12.0,
        "taxa_fixa": 6.50,
        "descricao": "Comissão média ~12% (10% a 14% por categoria) + custo operacional/envio editável",
    },
    "ml_premium_2026": {
        "nome": "Mercado Livre Premium (ref. 2026)",
        "modo_shopee_auto": False,
        "shopee_cpf_alto_volume": False,
        "modo_tiktok_auto": False,
        "tiktok_programa_frete": False,
        "tiktok_afiliado_pct": 0.0,
        "comissao_pct": 17.0,
        "taxa_fixa": 6.50,
        "descricao": "Comissão média ~17% (15% a 19% com parcelamento sem juros) + custo operacional/envio",
    },
    "venda_direta": {
        "nome": "Venda Direta (Pix / WhatsApp / Instagram)",
        "modo_shopee_auto": False,
        "shopee_cpf_alto_volume": False,
        "modo_tiktok_auto": False,
        "tiktok_programa_frete": False,
        "tiktok_afiliado_pct": 0.0,
        "comissao_pct": 0.0,
        "taxa_fixa": 0.00,
        "descricao": "Sem comissão de marketplace (ajuste se usar taxa de cartão/gateway)",
    },
    "video_original": {
        "nome": "Referência Original do Vídeo",
        "modo_shopee_auto": False,
        "shopee_cpf_alto_volume": False,
        "modo_tiktok_auto": False,
        "tiktok_programa_frete": False,
        "tiktok_afiliado_pct": 0.0,
        "comissao_pct": 12.0,
        "taxa_fixa": 6.50,
        "descricao": "Parâmetros originais do vídeo (R$ 24,00 | 30g | R$ 100/kg | 12% + R$ 6,50 | 10% imposto)",
    },
}

PRESETS_IMPRESSORA = {
    "anycubic_kobra_x": {
        "nome": "Anycubic Kobra X",
        "potencia_watts": 110.0,
        "pico_watts": 1450,
        "faixa_uso": "75–120 W imprimindo PLA (média real ~110 W)",
        "descricao": "Média real ~110 W (0,11 kWh/h) em PLA • Pico no aquecimento até 1450 W",
    },
    "creality_ender_3": {
        "nome": "Creality Ender 3",
        "potencia_watts": 125.0,
        "pico_watts": 350,
        "faixa_uso": "100–130 W imprimindo PLA (média real ~125 W)",
        "descricao": "Média real ~125 W (0,125 kWh/h) em PLA • Pico aquecimento ~280 W (fonte 350 W)",
    },
    "personalizada": {
        "nome": "Outra (personalizada)",
        "potencia_watts": 150.0,
        "pico_watts": 350,
        "faixa_uso": "Defina os Watts em Ajustar custos extras",
        "descricao": "Ajuste a potência média (W) manualmente em Custos extras",
    },
}

DEFAULT_PARAMS = {
    "nome_peca": "Peça 3D Padrão",
    "preset": "shopee_2026",
    "impressora": "anycubic_kobra_x",
    "modo_shopee_auto": True,
    "shopee_cpf_alto_volume": False,
    "modo_tiktok_auto": False,
    "tiktok_programa_frete": True,
    "tiktok_afiliado_pct": 0.0,
    "preco": 24.00,
    "gramas": 30.0,
    "preco_kg": 95.00,
    "embalagem": 1.00,
    "outros": 0.00,
    "taxa_fixa": 4.50,
    "comissao_pct": 20.0,
    "imposto_pct": 10.0,
    "energia_auto": True,
    "potencia_watts": 110.0,
    "tempo_horas": 2.0,
    "tarifa_base_kwh": 0.95,
    "energia_manual": 0.30,
    "depreciacao": 0.50,
    "perdas": 0.20,
    "quantidade": 176,
    "modo_alvo_preco": "margem",
    "margem_desejada_pct": 30.0,
    "lucro_desejado_reais": 10.00,
}

VIDEO_ORIGINAL_PARAMS = {
    "nome_peca": "Referência do Vídeo",
    "preset": "video_original",
    "modo_shopee_auto": False,
    "shopee_cpf_alto_volume": False,
    "modo_tiktok_auto": False,
    "tiktok_programa_frete": False,
    "tiktok_afiliado_pct": 0.0,
    "preco": 24.00,
    "gramas": 30.0,
    "preco_kg": 100.00,
    "embalagem": 1.00,
    "outros": 0.00,
    "taxa_fixa": 6.50,
    "comissao_pct": 12.0,
    "imposto_pct": 10.0,
    "energia_auto": False,
    "potencia_watts": 150.0,
    "tempo_horas": 2.0,
    "tarifa_base_kwh": 0.95,
    "energia_manual": 0.30,
    "depreciacao": 0.50,
    "perdas": 0.20,
    "quantidade": 176,
    "modo_alvo_preco": "margem",
    "margem_desejada_pct": 30.0,
    "lucro_desejado_reais": 10.00,
}


# ---------------------------------------------------------------------------
# Formatação e parsing (PT-BR seguro)
# ---------------------------------------------------------------------------

def moeda(valor: float) -> str:
    if not math.isfinite(valor):
        return "R$ —"
    negativo = valor < 0
    formatado = f"{abs(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"-R$ {formatado}" if negativo else f"R$ {formatado}"


def numero_br(valor: float, casas: int = 2) -> str:
    if not math.isfinite(valor):
        return "—"
    return f"{valor:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def percentual_br(valor: float, casas: int = 1) -> str:
    return f"{numero_br(valor, casas)}%"


def parse_numero(texto: str) -> float:
    """Converte texto em float aceitando padrão PT-BR, US e prefixos R$ / %."""
    limpo = (
        str(texto)
        .replace("\u00a0", " ")
        .replace("R$", "")
        .replace("r$", "")
        .replace("%", "")
        .strip()
        .replace(" ", "")
    )
    if not limpo:
        raise ValueError("Valor vazio.")

    if "," in limpo and "." in limpo:
        if limpo.rfind(",") > limpo.rfind("."):
            # Formato PT-BR: 1.250,50
            limpo = limpo.replace(".", "").replace(",", ".")
        else:
            # Formato US: 1,250.50
            limpo = limpo.replace(",", "")
    elif "," in limpo:
        if limpo.count(",") > 1:
            raise ValueError("Formato numérico inválido (múltiplas vírgulas).")
        limpo = limpo.replace(",", ".")
    elif "." in limpo:
        if _BR_THOUSANDS_RE.match(limpo):
            # Ex.: 1.000 -> 1000
            limpo = limpo.replace(".", "")
        elif limpo.count(".") > 1:
            raise ValueError("Formato numérico inválido (múltiplos pontos).")

    valor = float(limpo)
    if not math.isfinite(valor):
        raise ValueError("Digite um número finito válido (NaN/Inf não são permitidos).")
    return valor


def ler_float(
    rotulo: str,
    padrao: float,
    *,
    minimo: float | None = 0.0,
    maximo: float | None = None,
    exclusivo_max: bool = False,
    casas: int = 2,
) -> float:
    padrao_str = numero_br(padrao, casas)
    while True:
        entrada = input(f"{rotulo} [{padrao_str}]: ").strip()
        if not entrada:
            valor = float(padrao)
        else:
            try:
                valor = parse_numero(entrada)
            except ValueError:
                print("Digite um número válido. Exemplos: 24,90 ou 1.200,50")
                continue

        if not math.isfinite(valor):
            print("O valor precisa ser um número finito.")
            continue
        if minimo is not None and valor < minimo:
            print(f"O valor deve ser maior ou igual a {numero_br(minimo, casas)}.")
            continue
        if maximo is not None:
            if exclusivo_max and valor >= maximo:
                print(f"O valor deve ser menor que {numero_br(maximo, casas)}.")
                continue
            if not exclusivo_max and valor > maximo:
                print(f"O valor deve ser menor ou igual a {numero_br(maximo, casas)}.")
                continue
        return valor


def ler_int(rotulo: str, padrao: int, *, minimo: int = 0) -> int:
    while True:
        entrada = input(f"{rotulo} [{padrao}]: ").strip()
        if not entrada:
            return int(padrao)
        try:
            valor = parse_numero(entrada)
        except ValueError:
            print("Digite um número inteiro válido. Exemplo: 150")
            continue

        if not valor.is_integer():
            print("Digite um número inteiro (sem casas decimais).")
            continue
        inteiro = int(valor)
        if inteiro < minimo:
            print(f"O valor deve ser maior ou igual a {minimo}.")
            continue
        return inteiro


def ler_sim_nao(rotulo: str, padrao: bool = True) -> bool:
    sufixo = "[S/n]" if padrao else "[s/N]"
    while True:
        entrada = input(f"{rotulo} {sufixo}: ").strip().lower()
        if not entrada:
            return padrao
        if entrada in ("s", "sim", "y", "yes", "1"):
            return True
        if entrada in ("n", "nao", "não", "no", "0"):
            return False
        print("Responda com S (sim) ou N (não).")


# ---------------------------------------------------------------------------
# Indicadores ao vivo (ANEEL, AwesomeAPI USD/BRL, BrasilAPI IPCA/Selic/CDI)
# ---------------------------------------------------------------------------

def _http_get_json(url: str, timeout: float = 5.0) -> dict | list:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fetch_dolar() -> dict:
    data = _http_get_json("https://economia.awesomeapi.com.br/json/last/USD-BRL")
    usd = data["USDBRL"]
    return {
        "dolar_brl": round(float(usd["bid"]), 4),
        "dolar_variacao_pct": round(float(usd.get("pctChange", 0.0)), 2),
        "dolar_data": usd.get("create_date", ""),
    }


def _fetch_taxas_br() -> dict:
    data = _http_get_json("https://brasilapi.com.br/api/taxas/v1")
    out: dict = {}
    for item in data:
        nome = str(item.get("nome", "")).strip().lower()
        val = float(item.get("valor", 0.0))
        if nome == "ipca":
            out["ipca_pct"] = round(val, 2)
        elif nome == "selic":
            out["selic_pct"] = round(val, 2)
        elif nome == "cdi":
            out["cdi_pct"] = round(val, 2)
    return out


def _fetch_bandeira_aneel() -> dict:
    url = (
        "https://dadosabertos.aneel.gov.br/api/3/action/datastore_search"
        "?resource_id=0591b8f6-fe54-437b-b72b-1aa2efd46e42"
        "&limit=5&sort=DatCompetencia%20desc"
    )
    data = _http_get_json(url)
    records = data.get("result", {}).get("records", [])
    if not records:
        raise ValueError("ANEEL não retornou registros de bandeira.")
    row = records[0]
    raw_val = str(row.get("VlrAdicionalBandeira", "0")).strip()
    if raw_val.startswith(","):
        raw_val = "0" + raw_val
    adicional_mwh = parse_numero(raw_val)
    comp = str(row.get("DatCompetencia", ""))[:7]
    return {
        "bandeira_nome": str(row.get("NomBandeiraAcionada", "Verde")).strip(),
        "bandeira_competencia": comp,
        "bandeira_adicional_mwh": round(adicional_mwh, 2),
        "bandeira_adicional_kwh": round(adicional_mwh / 1000.0, 5),
    }


def carregar_cache_indicadores() -> dict | None:
    if not CACHE_FILE.exists():
        return None
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def salvar_cache_indicadores(dados: dict) -> None:
    try:
        CACHE_FILE.write_text(
            json.dumps(dados, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def buscar_indicadores_atuais(forcar: bool = False) -> dict:
    """Busca ANEEL + Dólar + IPCA/Selic ao vivo com cache local e fallback offline."""
    cache = carregar_cache_indicadores()
    if cache and not forcar:
        try:
            dt = datetime.fromisoformat(cache["atualizado_em"])
            if datetime.now() - dt < timedelta(hours=CACHE_TTL_HOURS):
                cache_copy = dict(cache)
                cache_copy["fonte_status"] = "cache_recente"
                return cache_copy
        except (KeyError, ValueError):
            pass

    resultado = dict(cache or FALLBACK_INDICADORES)
    erros: list[str] = []
    sucessos = 0

    tarefas = {
        "Dólar (AwesomeAPI)": _fetch_dolar,
        "IPCA/Selic (BrasilAPI)": _fetch_taxas_br,
        "Bandeira Tarifária (ANEEL)": _fetch_bandeira_aneel,
    }
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futuros = {pool.submit(fn): nome for nome, fn in tarefas.items()}
        for fut in concurrent.futures.as_completed(futuros):
            nome = futuros[fut]
            try:
                resultado.update(fut.result())
                sucessos += 1
            except Exception as exc:
                erros.append(f"{nome}: {exc}")

    resultado["erros"] = erros
    if sucessos > 0:
        resultado["atualizado_em"] = datetime.now().isoformat(timespec="seconds")
        resultado["fonte_status"] = "ao_vivo" if sucessos == len(tarefas) else "parcial_ao_vivo"
        salvar_cache_indicadores(resultado)
    else:
        resultado["fonte_status"] = "offline_cache" if cache else "referencia_local"
    return resultado


# ---------------------------------------------------------------------------
# Persistência de valores atuais do usuário e histórico
# ---------------------------------------------------------------------------

def carregar_config_atual() -> dict:
    base = dict(DEFAULT_PARAMS)
    if CONFIG_FILE.exists():
        try:
            salvo = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(salvo, dict):
                base.update(salvo)
        except (OSError, json.JSONDecodeError):
            pass
    return base


def salvar_config_atual(params: dict) -> None:
    dados = {k: params[k] for k in DEFAULT_PARAMS if k in params}
    dados["salvo_em"] = datetime.now().isoformat(timespec="seconds")
    CONFIG_FILE.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")


def registrar_historico(params: dict, res: dict, indicadores: dict) -> None:
    campos = [
        "data_hora",
        "nome_peca",
        "preset",
        "preco",
        "custo_total",
        "lucro_unitario",
        "margem_pct",
        "quantidade",
        "faturamento_mensal",
        "lucro_mensal",
        "preco_equilibrio",
        "dolar_brl",
        "bandeira_aneel",
    ]
    novo_arquivo = not HIST_FILE.exists()
    with HIST_FILE.open("a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=campos, delimiter=";")
        if novo_arquivo:
            writer.writeheader()
        writer.writerow({
            "data_hora": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "nome_peca": params.get("nome_peca", "Peça 3D"),
            "preset": params.get("preset", "personalizado"),
            "preco": f"{res['preco']:.2f}",
            "custo_total": f"{res['custos']:.2f}",
            "lucro_unitario": f"{res['lucro_unitario']:.2f}",
            "margem_pct": f"{res['margem_pct']:.1f}" if res["margem_pct"] is not None else "",
            "quantidade": res["quantidade"],
            "faturamento_mensal": f"{res['faturamento']:.2f}",
            "lucro_mensal": f"{res['lucro_mensal']:.2f}",
            "preco_equilibrio": f"{res['preco_equilibrio']:.2f}" if res["preco_equilibrio"] is not None else "",
            "dolar_brl": f"{indicadores.get('dolar_brl', 0):.4f}",
            "bandeira_aneel": indicadores.get("bandeira_nome", ""),
        })


def ler_historico(limite: int = 30) -> list[dict]:
    if not HIST_FILE.exists():
        return []
    try:
        with HIST_FILE.open("r", newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f, delimiter=";"))
        return list(reversed(rows[-limite:]))
    except OSError:
        return []


# ---------------------------------------------------------------------------
# Motor de cálculo (Shopee faixas 2026 + cálculo de energia + equilíbrio/metas)
# ---------------------------------------------------------------------------

def tarifas_shopee_2026(preco: float, cpf_alto_volume: bool = False) -> tuple[float, float, str]:
    """
    Retorna (comissao_frac, taxa_fixa, descricao_faixa) conforme tabela Shopee Brasil
    vigente a partir de 01/10/2026.
    """
    adicional_cpf = 3.00 if cpf_alto_volume else 0.0
    if preco < 9.00:
        return 0.50, adicional_cpf, "Abaixo de R$ 9,00 (regra proporcional: 50%)"
    if preco <= 79.99:
        return 0.20, 4.50 + adicional_cpf, "Até R$ 79,99 (20% + R$ 4,50)"
    if preco <= 99.99:
        return 0.14, 16.00 + adicional_cpf, "R$ 80,00 a R$ 99,99 (14% + R$ 16,00)"
    if preco <= 199.99:
        return 0.14, 20.00 + adicional_cpf, "R$ 100,00 a R$ 199,99 (14% + R$ 20,00)"
    return 0.14, 26.00 + adicional_cpf, "A partir de R$ 200,00 (14% + R$ 26,00)"


def _resolver_preco_alvo_shopee(
    custo_base: float,
    imposto_frac: float,
    margem_alvo_frac: float,
    cpf_alto_volume: bool,
) -> float | None:
    """Encontra o menor preço válido nas faixas da Shopee que atinge a margem alvo."""
    adicional_cpf = 3.00 if cpf_alto_volume else 0.0
    faixas = [
        (0.01, 8.99, 0.50, adicional_cpf),
        (9.00, 79.99, 0.20, 4.50 + adicional_cpf),
        (80.00, 99.99, 0.14, 16.00 + adicional_cpf),
        (100.00, 199.99, 0.14, 20.00 + adicional_cpf),
        (200.00, float("inf"), 0.14, 26.00 + adicional_cpf),
    ]
    candidatos: list[float] = []
    for p_min, p_max, com_f, tx_f in faixas:
        denom = 1.0 - com_f - imposto_frac - margem_alvo_frac
        if denom <= 0:
            continue
        p_calc = (custo_base + tx_f) / denom
        p_test = max(p_calc, p_min)
        if p_test <= p_max + 1e-9:
            # Confirma se no preço candidato o lucro atinge a margem alvo
            lucro = p_test * (1.0 - com_f - imposto_frac) - (custo_base + tx_f)
            if lucro >= p_test * margem_alvo_frac - 1e-6:
                candidatos.append(p_test)
    return min(candidatos) if candidatos else None


def tarifas_tiktok_2026(
    preco: float,
    programa_frete: bool = True,
    afiliado_pct: float = 0.0,
) -> tuple[float, float, float, float, str]:
    """
    Retorna (comissao_base_frac, taxa_fixa, valor_frete_tiktok, valor_afiliado, descricao_faixa)
    conforme tabela vigente do TikTok Shop Brasil:
    - < R$ 50,00: 10% + R$ 4,00
    - >= R$ 50,00: 6% + R$ 6,00
    - Programa de Taxas de Envio (ativo por padrão): +6% com teto de R$ 50,00/item
    - Comissão de afiliados/criadores: opcional
    """
    if preco < 50.00:
        com_base = 0.10
        taxa_fixa = 4.00
        desc = "TikTok < R$ 50,00 (10% + R$ 4,00)"
    else:
        com_base = 0.06
        taxa_fixa = 6.00
        desc = "TikTok ≥ R$ 50,00 (6% + R$ 6,00)"
    valor_frete = min(preco * 0.06, 50.00) if programa_frete else 0.0
    valor_afiliado = preco * (afiliado_pct / 100.0)
    if programa_frete:
        desc += " + Frete 6%"
    return com_base, taxa_fixa, valor_frete, valor_afiliado, desc


def _resolver_preco_alvo_tiktok(
    custo_base: float,
    imposto_frac: float,
    margem_alvo_frac: float,
    programa_frete: bool,
    afiliado_frac: float,
) -> float | None:
    """Encontra o menor preço válido nas faixas do TikTok Shop (incluindo teto R$ 50 do frete)."""
    frete_pct = 0.06 if programa_frete else 0.0
    frete_teto = 50.00 if programa_frete else 0.0
    faixas = [
        (0.01, 49.99, 0.10 + afiliado_frac + frete_pct, 4.00),
        (50.00, 833.33, 0.06 + afiliado_frac + frete_pct, 6.00),
        (833.34, float("inf"), 0.06 + afiliado_frac, 6.00 + frete_teto),
    ]
    candidatos: list[float] = []
    for p_min, p_max, com_f, tx_f in faixas:
        denom = 1.0 - com_f - imposto_frac - margem_alvo_frac
        if denom <= 0:
            continue
        p_calc = (custo_base + tx_f) / denom
        p_test = max(p_calc, p_min)
        if p_test <= p_max + 1e-9:
            lucro = p_test * (1.0 - com_f - imposto_frac) - (custo_base + tx_f)
            if lucro >= p_test * margem_alvo_frac - 1e-6:
                candidatos.append(p_test)
    return min(candidatos) if candidatos else None


def calcular_metricas(params: dict, indicadores: dict | None = None) -> dict:
    ind = indicadores or FALLBACK_INDICADORES

    preco = float(params["preco"])
    gramas = float(params["gramas"])
    preco_kg = float(params["preco_kg"])
    embalagem = float(params["embalagem"])
    outros = float(params["outros"])
    imposto_pct = float(params["imposto_pct"])
    depreciacao = float(params["depreciacao"])
    perdas = float(params["perdas"])
    quantidade = int(params["quantidade"])

    energia_auto = bool(params.get("energia_auto", False))
    potencia_watts = float(params.get("potencia_watts", 150.0))
    tempo_horas = float(params.get("tempo_horas", 2.0))
    tarifa_base_kwh = float(params.get("tarifa_base_kwh", ind.get("tarifa_base_kwh_br", 0.95)))
    adicional_bandeira_kwh = float(ind.get("bandeira_adicional_kwh", 0.0))
    tarifa_efetiva_kwh = tarifa_base_kwh + adicional_bandeira_kwh

    if energia_auto:
        energia = (potencia_watts / 1000.0) * tempo_horas * tarifa_efetiva_kwh
    else:
        energia = float(params.get("energia_manual", 0.30))

    modo_tiktok_auto = bool(params.get("modo_tiktok_auto", False))
    modo_shopee_auto = bool(params.get("modo_shopee_auto", False)) and not modo_tiktok_auto
    shopee_cpf = bool(params.get("shopee_cpf_alto_volume", False))
    tiktok_frete = bool(params.get("tiktok_programa_frete", True))
    tiktok_afiliado_pct = float(params.get("tiktok_afiliado_pct", 0.0)) if modo_tiktok_auto else 0.0

    faixa_marketplace_desc = ""
    valor_frete_tiktok = 0.0
    valor_afiliado = 0.0

    if modo_tiktok_auto:
        if not (math.isfinite(tiktok_afiliado_pct) and 0.0 <= tiktok_afiliado_pct < 100.0):
            raise ValueError("Comissão de afiliado TikTok deve estar entre 0% e menor que 100%.")
        comissao, taxa_fixa, valor_frete_tiktok, valor_afiliado, faixa_marketplace_desc = tarifas_tiktok_2026(
            preco,
            programa_frete=tiktok_frete,
            afiliado_pct=tiktok_afiliado_pct,
        )
        comissao_pct = comissao * 100.0
    elif modo_shopee_auto:
        comissao, taxa_fixa, faixa_marketplace_desc = tarifas_shopee_2026(preco, shopee_cpf)
        comissao_pct = comissao * 100.0
    else:
        comissao_pct = float(params["comissao_pct"])
        comissao = comissao_pct / 100.0
        taxa_fixa = float(params["taxa_fixa"])

    imposto = imposto_pct / 100.0

    # Validação rigorosa de valores finitos e domínios
    campos_nao_negativos = [
        preco, gramas, preco_kg, embalagem, outros, taxa_fixa,
        energia, depreciacao, perdas, potencia_watts, tempo_horas, tarifa_base_kwh,
    ]
    if any((not math.isfinite(v)) or v < 0 for v in campos_nao_negativos) or quantidade < 0:
        raise ValueError("Todos os valores devem ser números finitos e não negativos.")
    if not (math.isfinite(comissao) and 0.0 <= comissao < 1.0):
        raise ValueError("Comissão deve estar entre 0% e menor que 100%.")
    if not (math.isfinite(imposto) and 0.0 <= imposto < 1.0):
        raise ValueError("Imposto deve estar entre 0% e menor que 100%.")

    custo_filamento = (gramas / 1000.0) * preco_kg
    valor_comissao = preco * comissao
    valor_imposto = preco * imposto
    outros_custos_op = embalagem + outros + energia + depreciacao + perdas
    custo_variavel_sem_taxas = custo_filamento + outros_custos_op
    custos = (
        custo_variavel_sem_taxas
        + taxa_fixa
        + valor_comissao
        + valor_frete_tiktok
        + valor_afiliado
        + valor_imposto
    )

    lucro_unitario = preco - custos
    faturamento = preco * quantidade
    lucro_mensal = lucro_unitario * quantidade
    margem_pct = (lucro_unitario / preco) * 100.0 if preco > 0 else None

    denominador = 1.0 - comissao - imposto
    aviso_equilibrio = None
    if modo_tiktok_auto:
        preco_equilibrio = _resolver_preco_alvo_tiktok(
            custo_variavel_sem_taxas, imposto, 0.0, tiktok_frete, tiktok_afiliado_pct / 100.0
        )
        if preco_equilibrio is None:
            aviso_equilibrio = "Não há preço de equilíbrio viável com esse imposto/afiliado nas faixas do TikTok Shop."
    elif modo_shopee_auto:
        preco_equilibrio = _resolver_preco_alvo_shopee(custo_variavel_sem_taxas, imposto, 0.0, shopee_cpf)
        if preco_equilibrio is None:
            aviso_equilibrio = "Não há preço de equilíbrio viável com esse imposto nas faixas da Shopee."
    else:
        if denominador > 0:
            preco_equilibrio = (taxa_fixa + custo_variavel_sem_taxas) / denominador
        else:
            preco_equilibrio = None
            aviso_equilibrio = (
                f"Indisponível: comissão ({percentual_br(comissao_pct)}) + impostos "
                f"({percentual_br(imposto_pct)}) somam {percentual_br(comissao_pct + imposto_pct)} (≥ 100%)."
            )

    # Preços sugeridos para metas de margem líquida (20%, 30%, 40%)
    metas_preco: dict[str, float | None] = {}
    for meta in (20, 30, 40):
        m_frac = meta / 100.0
        if modo_tiktok_auto:
            metas_preco[str(meta)] = _resolver_preco_alvo_tiktok(
                custo_variavel_sem_taxas, imposto, m_frac, tiktok_frete, tiktok_afiliado_pct / 100.0
            )
        elif modo_shopee_auto:
            metas_preco[str(meta)] = _resolver_preco_alvo_shopee(
                custo_variavel_sem_taxas, imposto, m_frac, shopee_cpf
            )
        else:
            denom_m = 1.0 - comissao - imposto - m_frac
            metas_preco[str(meta)] = (
                (taxa_fixa + custo_variavel_sem_taxas) / denom_m if denom_m > 0 else None
            )

    return {
        "preco": preco,
        "quantidade": quantidade,
        "custo_filamento": custo_filamento,
        "energia": energia,
        "tarifa_efetiva_kwh": tarifa_efetiva_kwh,
        "embalagem_e_demais": outros_custos_op,
        "taxa_fixa": taxa_fixa,
        "comissao_pct": comissao_pct,
        "imposto_pct": imposto_pct,
        "valor_comissao": valor_comissao,
        "valor_frete_tiktok": valor_frete_tiktok,
        "valor_afiliado": valor_afiliado,
        "tiktok_afiliado_pct": tiktok_afiliado_pct,
        "valor_imposto": valor_imposto,
        "custos": custos,
        "lucro_unitario": lucro_unitario,
        "faturamento": faturamento,
        "lucro_mensal": lucro_mensal,
        "margem_pct": margem_pct,
        "preco_equilibrio": preco_equilibrio,
        "aviso_equilibrio": aviso_equilibrio,
        "metas_preco": metas_preco,
        "faixa_marketplace_desc": faixa_marketplace_desc,
        "faixa_shopee_desc": faixa_marketplace_desc if modo_shopee_auto else "",
        "modo_shopee_auto": modo_shopee_auto,
        "modo_tiktok_auto": modo_tiktok_auto,
    }


def arredondar_comercial(preco: float) -> float:
    """Arredonda para cima no padrão comercial ',90' (ex.: 23,34 -> 23,90; 23,95 -> 24,90)."""
    if not math.isfinite(preco) or preco <= 0:
        return 0.0
    inteiro = math.floor(preco)
    candidato = inteiro + 0.90
    if candidato >= preco - 1e-6:
        return round(candidato, 2)
    return round(inteiro + 1.90, 2)


def precificar_para_canal(params_canal: dict, indicadores: dict | None = None) -> dict:
    """
    Calcula o preço de venda necessário para um produto dado o peso (gramas), custos
    e a meta desejada (margem líquida % OU lucro líquido fixo em R$/peça).
    """
    ind = indicadores or FALLBACK_INDICADORES
    modo_alvo = str(params_canal.get("modo_alvo_preco", "margem"))
    margem_alvo_pct = float(params_canal.get("margem_desejada_pct", 30.0))
    lucro_alvo_reais = float(params_canal.get("lucro_desejado_reais", 10.0))

    if modo_alvo == "margem":
        if not (math.isfinite(margem_alvo_pct) and 0.0 <= margem_alvo_pct < 100.0):
            raise ValueError("Margem desejada deve estar entre 0% e menor que 100%.")
        m_frac = margem_alvo_pct / 100.0
        extra_lucro = 0.0
    elif modo_alvo == "lucro_reais":
        if not (math.isfinite(lucro_alvo_reais) and lucro_alvo_reais >= 0.0):
            raise ValueError("Lucro desejado em R$ deve ser finito e não negativo.")
        m_frac = 0.0
        extra_lucro = lucro_alvo_reais
    else:
        raise ValueError("Modo de meta inválido (use 'margem' ou 'lucro_reais').")

    base_probe = calcular_metricas({**params_canal, "preco": 0.0}, ind)
    custo_var = base_probe["custo_filamento"] + base_probe["embalagem_e_demais"]
    custo_alvo = custo_var + extra_lucro
    imposto_frac = float(params_canal["imposto_pct"]) / 100.0

    modo_tiktok_auto = bool(params_canal.get("modo_tiktok_auto", False))
    modo_shopee_auto = bool(params_canal.get("modo_shopee_auto", False)) and not modo_tiktok_auto
    shopee_cpf = bool(params_canal.get("shopee_cpf_alto_volume", False))
    tiktok_frete = bool(params_canal.get("tiktok_programa_frete", True))
    tiktok_afil_frac = float(params_canal.get("tiktok_afiliado_pct", 0.0)) / 100.0

    preco_exato: float | None
    if modo_tiktok_auto:
        preco_exato = _resolver_preco_alvo_tiktok(
            custo_alvo, imposto_frac, m_frac, tiktok_frete, tiktok_afil_frac
        )
    elif modo_shopee_auto:
        preco_exato = _resolver_preco_alvo_shopee(custo_alvo, imposto_frac, m_frac, shopee_cpf)
    else:
        com_frac = float(params_canal["comissao_pct"]) / 100.0
        taxa_fixa = float(params_canal["taxa_fixa"])
        denom = 1.0 - com_frac - imposto_frac - m_frac
        preco_exato = (custo_alvo + taxa_fixa) / denom if denom > 0 else None

    if preco_exato is None:
        return {
            "viavel": False,
            "motivo": "Meta inviável com as taxas e impostos atuais (soma de percentuais ≥ 100%).",
            "preco_sugerido": None,
            "preco_comercial": None,
            "custo_filamento": base_probe["custo_filamento"],
            "metricas": None,
            "metricas_comercial": None,
        }

    preco_exato = round(preco_exato, 2)
    # Garante que arredondamento de centavos não fique abaixo da meta
    metricas_exatas = calcular_metricas({**params_canal, "preco": preco_exato}, ind)
    atinge_meta = lambda m: (
        (m["margem_pct"] is not None and m["margem_pct"] >= margem_alvo_pct - 0.05)
        if modo_alvo == "margem"
        else (m["lucro_unitario"] >= lucro_alvo_reais - 0.01)
    )
    if not atinge_meta(metricas_exatas):
        preco_exato = round(preco_exato + 0.01, 2)
        metricas_exatas = calcular_metricas({**params_canal, "preco": preco_exato}, ind)

    # Sugestão comercial ',90' verificada contra salto de faixa (ex.: R$ 79,99 -> R$ 80)
    preco_com = arredondar_comercial(preco_exato)
    metricas_com = calcular_metricas({**params_canal, "preco": preco_com}, ind)
    tentativas = 0
    while not atinge_meta(metricas_com) and tentativas < 40:
        preco_com = round(preco_com + 1.00, 2)
        metricas_com = calcular_metricas({**params_canal, "preco": preco_com}, ind)
        tentativas += 1

    return {
        "viavel": True,
        "motivo": None,
        "preco_sugerido": preco_exato,
        "preco_comercial": preco_com,
        "custo_filamento": metricas_exatas["custo_filamento"],
        "metricas": metricas_exatas,
        "metricas_comercial": metricas_com,
    }


def calcular_preco_por_peso(params: dict, indicadores: dict | None = None) -> dict:
    """Precifica o produto pelo peso para o canal atual e compara todos os canais principais."""
    ind = indicadores or FALLBACK_INDICADORES
    atual = precificar_para_canal(params, ind)

    canais_ordem = [
        "shopee_2026",
        "tiktok_shop_2026",
        "ml_classico_2026",
        "ml_premium_2026",
        "venda_direta",
    ]
    comparativo = []
    for cid in canais_ordem:
        preset = PRESETS_MARKETPLACE[cid]
        p_canal = dict(params)
        p_canal["preset"] = cid
        p_canal["modo_shopee_auto"] = preset["modo_shopee_auto"]
        p_canal["shopee_cpf_alto_volume"] = (
            bool(params.get("shopee_cpf_alto_volume", False)) if cid == "shopee_2026" else False
        )
        p_canal["modo_tiktok_auto"] = preset["modo_tiktok_auto"]
        p_canal["tiktok_programa_frete"] = (
            bool(params.get("tiktok_programa_frete", True)) if cid == "tiktok_shop_2026" else False
        )
        p_canal["tiktok_afiliado_pct"] = (
            float(params.get("tiktok_afiliado_pct", 0.0)) if cid == "tiktok_shop_2026" else 0.0
        )
        p_canal["comissao_pct"] = preset["comissao_pct"]
        p_canal["taxa_fixa"] = preset["taxa_fixa"]

        res_c = precificar_para_canal(p_canal, ind)
        comparativo.append({
            "preset_id": cid,
            "nome": preset["nome"].split("(")[0].strip(),
            "viavel": res_c["viavel"],
            "preco_sugerido": res_c["preco_sugerido"],
            "preco_comercial": res_c["preco_comercial"],
            "lucro_unitario": res_c["metricas"]["lucro_unitario"] if res_c["metricas"] else None,
            "margem_pct": res_c["metricas"]["margem_pct"] if res_c["metricas"] else None,
            "custos": res_c["metricas"]["custos"] if res_c["metricas"] else None,
            "faixa_desc": res_c["metricas"]["faixa_marketplace_desc"] if res_c["metricas"] else "",
        })

    return {
        "gramas": float(params["gramas"]),
        "preco_kg": float(params["preco_kg"]),
        "modo_alvo_preco": str(params.get("modo_alvo_preco", "margem")),
        "margem_desejada_pct": float(params.get("margem_desejada_pct", 30.0)),
        "lucro_desejado_reais": float(params.get("lucro_desejado_reais", 10.0)),
        "atual": atual,
        "comparativo": comparativo,
    }


# ---------------------------------------------------------------------------
# Interface Terminal (CLI)
# ---------------------------------------------------------------------------

def exibir_indicadores_cli(ind: dict) -> None:
    status_map = {
        "ao_vivo": "AO VIVO",
        "parcial_ao_vivo": "PARCIAL AO VIVO",
        "cache_recente": "CACHE RECENTE",
        "offline_cache": "OFFLINE (ÚLTIMO CACHE)",
        "referencia_local": "REFERÊNCIA LOCAL",
    }
    status = status_map.get(ind.get("fonte_status", ""), "LOCAL")
    print(f"\n--- INDICADORES ATUAIS DO MERCADO [{status}] ---")
    print(
        f"  Dólar (USD/BRL):   {moeda(ind['dolar_brl'])} "
        f"({numero_br(ind.get('dolar_variacao_pct', 0.0), 2)}%)"
    )
    print(
        f"  Bandeira ANEEL:    {ind['bandeira_nome']} ({ind['bandeira_competencia']}) "
        f"-> adicional +{moeda(ind['bandeira_adicional_kwh'])}/kWh"
    )
    print(
        f"  IPCA / Selic / CDI: {percentual_br(ind['ipca_pct'])} / "
        f"{percentual_br(ind['selic_pct'])} / {percentual_br(ind['cdi_pct'])}"
    )


def imprimir_resultado_cli(params: dict, res: dict, ind: dict) -> None:
    print("\n================ RESULTADO ESTIMADO ================")
    print(f"Peça / Projeto:                 {params.get('nome_peca', 'Peça 3D')}")
    if res["faixa_marketplace_desc"]:
        print(f"Faixa aplicada:                 {res['faixa_marketplace_desc']}")
    print(f"Faturamento bruto mensal:       {moeda(res['faturamento'])}")
    print(f"Filamento por peça:             {moeda(res['custo_filamento'])}")
    print(f"Energia elétrica por peça:      {moeda(res['energia'])}")
    print(f"Taxa fixa por venda:            {moeda(res['taxa_fixa'])}")
    print(f"Comissão ({percentual_br(res['comissao_pct'])}):            {moeda(res['valor_comissao'])}")
    if res.get("valor_frete_tiktok", 0.0) > 0:
        print(f"Programa Frete TikTok (6%):     {moeda(res['valor_frete_tiktok'])}")
    if res.get("valor_afiliado", 0.0) > 0:
        print(f"Afiliado TikTok ({percentual_br(res['tiktok_afiliado_pct'])}):       {moeda(res['valor_afiliado'])}")
    print(f"Impostos ({percentual_br(res['imposto_pct'])}):            {moeda(res['valor_imposto'])}")
    print(f"Embalagem e demais custos:      {moeda(res['embalagem_e_demais'])}")
    print(f"Custo total estimado por peça:  {moeda(res['custos'])}")
    print(f"Lucro/prejuízo por peça:        {moeda(res['lucro_unitario'])}")
    print(f"Lucro/prejuízo mensal estimado: {moeda(res['lucro_mensal'])}")

    if res["margem_pct"] is not None:
        print(f"Margem líquida estimada:        {percentual_br(res['margem_pct'])}")
    else:
        print("Margem líquida estimada:        Indisponível (preço de venda = R$ 0,00)")

    if res["preco_equilibrio"] is not None:
        print(f"Preço mínimo de equilíbrio:     {moeda(res['preco_equilibrio'])}")
        print("(Preço aproximado para empatar custos variáveis e taxas da venda.)")
    elif res["aviso_equilibrio"]:
        print(f"Preço mínimo de equilíbrio:     {res['aviso_equilibrio']}")

    metas = res["metas_preco"]
    print("\nPreços sugeridos por meta de margem líquida:")
    for meta in ("20", "30", "40"):
        val = metas.get(meta)
        print(f"  - Margem de {meta}%: {moeda(val) if val is not None else 'Inviável com as taxas atuais'}")

    print("\nREFERÊNCIAS ATUAIS:")
    print(f"- Dólar comercial: {moeda(ind['dolar_brl'])} | IPCA: {percentual_br(ind['ipca_pct'])} | Bandeira ANEEL: {ind['bandeira_nome']}.")
    print("- Filamento PLA 1 kg (Brasil 2026): ~R$ 80–130 (comum), ~R$ 100–150 (Silk/HS), ~R$ 55–75 (atacado).")
    print("- Lembre-se: faturamento não é lucro líquido; inclua despesas fixas mensais à parte.")


def calcular_cli(forcar_online: bool = False) -> None:
    print("\n=== CALCULADORA DE LUCRO - IMPRESSÃO 3D (v2.0) ===")
    ind = buscar_indicadores_atuais(forcar=forcar_online)
    exibir_indicadores_cli(ind)

    salvo = carregar_config_atual()
    print("\nEscolha o ponto de partida (pressione ENTER para manter seus últimos valores salvos):")
    print("  [1] Meus últimos valores salvos / padrão atual")
    print("  [2] Shopee Brasil (tabela vigente out/2026 - faixa automática)")
    print("  [3] TikTok Shop Brasil (tabela vigente 2026 - faixa automática)")
    print("  [4] Mercado Livre Clássico (ref. 2026)")
    print("  [5] Mercado Livre Premium (ref. 2026)")
    print("  [6] Venda Direta (Pix / WhatsApp)")
    print("  [7] Referência original do vídeo")
    print("  [P] Precificar pelo peso (informe os gramas e descubra por quanto passar)")
    print("  [W] Abrir interface visual no navegador (Web)")

    escolha = input("\nOpção [1]: ").strip().lower()
    if escolha == "w":
        iniciar_servidor_web()
        return
    if escolha == "p":
        precificar_pelo_peso_cli(salvo, ind)
        return

    params = dict(salvo)
    mapa_presets = {
        "2": "shopee_2026",
        "3": "tiktok_shop_2026",
        "4": "ml_classico_2026",
        "5": "ml_premium_2026",
        "6": "venda_direta",
        "7": "video_original",
    }
    if escolha in mapa_presets:
        pid = mapa_presets[escolha]
        if pid == "video_original":
            params = dict(VIDEO_ORIGINAL_PARAMS)
        else:
            preset = PRESETS_MARKETPLACE[pid]
            params["preset"] = pid
            params["modo_shopee_auto"] = preset["modo_shopee_auto"]
            params["shopee_cpf_alto_volume"] = preset["shopee_cpf_alto_volume"]
            params["modo_tiktok_auto"] = preset["modo_tiktok_auto"]
            params["tiktok_programa_frete"] = preset["tiktok_programa_frete"]
            params["tiktok_afiliado_pct"] = preset["tiktok_afiliado_pct"]
            params["comissao_pct"] = preset["comissao_pct"]
            params["taxa_fixa"] = preset["taxa_fixa"]
            print(f"Preset aplicado: {preset['nome']}\n  ({preset['descricao']})")

    print("\nPressione ENTER em qualquer campo para manter o valor sugerido.\n")
    nome = input(f"Nome da peça/projeto [{params['nome_peca']}]: ").strip()
    if nome:
        params["nome_peca"] = nome

    params["preco"] = ler_float("Preço de venda por peça (R$)", params["preco"], minimo=0.0)
    params["gramas"] = ler_float("Filamento usado por peça (g)", params["gramas"], minimo=0.0, casas=1)
    params["preco_kg"] = ler_float("Preço do filamento por kg (R$)", params["preco_kg"], minimo=0.0)
    params["embalagem"] = ler_float("Caixinha, etiqueta e embalagem por peça (R$)", params["embalagem"], minimo=0.0)
    params["outros"] = ler_float("Outros custos variáveis por peça (R$)", params["outros"], minimo=0.0)

    if params.get("modo_tiktok_auto"):
        params["tiktok_programa_frete"] = ler_sim_nao(
            "Incluir Programa de Taxas de Envio TikTok (+6%, teto R$ 50/item - padrão)?",
            padrao=bool(params.get("tiktok_programa_frete", True)),
        )
        params["tiktok_afiliado_pct"] = ler_float(
            "Comissão de afiliado/criador TikTok (%) [0 para sem afiliado]",
            float(params.get("tiktok_afiliado_pct", 0.0)),
            minimo=0.0,
            maximo=100.0,
            exclusivo_max=True,
            casas=1,
        )
        com_f, tx_f, frete_v, afil_v, desc_f = tarifas_tiktok_2026(
            params["preco"],
            programa_frete=params["tiktok_programa_frete"],
            afiliado_pct=params["tiktok_afiliado_pct"],
        )
        params["comissao_pct"] = com_f * 100.0
        params["taxa_fixa"] = tx_f
        print(
            f"-> Tarifa TikTok Shop aplicada: {desc_f} "
            f"(Taxa fixa {moeda(tx_f)} | Comissão {percentual_br(params['comissao_pct'])} | Frete {moeda(frete_v)})"
        )
    elif params.get("modo_shopee_auto"):
        params["shopee_cpf_alto_volume"] = ler_sim_nao(
            "Vendedor CPF com mais de 450 pedidos em 90 dias (+R$ 3,00/item)?",
            padrao=bool(params.get("shopee_cpf_alto_volume", False)),
        )
        com_f, tx_f, desc_f = tarifas_shopee_2026(params["preco"], params["shopee_cpf_alto_volume"])
        params["comissao_pct"] = com_f * 100.0
        params["taxa_fixa"] = tx_f
        print(f"-> Tarifa Shopee aplicada automaticamente: {desc_f} (Taxa fixa {moeda(tx_f)} | Comissão {percentual_br(params['comissao_pct'])})")
    else:
        params["taxa_fixa"] = ler_float("Taxa fixa do marketplace por venda (R$)", params["taxa_fixa"], minimo=0.0)
        params["comissao_pct"] = ler_float(
            "Comissão do marketplace (%)",
            params["comissao_pct"],
            minimo=0.0,
            maximo=100.0,
            exclusivo_max=True,
            casas=1,
        )

    params["imposto_pct"] = ler_float(
        "Impostos sobre a venda (%)",
        params["imposto_pct"],
        minimo=0.0,
        maximo=100.0,
        exclusivo_max=True,
        casas=1,
    )

    usar_energia_auto = ler_sim_nao(
        "Calcular energia automaticamente por Watts × horas × kWh + Bandeira ANEEL?",
        padrao=bool(params.get("energia_auto", True)),
    )
    params["energia_auto"] = usar_energia_auto
    if usar_energia_auto:
        print("\nImpressora:")
        print("  [1] Anycubic Kobra X (média real ~110 W | pico 1450 W)")
        print("  [2] Creality Ender 3 (média real ~125 W | fonte 350 W)")
        print("  [3] Outra / manter atual")
        esc_imp = input("Escolha a impressora [ENTER = manter]: ").strip()
        if esc_imp == "1":
            params["impressora"] = "anycubic_kobra_x"
            params["potencia_watts"] = PRESETS_IMPRESSORA["anycubic_kobra_x"]["potencia_watts"]
        elif esc_imp == "2":
            params["impressora"] = "creality_ender_3"
            params["potencia_watts"] = PRESETS_IMPRESSORA["creality_ender_3"]["potencia_watts"]
        elif esc_imp == "3":
            params["impressora"] = "personalizada"
            params["potencia_watts"] = ler_float("Consumo médio da impressora (W)", params["potencia_watts"], minimo=0.0, casas=0)
        params["tempo_horas"] = ler_float("Tempo de impressão por peça (horas)", params["tempo_horas"], minimo=0.0, casas=2)
        params["tarifa_base_kwh"] = ler_float(
            f"Tarifa base de energia (R$/kWh, +bandeira {ind['bandeira_nome']})",
            params["tarifa_base_kwh"],
            minimo=0.0,
            casas=2,
        )
    else:
        params["energia_manual"] = ler_float("Energia elétrica por peça (R$)", params["energia_manual"], minimo=0.0)

    params["depreciacao"] = ler_float("Reserva/manutenção da impressora por peça (R$)", params["depreciacao"], minimo=0.0)
    params["perdas"] = ler_float("Reserva para falhas e desperdício por peça (R$)", params["perdas"], minimo=0.0)
    params["quantidade"] = ler_int("Quantidade de peças vendidas por mês", int(params["quantidade"]), minimo=0)

    res = calcular_metricas(params, ind)
    imprimir_resultado_cli(params, res, ind)

    if ler_sim_nao("\nSalvar esses valores como padrão atual e registrar no histórico?", padrao=True):
        salvar_config_atual(params)
        registrar_historico(params, res, ind)
        print(f"Salvo em '{CONFIG_FILE.name}' e registrado em '{HIST_FILE.name}'.")


def precificar_pelo_peso_cli(salvo: dict, ind: dict) -> None:
    print("\n=== PRECIFICAR PELO PESO DO PRODUTO ===")
    print("Informe o peso da peça e a meta desejada para descobrir o valor de venda.\n")
    params = dict(salvo)
    params["gramas"] = ler_float("Peso do produto em filamento (g)", params["gramas"], minimo=0.0, casas=1)
    params["preco_kg"] = ler_float("Preço do filamento por kg (R$)", params["preco_kg"], minimo=0.0)
    params["imposto_pct"] = ler_float(
        "Impostos sobre a venda (%)",
        params["imposto_pct"],
        minimo=0.0,
        maximo=100.0,
        exclusivo_max=True,
        casas=1,
    )

    usar_margem = ler_sim_nao("Definir meta por margem líquida (%)? (N = lucro fixo em R$/peça)", padrao=True)
    if usar_margem:
        params["modo_alvo_preco"] = "margem"
        params["margem_desejada_pct"] = ler_float(
            "Margem líquida desejada (%)",
            float(params.get("margem_desejada_pct", 30.0)),
            minimo=0.0,
            maximo=100.0,
            exclusivo_max=True,
            casas=1,
        )
    else:
        params["modo_alvo_preco"] = "lucro_reais"
        params["lucro_desejado_reais"] = ler_float(
            "Lucro líquido desejado por peça (R$)",
            float(params.get("lucro_desejado_reais", 10.0)),
            minimo=0.0,
        )

    rel = calcular_preco_por_peso(params, ind)
    custo_fil = (params["gramas"] / 1000.0) * params["preco_kg"]
    print(f"\n========== VALOR PARA PASSAR O PRODUTO ({numero_br(params['gramas'], 1)} g) ==========")
    print(f"Custo de filamento: {moeda(custo_fil)} (a {moeda(params['preco_kg'])}/kg)\n")
    print(f"{'Canal':<24} {'Preço Exato':>13} {'Sugestão ,90':>14} {'Lucro/Peça':>13} {'Margem':>9}")
    print("-" * 77)
    for item in rel["comparativo"]:
        if item["viavel"]:
            print(
                f"{item['nome']:<24} {moeda(item['preco_sugerido']):>13} "
                f"{moeda(item['preco_comercial']):>14} {moeda(item['lucro_unitario']):>13} "
                f"{percentual_br(item['margem_pct']):>9}"
            )
        else:
            print(f"{item['nome']:<24} {'Inviável com as taxas/impostos atuais':>51}")


# ---------------------------------------------------------------------------
# Interface Web Local (--web) - Zero dependências externas
# ---------------------------------------------------------------------------

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Calculadora 3D — Preço Fácil</title>
<style>
  :root {
    --bg: #f4f6fb;
    --card: #ffffff;
    --soft: #f8fafc;
    --border: #e2e8f0;
    --text: #0f172a;
    --muted: #64748b;
    --accent: #2563eb;
    --accent-soft: #eff6ff;
    --green: #15803d;
    --green-bg: #f0fdf4;
    --green-border: #bbf7d0;
    --red: #b91c1c;
    --red-bg: #fef2f2;
    --red-border: #fecaca;
    --yellow-bg: #fefce8;
    --yellow-text: #a16207;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
    background: var(--bg);
    color: var(--text);
    min-height: 100vh;
    padding: 22px 16px 40px;
  }
  .wrap { max-width: 980px; margin: 0 auto; }

  header {
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 12px; margin-bottom: 18px;
  }
  .brand h1 { margin: 0; font-size: 1.5rem; letter-spacing: -0.02em; }
  .brand p { margin: 3px 0 0; color: var(--muted); font-size: 0.92rem; }
  .market-pill {
    display: inline-flex; align-items: center; gap: 8px;
    background: var(--card); border: 1px solid var(--border); border-radius: 999px;
    padding: 7px 14px; font-size: 0.82rem; color: var(--muted); cursor: pointer;
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04); transition: border-color 0.15s;
  }
  .market-pill:hover { border-color: var(--accent); color: var(--text); }
  .dot-live { width: 8px; height: 8px; border-radius: 50%; background: #22c55e; display: inline-block; }

  .tabs {
    display: flex; gap: 8px; background: var(--card); padding: 6px;
    border-radius: 14px; border: 1px solid var(--border);
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04); margin-bottom: 20px;
    flex-wrap: wrap;
  }
  .tab-btn {
    flex: 1; min-width: 140px; border: none; background: transparent; color: var(--muted);
    font: inherit; font-size: 0.93rem; font-weight: 600; padding: 10px 14px;
    border-radius: 10px; cursor: pointer; transition: all 0.15s ease;
  }
  .tab-btn:hover { color: var(--text); background: var(--soft); }
  .tab-btn.active { background: var(--accent); color: #ffffff; box-shadow: 0 3px 10px rgba(37, 99, 235, 0.25); }
  .tab-panel { display: none; }
  .tab-panel.active { display: block; }

  .grid-2 { display: grid; grid-template-columns: 1.05fr 0.95fr; gap: 18px; align-items: start; }
  @media (max-width: 820px) { .grid-2 { grid-template-columns: 1fr; } }
  .card {
    background: var(--card); border: 1px solid var(--border); border-radius: 16px;
    padding: 20px; box-shadow: 0 4px 16px rgba(15, 23, 42, 0.04);
  }
  .card + .card { margin-top: 16px; }
  .step-title {
    font-size: 0.88rem; font-weight: 700; color: var(--text);
    margin: 0 0 8px; display: flex; align-items: center; gap: 8px;
  }
  .step-num {
    width: 22px; height: 22px; border-radius: 50%; background: var(--accent-soft);
    color: var(--accent); font-size: 0.78rem; font-weight: 800;
    display: inline-flex; align-items: center; justify-content: center;
  }
  .step-block { margin-bottom: 18px; }
  .step-block:last-child { margin-bottom: 0; }
  .helper { font-size: 0.8rem; color: var(--muted); margin-top: 5px; line-height: 1.35; }

  .channels { display: flex; flex-wrap: wrap; gap: 8px; }
  .ch-btn {
    border: 1px solid var(--border); background: var(--soft); color: var(--text);
    font: inherit; font-size: 0.86rem; font-weight: 600; padding: 8px 13px;
    border-radius: 10px; cursor: pointer; transition: all 0.15s;
  }
  .ch-btn:hover { border-color: var(--accent); }
  .ch-btn.active {
    background: var(--accent-soft); border-color: var(--accent); color: var(--accent);
  }

  input[type="text"], input[type="number"] {
    width: 100%; background: #ffffff; border: 1.5px solid var(--border); color: var(--text);
    border-radius: 10px; padding: 10px 12px; font-size: 1rem; font-family: inherit;
    outline: none; transition: border-color 0.15s, box-shadow 0.15s;
  }
  input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.12); }
  input:disabled { background: #f1f5f9; color: var(--muted); cursor: not-allowed; }
  .big-input { font-size: 1.25rem !important; font-weight: 700; }

  .row-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  @media (max-width: 520px) { .row-2 { grid-template-columns: 1fr; } }

  .seg { display: flex; gap: 6px; margin-bottom: 8px; }
  .seg button {
    flex: 1; border: 1px solid var(--border); background: var(--soft); color: var(--muted);
    font: inherit; font-size: 0.84rem; font-weight: 600; padding: 8px; border-radius: 9px; cursor: pointer;
  }
  .seg button.active { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }

  .chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
  .chip {
    border: 1px solid var(--border); background: #ffffff; color: var(--muted);
    font: inherit; font-size: 0.8rem; font-weight: 600; padding: 5px 11px;
    border-radius: 999px; cursor: pointer;
  }
  .chip:hover { border-color: var(--accent); color: var(--accent); }

  .price-hero {
    background: var(--green-bg); border: 1.5px solid var(--green-border);
    border-radius: 14px; padding: 18px; text-align: center; margin-bottom: 14px;
  }
  .price-hero.error { background: var(--red-bg); border-color: var(--red-border); }
  .price-hero-label {
    font-size: 0.8rem; font-weight: 700; text-transform: uppercase;
    letter-spacing: 0.05em; color: var(--green);
  }
  .price-hero.error .price-hero-label { color: var(--red); }
  .price-hero-val {
    font-size: 2.55rem; font-weight: 800; color: var(--green);
    margin: 4px 0; font-variant-numeric: tabular-nums; letter-spacing: -0.02em;
  }
  .price-hero.error .price-hero-val { color: var(--red); font-size: 1.6rem; }
  .price-hero-sub { font-size: 0.86rem; color: #166534; }
  .price-hero.error .price-hero-sub { color: var(--red); }

  .mini-stats { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 12px; }
  .stat {
    background: var(--soft); border: 1px solid var(--border); border-radius: 12px; padding: 12px;
  }
  .stat-label { font-size: 0.78rem; color: var(--muted); }
  .stat-val { font-size: 1.16rem; font-weight: 700; margin-top: 3px; font-variant-numeric: tabular-nums; }
  .stat.good .stat-val { color: var(--green); }

  .month-box {
    background: var(--soft); border: 1px solid var(--border); border-radius: 12px;
    padding: 12px 14px; display: flex; flex-wrap: wrap; justify-content: space-between;
    align-items: center; gap: 10px; margin-bottom: 14px;
  }
  .month-inline { display: flex; align-items: center; gap: 6px; font-size: 0.85rem; color: var(--muted); }
  .month-inline input { width: 72px; padding: 5px 8px; font-size: 0.9rem; font-weight: 700; text-align: center; }
  .month-val { font-size: 1.15rem; font-weight: 800; color: var(--green); }

  details {
    border: 1px solid var(--border); border-radius: 12px; background: var(--soft);
    padding: 10px 14px; margin-top: 12px;
  }
  summary {
    cursor: pointer; font-weight: 600; font-size: 0.88rem; color: var(--text);
    list-style: none; display: flex; justify-content: space-between; align-items: center;
  }
  summary::-webkit-details-marker { display: none; }
  summary::after { content: "▾"; color: var(--muted); font-size: 1rem; }
  details[open] summary::after { content: "▴"; }
  .details-body { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--border); }

  .cost-list { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
  .cost-list td { padding: 6px 2px; border-bottom: 1px solid var(--border); }
  .cost-list tr:last-child td { border-bottom: none; font-weight: 700; padding-top: 8px; }
  .cost-list td:last-child { text-align: right; font-variant-numeric: tabular-nums; }

  .field-sm { margin-bottom: 10px; }
  .field-sm label { display: block; font-size: 0.8rem; color: var(--muted); margin-bottom: 4px; font-weight: 600; }
  .check-line {
    display: flex; align-items: center; gap: 8px; font-size: 0.85rem; color: var(--text);
    margin: 8px 0; cursor: pointer;
  }
  .check-line input { width: 16px; height: 16px; accent-color: var(--accent); }

  .save-bar { display: flex; gap: 8px; margin-top: 14px; flex-wrap: wrap; }
  .save-bar input { flex: 1; min-width: 150px; font-size: 0.9rem; padding: 9px 11px; }
  .btn-primary {
    border: none; background: var(--accent); color: #ffffff; font: inherit;
    font-size: 0.9rem; font-weight: 600; padding: 10px 16px; border-radius: 10px;
    cursor: pointer; transition: opacity 0.15s;
  }
  .btn-primary:hover { opacity: 0.92; }
  .btn-soft {
    border: 1px solid var(--border); background: #ffffff; color: var(--text); font: inherit;
    font-size: 0.84rem; font-weight: 600; padding: 7px 12px; border-radius: 9px; cursor: pointer;
  }
  .btn-soft:hover { border-color: var(--accent); color: var(--accent); }

  .table-wrap { overflow-x: auto; }
  table.clean { width: 100%; border-collapse: collapse; font-size: 0.9rem; }
  table.clean th, table.clean td { padding: 11px 8px; text-align: left; border-bottom: 1px solid var(--border); }
  table.clean th { font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }
  table.clean tr.highlight { background: var(--accent-soft); }

  .sim-row { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-top: 10px; }
  .sim-row input { max-width: 180px; font-size: 1.15rem; font-weight: 700; }
  .sim-answer {
    flex: 1; min-width: 240px; padding: 12px 15px; border-radius: 12px;
    font-size: 0.94rem; font-weight: 600; border: 1px solid var(--border); background: var(--soft);
  }
  .sim-answer.ok { background: var(--green-bg); border-color: var(--green-border); color: var(--green); }
  .sim-answer.loss { background: var(--red-bg); border-color: var(--red-border); color: var(--red); }

  .mkt-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; margin-top: 12px; }
  .mkt-box { background: var(--soft); border: 1px solid var(--border); border-radius: 12px; padding: 14px; }
  .mkt-label { font-size: 0.78rem; color: var(--muted); font-weight: 600; }
  .mkt-val { font-size: 1.3rem; font-weight: 800; margin-top: 4px; }
  .mkt-sub { font-size: 0.8rem; color: var(--muted); margin-top: 3px; }
  .pill-flag { display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 0.85rem; font-weight: 700; }
  .pill-flag.verde { background: var(--green-bg); color: var(--green); border: 1px solid var(--green-border); }
  .pill-flag.amarela { background: var(--yellow-bg); color: var(--yellow-text); border: 1px solid #fde047; }
  .pill-flag.vermelha { background: var(--red-bg); color: var(--red); border: 1px solid var(--red-border); }

  .toast {
    position: fixed; bottom: 20px; right: 20px; background: #0f172a; color: #ffffff;
    padding: 11px 16px; border-radius: 10px; font-size: 0.88rem; font-weight: 500;
    box-shadow: 0 10px 25px rgba(15, 23, 42, 0.25); opacity: 0; pointer-events: none; transition: opacity 0.2s;
  }
  .toast.show { opacity: 1; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <h1>Calculadora 3D</h1>
      <p>Coloque o peso da peça e descubra na hora por quanto vender</p>
    </div>
    <button type="button" class="market-pill" id="btnPillMercado" title="Ver valores atuais do mercado">
      <span class="dot-live"></span>
      <span id="pillMercadoTexto">Carregando valores de hoje...</span>
    </button>
  </header>

  <nav class="tabs" role="tablist">
    <button type="button" class="tab-btn active" data-tab="tabCalcular">1. Calcular Preço</button>
    <button type="button" class="tab-btn" data-tab="tabComparar">2. Comparar Sites</button>
    <button type="button" class="tab-btn" data-tab="tabHistorico">3. Histórico e Mercado</button>
  </nav>

  <!-- ABA 1: CALCULAR PREÇO (SIMPLES E LIMPA) -->
  <section id="tabCalcular" class="tab-panel active">
    <div class="grid-2">
      <!-- Esquerda: só 4 passos fáceis -->
      <div class="card">
        <div class="step-block">
          <div class="step-title"><span class="step-num">1</span> Onde você vai vender?</div>
          <div class="channels" id="channelsBar"></div>
          <div class="helper" id="channelDesc">As taxas oficiais do site são calculadas automaticamente.</div>
        </div>

        <div class="step-block">
          <div class="step-title"><span class="step-num">2</span> Qual impressora vai fazer a peça?</div>
          <div class="channels" id="printersBar"></div>
          <div class="helper" id="printerDesc">Consumo médio real imprimindo em PLA (com bandeira de luz atual).</div>
        </div>

        <div class="step-block">
          <div class="step-title"><span class="step-num">3</span> Peso e tempo da peça</div>
          <div class="row-2">
            <div>
              <label for="gramas" style="display:block; font-size:0.8rem; color:var(--muted); margin-bottom:4px; font-weight:600;">Peso (em gramas)</label>
              <input id="gramas" class="big-input" type="number" step="1" min="0" placeholder="Ex.: 100" />
            </div>
            <div>
              <label for="tempo_horas" style="display:block; font-size:0.8rem; color:var(--muted); margin-bottom:4px; font-weight:600;">Tempo (em horas)</label>
              <input id="tempo_horas" class="big-input" type="number" step="0.25" min="0" placeholder="Ex.: 2" />
            </div>
          </div>
          <div class="helper">Esses dois dados aparecem no fatiador (Bambu Studio, Orca, Cura).</div>
        </div>

        <div class="step-block">
          <div class="step-title"><span class="step-num">4</span> Quanto paga no rolo de 1 kg de filamento? (R$)</div>
          <input id="preco_kg" type="number" step="1" min="0" placeholder="Ex.: 95" />
          <div class="helper">Média no Brasil hoje: R$ 80 a R$ 130 (PLA comum).</div>
        </div>

        <div class="step-block">
          <div class="step-title"><span class="step-num">5</span> Quanto quer ganhar em cada peça?</div>
          <div class="seg">
            <button type="button" id="btnModoMargem" class="active">Em porcentagem (%)</button>
            <button type="button" id="btnModoLucro">Em reais (R$)</button>
          </div>
          <div id="wrapMetaMargem">
            <input id="margem_desejada_pct" type="number" step="1" min="0" max="99" />
            <div class="chips">
              <button type="button" class="chip" data-margem="20">20%</button>
              <button type="button" class="chip" data-margem="30">30% (recomendado)</button>
              <button type="button" class="chip" data-margem="40">40%</button>
              <button type="button" class="chip" data-margem="50">50%</button>
            </div>
          </div>
          <div id="wrapMetaLucro" style="display:none;">
            <input id="lucro_desejado_reais" type="number" step="0.5" min="0" />
            <div class="chips">
              <button type="button" class="chip" data-lucro="5">R$ 5</button>
              <button type="button" class="chip" data-lucro="10">R$ 10</button>
              <button type="button" class="chip" data-lucro="15">R$ 15</button>
              <button type="button" class="chip" data-lucro="25">R$ 25</button>
              <button type="button" class="chip" data-lucro="50">R$ 50</button>
            </div>
          </div>
        </div>

        <details id="detalhesAvancados">
          <summary>Ajustar custos extras (embalagem, imposto, luz, afiliado)</summary>
          <div class="details-body">
            <div class="row-2">
              <div class="field-sm">
                <label for="embalagem">Embalagem / etiqueta (R$)</label>
                <input id="embalagem" type="number" step="0.10" min="0" />
              </div>
              <div class="field-sm">
                <label for="imposto_pct">Imposto sobre venda (%) — MEI use 0</label>
                <input id="imposto_pct" type="number" step="0.5" min="0" max="99" />
              </div>
              <div class="field-sm">
                <label for="depreciacao">Manutenção da impressora (R$)</label>
                <input id="depreciacao" type="number" step="0.10" min="0" />
              </div>
              <div class="field-sm">
                <label for="perdas">Reserva para falhas (R$)</label>
                <input id="perdas" type="number" step="0.10" min="0" />
              </div>
              <div class="field-sm">
                <label for="outros">Outros gastos por peça (R$)</label>
                <input id="outros" type="number" step="0.10" min="0" />
              </div>
            </div>

            <div id="boxOpcoesShopee" style="display:none; margin-top:6px;">
              <label class="check-line">
                <input id="shopee_cpf_alto_volume" type="checkbox" />
                <span>Vendo no CPF com mais de 450 pedidos em 90 dias (+R$ 3,00/item)</span>
              </label>
            </div>

            <div id="boxOpcoesTiktok" style="display:none; margin-top:6px;">
              <label class="check-line">
                <input id="tiktok_programa_frete" type="checkbox" />
                <span>Programa de Frete do TikTok Shop (+6%, teto R$ 50 — padrão)</span>
              </label>
              <div class="field-sm" style="margin-top:6px;">
                <label for="tiktok_afiliado_pct">Comissão de afiliado / criador TikTok (%) — opcional</label>
                <input id="tiktok_afiliado_pct" type="number" step="0.5" min="0" max="99" />
              </div>
            </div>

            <div id="boxTaxasManuais" style="display:none; margin-top:8px;">
              <div class="row-2">
                <div class="field-sm">
                  <label for="comissao_pct">Comissão do site (%)</label>
                  <input id="comissao_pct" type="number" step="0.5" min="0" max="99" />
                </div>
                <div class="field-sm">
                  <label for="taxa_fixa">Taxa fixa por venda (R$)</label>
                  <input id="taxa_fixa" type="number" step="0.10" min="0" />
                </div>
              </div>
            </div>

            <label class="check-line" style="margin-top:10px;">
              <input id="energia_auto" type="checkbox" />
              <span>Calcular conta de luz automaticamente (com bandeira ANEEL de hoje)</span>
            </label>
            <div id="boxEnergiaAuto" class="row-2">
              <div class="field-sm">
                <label for="potencia_watts">Potência média da impressora (W)</label>
                <input id="potencia_watts" type="number" step="5" min="0" />
              </div>
              <div class="field-sm">
                <label for="tarifa_base_kwh">Valor do kWh na sua conta (R$)</label>
                <input id="tarifa_base_kwh" type="number" step="0.01" min="0" />
              </div>
            </div>
            <div id="boxEnergiaManual" class="field-sm" style="display:none;">
              <label for="energia_manual">Gasto de luz por peça (R$)</label>
              <input id="energia_manual" type="number" step="0.05" min="0" />
            </div>
          </div>
        </details>
      </div>

      <!-- Direita: resposta clara e objetiva -->
      <div class="card">
        <div class="price-hero" id="priceHero">
          <div class="price-hero-label" id="heroLabel">Preço sugerido para anunciar</div>
          <div class="price-hero-val" id="heroPreco">—</div>
          <div class="price-hero-sub" id="heroSub">Calculando...</div>
        </div>

        <div class="mini-stats">
          <div class="stat good">
            <div class="stat-label">Sobra no seu bolso (por peça)</div>
            <div class="stat-val" id="resLucro">—</div>
          </div>
          <div class="stat">
            <div class="stat-label">Gasto total (fazer + taxas)</div>
            <div class="stat-val" id="resCusto">—</div>
          </div>
        </div>

        <div class="month-box">
          <div class="month-inline">
            <span>Se vender</span>
            <input id="quantidade" type="number" step="1" min="0" />
            <span>peças/mês, seu lucro será:</span>
          </div>
          <div class="month-val" id="resLucroMes">—</div>
        </div>

        <details>
          <summary>Ver para onde vai cada real desta venda</summary>
          <div class="details-body">
            <table class="cost-list">
              <tr><td>Filamento usado (<span id="detGramas">0</span> g)</td><td id="detFilamento">—</td></tr>
              <tr><td>Conta de luz (<span id="detLuzInfo">—</span>)</td><td id="detEnergia">—</td></tr>
              <tr><td>Taxa fixa do site</td><td id="detTaxaFixa">—</td></tr>
              <tr><td>Comissão do site (<span id="detComPct">0%</span>)</td><td id="detComissao">—</td></tr>
              <tr id="detRowFrete" style="display:none;"><td>Programa de Frete TikTok (6%)</td><td id="detFrete">—</td></tr>
              <tr id="detRowAfiliado" style="display:none;"><td>Comissão de afiliado (<span id="detAfilPct">0%</span>)</td><td id="detAfiliado">—</td></tr>
              <tr><td>Imposto (<span id="detImpPct">0%</span>)</td><td id="detImposto">—</td></tr>
              <tr><td>Embalagem, manutenção e falhas</td><td id="detOutros">—</td></tr>
              <tr><td>Preço mínimo só para empatar (lucro zero)</td><td id="detEmpate">—</td></tr>
            </table>
          </div>
        </details>

        <div class="save-bar">
          <input id="nome_peca" type="text" placeholder="Nome da peça (ex.: Vaso 3D)" />
          <button type="button" class="btn-primary" id="btnSalvar">Salvar cálculo</button>
        </div>
      </div>
    </div>
  </section>

  <!-- ABA 2: COMPARAR SITES E SIMULADOR DE PREÇO -->
  <section id="tabComparar" class="tab-panel">
    <div class="card">
      <div class="step-title" style="font-size:1.02rem; margin-bottom:4px;">Por quanto anunciar esta peça em cada site</div>
      <div class="helper" id="compResumo" style="margin-bottom:14px;">Mesmo peso e mesma meta de lucro em todos os canais.</div>
      <div class="table-wrap">
        <table class="clean">
          <thead>
            <tr>
              <th>Site / Canal</th>
              <th>Anunciar por (,90)</th>
              <th>Mínimo exato</th>
              <th>Sobra no bolso</th>
              <th></th>
            </tr>
          </thead>
          <tbody id="compBody"></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="step-title" style="font-size:1.02rem; margin-bottom:4px;">E se eu quiser cobrar outro valor?</div>
      <div class="helper">Teste qualquer preço (por exemplo, o preço de um concorrente) para ver se dá lucro ou prejuízo no site escolhido.</div>
      <div class="sim-row">
        <div>
          <label for="precoSimular" style="display:block; font-size:0.78rem; color:var(--muted); font-weight:600; margin-bottom:4px;">Se eu cobrar (R$):</label>
          <input id="precoSimular" type="number" step="0.10" min="0" placeholder="Ex.: 29,90" />
        </div>
        <div class="sim-answer" id="simResultado">Digite um preço ao lado para simular.</div>
      </div>
    </div>
  </section>

  <!-- ABA 3: HISTÓRICO E VALORES ATUAIS DO MERCADO -->
  <section id="tabHistorico" class="tab-panel">
    <div class="card">
      <div style="display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:10px;">
        <div>
          <div class="step-title" style="font-size:1.02rem; margin:0;">Valores atuais do mercado</div>
          <div class="helper" id="mktStatus">Consultados automaticamente (ANEEL, Dólar e IPCA).</div>
        </div>
        <button type="button" class="btn-soft" id="btnAtualizar">Atualizar valores de hoje</button>
      </div>
      <div class="mkt-grid">
        <div class="mkt-box">
          <div class="mkt-label">Bandeira da conta de luz (ANEEL)</div>
          <div class="mkt-val" id="indBandeira">—</div>
          <div class="mkt-sub" id="indBandeiraSub">—</div>
        </div>
        <div class="mkt-box">
          <div class="mkt-label">Dólar hoje (USD/BRL)</div>
          <div class="mkt-val" id="indDolar">—</div>
          <div class="mkt-sub" id="indDolarSub">Referência para peças e filamentos importados</div>
        </div>
        <div class="mkt-box">
          <div class="mkt-label">Inflação (IPCA)</div>
          <div class="mkt-val" id="indIpca">—</div>
          <div class="mkt-sub" id="indSelicSub">—</div>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="step-title" style="font-size:1.02rem; margin-bottom:4px;">Consumo de luz das suas impressoras (tarifa de hoje)</div>
      <div class="helper" id="impCompResumo" style="margin-bottom:10px;">Calculado com a tarifa de energia configurada + bandeira ANEEL vigente.</div>
      <div class="table-wrap">
        <table class="clean">
          <thead>
            <tr>
              <th>Impressora</th><th>Consumo médio (PLA)</th><th>Pico / Fonte</th><th>Custo por 1 hora</th><th>Custo por 10 horas</th>
            </tr>
          </thead>
          <tbody id="impCompBody"></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="step-title" style="font-size:1.02rem; margin-bottom:10px;">Meus cálculos salvos</div>
      <div class="table-wrap">
        <table class="clean">
          <thead>
            <tr>
              <th>Data</th><th>Peça</th><th>Site</th><th>Preço cobrado</th><th>Lucro/peça</th><th>Lucro/mês</th>
            </tr>
          </thead>
          <tbody id="histBody">
            <tr><td colspan="6" style="color:var(--muted);">Nenhum cálculo salvo ainda. Use o botão "Salvar cálculo" na primeira aba.</td></tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</div>

<div class="toast" id="toast"></div>

<script>
const BRL = v => (v == null || !isFinite(v)) ? "—" : v.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
const PCT = v => (v == null || !isFinite(v)) ? "—" : v.toLocaleString("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + "%";

const CANAIS_SIMPLES = [
  { id: "shopee_2026", label: "Shopee" },
  { id: "tiktok_shop_2026", label: "TikTok Shop" },
  { id: "ml_classico_2026", label: "Mercado Livre" },
  { id: "ml_premium_2026", label: "ML Sem Juros" },
  { id: "venda_direta", label: "Venda Direta (Pix)" },
];

let STATE = { presets: {}, impressoras: {}, indicadores: {}, params: {}, historico: [] };
let LAST_REL = null;
let timer = null;

function showToast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.classList.add("show");
  setTimeout(() => t.classList.remove("show"), 2600);
}

function abrirAba(tabId) {
  document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-panel").forEach(p => p.classList.toggle("active", p.id === tabId));
}

document.querySelectorAll(".tab-btn").forEach(b => b.onclick = () => abrirAba(b.dataset.tab));
document.getElementById("btnPillMercado").onclick = () => abrirAba("tabHistorico");

function nomeCurtoCanal(presetId) {
  const found = CANAIS_SIMPLES.find(c => c.id === presetId);
  return found ? found.label : (presetId || "Personalizado");
}

function renderIndicadores(ind) {
  const bn = ind.bandeira_nome || "Verde";
  const bClass = bn.toLowerCase().includes("vermelh") ? "vermelha" : (bn.toLowerCase().includes("amarel") ? "amarela" : "verde");
  document.getElementById("pillMercadoTexto").textContent = `Luz: Bandeira ${bn} • Dólar ${BRL(ind.dolar_brl)}`;

  document.getElementById("indBandeira").innerHTML = `<span class="pill-flag ${bClass}">${bn}</span>`;
  document.getElementById("indBandeiraSub").textContent =
    `Ref. ${ind.bandeira_competencia || "—"} • Adicional +R$ ${(ind.bandeira_adicional_kwh || 0).toFixed(4).replace(".", ",")}/kWh`;

  document.getElementById("indDolar").textContent = BRL(ind.dolar_brl);
  const vd = ind.dolar_variacao_pct || 0;
  document.getElementById("indDolarSub").textContent = `Variação no dia: ${vd >= 0 ? "+" : ""}${PCT(vd)}`;

  document.getElementById("indIpca").textContent = PCT(ind.ipca_pct);
  document.getElementById("indSelicSub").textContent = `Selic ${PCT(ind.selic_pct)} • CDI ${PCT(ind.cdi_pct)}`;
  document.getElementById("mktStatus").textContent =
    `Atualizado em ${(ind.atualizado_em || "—").replace("T", " ")} (ANEEL, AwesomeAPI e BrasilAPI).`;
}

function nomeImpressoraAtual() {
  const imp = STATE.impressoras && STATE.impressoras[STATE.params.impressora];
  return imp ? imp.nome : "Personalizada";
}

function renderImpressoras() {
  const bar = document.getElementById("printersBar");
  bar.innerHTML = "";
  const lista = [
    { id: "anycubic_kobra_x", label: "Anycubic Kobra X (110 W)" },
    { id: "creality_ender_3", label: "Creality Ender 3 (125 W)" },
    { id: "personalizada", label: "Outra" },
  ];
  lista.forEach(item => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ch-btn" + (STATE.params.impressora === item.id ? " active" : "");
    btn.textContent = item.label;
    btn.onclick = () => selecionarImpressora(item.id);
    bar.appendChild(btn);
  });
}

function selecionarImpressora(id) {
  const imp = STATE.impressoras && STATE.impressoras[id];
  STATE.params.impressora = id;
  if (imp && id !== "personalizada") {
    STATE.params.potencia_watts = imp.potencia_watts;
    STATE.params.energia_auto = true;
    document.getElementById("potencia_watts").value = imp.potencia_watts;
    document.getElementById("energia_auto").checked = true;
    atualizarVisibilidadeAvancada();
  }
  renderImpressoras();
  recalcular();
}

function renderTabelaImpressoras(tarifaEfetiva) {
  const body = document.getElementById("impCompBody");
  if (!body || !STATE.impressoras) return;
  const ids = ["anycubic_kobra_x", "creality_ender_3"];
  const bn = (STATE.indicadores && STATE.indicadores.bandeira_nome) || "Verde";
  document.getElementById("impCompResumo").textContent =
    `Tarifa efetiva: R$ ${tarifaEfetiva.toFixed(3).replace(".", ",")}/kWh (Bandeira ANEEL: ${bn}).`;
  body.innerHTML = ids.map(id => {
    const imp = STATE.impressoras[id];
    if (!imp) return "";
    const kwhHora = imp.potencia_watts / 1000.0;
    const custo1h = kwhHora * tarifaEfetiva;
    const custo10h = custo1h * 10;
    const sel = STATE.params.impressora === id ? ' class="highlight"' : "";
    return `
      <tr${sel}>
        <td><strong>${imp.nome}</strong></td>
        <td>${imp.potencia_watts} W <span style="color:var(--muted); font-size:0.82rem;">(${kwhHora.toFixed(3).replace(".", ",")} kWh/h)</span></td>
        <td>${imp.pico_watts} W</td>
        <td style="font-weight:700;">${BRL(custo1h)}</td>
        <td style="font-weight:700; color:var(--accent);">${BRL(custo10h)}</td>
      </tr>
    `;
  }).join("");
}

function renderCanais() {
  const bar = document.getElementById("channelsBar");
  bar.innerHTML = "";
  CANAIS_SIMPLES.forEach(c => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ch-btn" + (STATE.params.preset === c.id ? " active" : "");
    btn.textContent = c.label;
    btn.onclick = () => selecionarCanal(c.id);
    bar.appendChild(btn);
  });
}

function selecionarCanal(id, irParaPrincipal = false) {
  const p = STATE.presets[id];
  if (!p) return;
  STATE.params.preset = id;
  STATE.params.modo_shopee_auto = !!p.modo_shopee_auto;
  STATE.params.shopee_cpf_alto_volume = !!p.shopee_cpf_alto_volume;
  STATE.params.modo_tiktok_auto = !!p.modo_tiktok_auto;
  STATE.params.tiktok_programa_frete = !!p.tiktok_programa_frete;
  STATE.params.tiktok_afiliado_pct = p.tiktok_afiliado_pct || 0;
  STATE.params.comissao_pct = p.comissao_pct;
  STATE.params.taxa_fixa = p.taxa_fixa;

  const descMap = {
    shopee_2026: "Shopee: taxas 2026 calculadas automaticamente conforme o preço da peça.",
    tiktok_shop_2026: "TikTok Shop: taxas 2026 (< R$ 50 ou ≥ R$ 50) + frete 6% calculados automaticamente.",
    ml_classico_2026: "Mercado Livre Clássico: ~12% + R$ 6,50 (você pode ajustar nos custos extras).",
    ml_premium_2026: "Mercado Livre Sem Juros (Premium): ~17% + R$ 6,50 (ajustável nos custos extras).",
    venda_direta: "Venda Direta (Pix/WhatsApp): sem comissão de marketplace.",
  };
  document.getElementById("channelDesc").textContent = descMap[id] || p.descricao;
  preencherCampos(STATE.params);
  renderCanais();
  if (irParaPrincipal) abrirAba("tabCalcular");
  recalcular();
}

const INPUT_IDS = [
  "nome_peca", "gramas", "preco_kg", "margem_desejada_pct", "lucro_desejado_reais",
  "quantidade", "embalagem", "imposto_pct", "depreciacao", "perdas", "outros",
  "comissao_pct", "taxa_fixa", "tiktok_afiliado_pct",
  "potencia_watts", "tempo_horas", "tarifa_base_kwh", "energia_manual"
];

function preencherCampos(params) {
  INPUT_IDS.forEach(id => {
    const el = document.getElementById(id);
    if (el && params[id] !== undefined) el.value = params[id];
  });
  document.getElementById("shopee_cpf_alto_volume").checked = !!params.shopee_cpf_alto_volume;
  document.getElementById("tiktok_programa_frete").checked = params.tiktok_programa_frete !== false;
  document.getElementById("energia_auto").checked = !!params.energia_auto;
  atualizarModoMeta(params.modo_alvo_preco || "margem", false);
  atualizarVisibilidadeAvancada();
}

function atualizarVisibilidadeAvancada() {
  const isShopee = !!STATE.params.modo_shopee_auto;
  const isTiktok = !!STATE.params.modo_tiktok_auto;
  document.getElementById("boxOpcoesShopee").style.display = isShopee ? "block" : "none";
  document.getElementById("boxOpcoesTiktok").style.display = isTiktok ? "block" : "none";
  document.getElementById("boxTaxasManuais").style.display = (!isShopee && !isTiktok) ? "block" : "none";

  const enAuto = document.getElementById("energia_auto").checked;
  document.getElementById("boxEnergiaAuto").style.display = enAuto ? "grid" : "none";
  document.getElementById("boxEnergiaManual").style.display = enAuto ? "none" : "block";
}

function atualizarModoMeta(modo, calcularAgora = true) {
  STATE.params.modo_alvo_preco = modo;
  const isMargem = modo === "margem";
  document.getElementById("btnModoMargem").classList.toggle("active", isMargem);
  document.getElementById("btnModoLucro").classList.toggle("active", !isMargem);
  document.getElementById("wrapMetaMargem").style.display = isMargem ? "block" : "none";
  document.getElementById("wrapMetaLucro").style.display = isMargem ? "none" : "block";
  if (calcularAgora) recalcular();
}

function lerParams() {
  const p = Object.assign({}, STATE.params);
  const num = (id, def = 0) => {
    const v = parseFloat(document.getElementById(id).value);
    return isFinite(v) && v >= 0 ? v : def;
  };
  p.nome_peca = document.getElementById("nome_peca").value.trim() || "Peça 3D";
  p.gramas = num("gramas");
  p.preco_kg = num("preco_kg");
  p.margem_desejada_pct = num("margem_desejada_pct", 30);
  p.lucro_desejado_reais = num("lucro_desejado_reais", 10);
  p.quantidade = Math.max(0, Math.round(num("quantidade", 50)));
  p.embalagem = num("embalagem");
  p.imposto_pct = num("imposto_pct");
  p.depreciacao = num("depreciacao");
  p.perdas = num("perdas");
  p.outros = num("outros");
  p.comissao_pct = num("comissao_pct");
  p.taxa_fixa = num("taxa_fixa");
  p.tiktok_afiliado_pct = num("tiktok_afiliado_pct");
  p.potencia_watts = num("potencia_watts");
  p.tempo_horas = num("tempo_horas");
  p.tarifa_base_kwh = num("tarifa_base_kwh");
  p.energia_manual = num("energia_manual");
  p.shopee_cpf_alto_volume = document.getElementById("shopee_cpf_alto_volume").checked;
  p.tiktok_programa_frete = document.getElementById("tiktok_programa_frete").checked;
  p.energia_auto = document.getElementById("energia_auto").checked;
  STATE.params = p;
  return p;
}

async function recalcular() {
  const params = lerParams();
  const resp = await fetch("/api/precificar_peso", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  const data = await resp.json();
  const hero = document.getElementById("priceHero");
  if (!resp.ok || !data.precificacao || !data.precificacao.atual.viavel) {
    hero.classList.add("error");
    document.getElementById("heroLabel").textContent = "Atenção";
    document.getElementById("heroPreco").textContent = "Meta inviável";
    document.getElementById("heroSub").textContent =
      (data.precificacao && data.precificacao.atual && data.precificacao.atual.motivo) || data.erro || "Diminua um pouco a margem ou os impostos.";
    return;
  }

  hero.classList.remove("error");
  const rel = data.precificacao;
  LAST_REL = rel;
  const at = rel.atual;
  const m = at.metricas_comercial || at.metricas;

  STATE.params.preco = at.preco_comercial;
  const simInput = document.getElementById("precoSimular");
  if (!simInput.dataset.touched) {
    simInput.value = at.preco_comercial.toFixed(2);
  }

  document.getElementById("heroLabel").textContent = `Preço sugerido para anunciar (${nomeCurtoCanal(params.preset)})`;
  document.getElementById("heroPreco").textContent = BRL(at.preco_comercial);
  document.getElementById("heroSub").textContent =
    `Mínimo exato para bater sua meta: ${BRL(at.preco_sugerido)}` +
    (m.faixa_marketplace_desc ? ` • ${m.faixa_marketplace_desc}` : "");

  document.getElementById("resLucro").textContent = `${BRL(m.lucro_unitario)} (${PCT(m.margem_pct)})`;
  document.getElementById("resCusto").textContent = BRL(m.custos);
  document.getElementById("resLucroMes").textContent = BRL(m.lucro_mensal);

  document.getElementById("detGramas").textContent = rel.gramas;
  document.getElementById("detFilamento").textContent = BRL(m.custo_filamento);
  document.getElementById("detLuzInfo").textContent = params.energia_auto
    ? `${nomeImpressoraAtual()} • ${params.potencia_watts}W • ${params.tempo_horas}h`
    : "valor fixo";
  document.getElementById("detEnergia").textContent = BRL(m.energia);

  const custoHora = (params.potencia_watts / 1000.0) * m.tarifa_efetiva_kwh;
  const impInfo = STATE.impressoras && STATE.impressoras[params.impressora];
  const picoTxt = impInfo && params.impressora !== "personalizada" ? ` • pico ${impInfo.pico_watts} W` : "";
  document.getElementById("printerDesc").textContent = params.energia_auto
    ? `${nomeImpressoraAtual()}: média ${params.potencia_watts} W (${BRL(custoHora)}/hora${picoTxt}) → nesta peça (${params.tempo_horas}h): ${BRL(m.energia)}`
    : `Energia configurada em valor manual: ${BRL(m.energia)} por peça.`;
  renderTabelaImpressoras(m.tarifa_efetiva_kwh);
  document.getElementById("detTaxaFixa").textContent = BRL(m.taxa_fixa);
  document.getElementById("detComPct").textContent = PCT(m.comissao_pct);
  document.getElementById("detComissao").textContent = BRL(m.valor_comissao);

  const showFrete = m.modo_tiktok_auto && m.valor_frete_tiktok > 0;
  document.getElementById("detRowFrete").style.display = showFrete ? "table-row" : "none";
  document.getElementById("detFrete").textContent = BRL(m.valor_frete_tiktok);

  const showAfil = m.modo_tiktok_auto && m.valor_afiliado > 0;
  document.getElementById("detRowAfiliado").style.display = showAfil ? "table-row" : "none";
  document.getElementById("detAfilPct").textContent = PCT(m.tiktok_afiliado_pct);
  document.getElementById("detAfiliado").textContent = BRL(m.valor_afiliado);

  document.getElementById("detImpPct").textContent = PCT(m.imposto_pct);
  document.getElementById("detImposto").textContent = BRL(m.valor_imposto);
  document.getElementById("detOutros").textContent = BRL(m.embalagem_e_demais - m.energia);
  document.getElementById("detEmpate").textContent = m.preco_equilibrio != null ? BRL(m.preco_equilibrio) : "—";

  const metaTxt = params.modo_alvo_preco === "margem"
    ? `margem de ${PCT(params.margem_desejada_pct)}`
    : `lucro de ${BRL(params.lucro_desejado_reais)} por peça`;
  document.getElementById("compResumo").textContent = `Para uma peça de ${rel.gramas} g buscando ${metaTxt}:`;

  document.getElementById("compBody").innerHTML = rel.comparativo.map(c => {
    const sel = c.preset_id === params.preset ? ' class="highlight"' : "";
    if (!c.viavel) {
      return `<tr${sel}><td><strong>${nomeCurtoCanal(c.preset_id)}</strong></td><td colspan="4" style="color:var(--red);">Inviável com a meta atual</td></tr>`;
    }
    return `
      <tr${sel}>
        <td><strong>${nomeCurtoCanal(c.preset_id)}</strong></td>
        <td style="color:var(--green); font-weight:800; font-size:1rem;">${BRL(c.preco_comercial)}</td>
        <td style="color:var(--muted);">${BRL(c.preco_sugerido)}</td>
        <td><strong>${BRL(c.lucro_unitario)}</strong> <span style="color:var(--muted); font-size:0.82rem;">(${PCT(c.margem_pct)})</span></td>
        <td><button type="button" class="btn-soft" onclick="selecionarCanal('${c.preset_id}', true)">Usar este site</button></td>
      </tr>
    `;
  }).join("");

  await simularPrecoManual();
}

async function simularPrecoManual() {
  const v = parseFloat(document.getElementById("precoSimular").value);
  const box = document.getElementById("simResultado");
  if (!isFinite(v) || v <= 0) {
    box.className = "sim-answer";
    box.textContent = "Digite um preço acima de R$ 0 para testar.";
    return;
  }
  const params = Object.assign({}, lerParams(), { preco: v });
  const resp = await fetch("/api/calcular", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  const data = await resp.json();
  if (!resp.ok) {
    box.className = "sim-answer loss";
    box.textContent = data.erro || "Erro ao simular.";
    return;
  }
  const r = data.resultado;
  const site = nomeCurtoCanal(params.preset);
  if (r.lucro_unitario >= 0) {
    box.className = "sim-answer ok";
    box.textContent = `Na ${site} por ${BRL(v)}: dá lucro de ${BRL(r.lucro_unitario)} por peça (${PCT(r.margem_pct)}).`;
  } else {
    box.className = "sim-answer loss";
    const minTxt = r.preco_equilibrio != null ? ` Para não perder dinheiro, cobre pelo menos ${BRL(r.preco_equilibrio)}.` : "";
    box.textContent = `Na ${site} por ${BRL(v)}: dá prejuízo de ${BRL(Math.abs(r.lucro_unitario))} por peça!${minTxt}`;
  }
}

function renderHistorico(rows) {
  const body = document.getElementById("histBody");
  if (!rows || !rows.length) {
    body.innerHTML = '<tr><td colspan="6" style="color:var(--muted);">Nenhum cálculo salvo ainda. Use o botão "Salvar cálculo" na primeira aba.</td></tr>';
    return;
  }
  body.innerHTML = rows.map(r => `
    <tr>
      <td>${(r.data_hora || "").slice(0, 16)}</td>
      <td><strong>${r.nome_peca || "Peça 3D"}</strong></td>
      <td>${nomeCurtoCanal(r.preset)}</td>
      <td>${BRL(parseFloat(r.preco))}</td>
      <td style="color:${parseFloat(r.lucro_unitario) >= 0 ? 'var(--green)' : 'var(--red)'}; font-weight:700;">${BRL(parseFloat(r.lucro_unitario))}</td>
      <td>${BRL(parseFloat(r.lucro_mensal))}</td>
    </tr>
  `).join("");
}

async function carregarEstado(forcar = false) {
  const resp = await fetch(forcar ? "/api/estado?refresh=1" : "/api/estado");
  STATE = await resp.json();
  if (!CANAIS_SIMPLES.some(c => c.id === STATE.params.preset)) {
    STATE.params.preset = "shopee_2026";
  }
  if (!STATE.impressoras || !STATE.impressoras[STATE.params.impressora]) {
    STATE.params.impressora = "anycubic_kobra_x";
  }
  renderIndicadores(STATE.indicadores);
  renderCanais();
  renderImpressoras();
  preencherCampos(STATE.params);
  renderHistorico(STATE.historico);
  await recalcular();
}

document.getElementById("btnModoMargem").onclick = () => atualizarModoMeta("margem", true);
document.getElementById("btnModoLucro").onclick = () => atualizarModoMeta("lucro_reais", true);

document.querySelectorAll("[data-margem]").forEach(btn => {
  btn.onclick = () => {
    document.getElementById("margem_desejada_pct").value = btn.dataset.margem;
    atualizarModoMeta("margem", true);
  };
});
document.querySelectorAll("[data-lucro]").forEach(btn => {
  btn.onclick = () => {
    document.getElementById("lucro_desejado_reais").value = btn.dataset.lucro;
    atualizarModoMeta("lucro_reais", true);
  };
});

document.getElementById("precoSimular").addEventListener("input", () => {
  document.getElementById("precoSimular").dataset.touched = "1";
  clearTimeout(timer);
  timer = setTimeout(simularPrecoManual, 80);
});

document.querySelectorAll("#tabCalcular input").forEach(el => {
  if (el.id === "nome_peca") return;
  const onEdit = () => {
    atualizarVisibilidadeAvancada();
    clearTimeout(timer);
    timer = setTimeout(recalcular, 80);
  };
  el.addEventListener("input", onEdit);
  el.addEventListener("change", onEdit);
});

document.getElementById("btnAtualizar").onclick = async () => {
  const b = document.getElementById("btnAtualizar");
  b.disabled = true;
  b.textContent = "Atualizando...";
  try {
    await carregarEstado(true);
    showToast("Valores do mercado atualizados!");
  } finally {
    b.disabled = false;
    b.textContent = "Atualizar valores de hoje";
  }
};

document.getElementById("btnSalvar").onclick = async () => {
  const params = lerParams();
  if (LAST_REL && LAST_REL.atual && LAST_REL.atual.viavel) {
    params.preco = LAST_REL.atual.preco_comercial;
  }
  const resp = await fetch("/api/salvar", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  const data = await resp.json();
  if (resp.ok) {
    renderHistorico(data.historico);
    showToast("Cálculo salvo no histórico!");
  } else {
    showToast(data.erro || "Não foi possível salvar.");
  }
};

window.selecionarCanal = selecionarCanal;
carregarEstado(false);
</script>
</body>
</html>
"""


def _porta_livre(preferida: int = 8765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", preferida))
            return preferida
        except OSError:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])


def criar_handler(indicadores_ref: dict):
    class CalculadoraHandler(BaseHTTPRequestHandler):
        def _send_json(self, payload: dict, status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html: str) -> None:
            raw = html.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def log_message(self, fmt: str, *args) -> None:
            pass  # Mantém o console limpo

        def do_GET(self) -> None:
            if self.path == "/" or self.path.startswith("/?"):
                self._send_html(HTML_PAGE)
                return
            if self.path.startswith("/api/estado"):
                forcar = "refresh=1" in self.path
                if forcar or not indicadores_ref:
                    indicadores_ref.clear()
                    indicadores_ref.update(buscar_indicadores_atuais(forcar=forcar))
                self._send_json({
                    "indicadores": indicadores_ref,
                    "presets": PRESETS_MARKETPLACE,
                    "impressoras": PRESETS_IMPRESSORA,
                    "params": carregar_config_atual(),
                    "historico": ler_historico(),
                })
                return
            self._send_json({"erro": "Rota não encontrada"}, status=404)

        def do_POST(self) -> None:
            try:
                body = self._read_json()
                if self.path == "/api/calcular":
                    res = calcular_metricas(body, indicadores_ref)
                    self._send_json({"resultado": res})
                    return
                if self.path == "/api/precificar_peso":
                    rel = calcular_preco_por_peso(body, indicadores_ref)
                    self._send_json({"precificacao": rel})
                    return
                if self.path == "/api/salvar":
                    res = calcular_metricas(body, indicadores_ref)
                    salvar_config_atual(body)
                    registrar_historico(body, res, indicadores_ref)
                    self._send_json({"ok": True, "resultado": res, "historico": ler_historico()})
                    return
                self._send_json({"erro": "Rota não encontrada"}, status=404)
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                self._send_json({"erro": str(exc)}, status=400)

    return CalculadoraHandler


def iniciar_servidor_web(porta: int | None = None, abrir_navegador: bool = True) -> None:
    porta_final = porta if porta is not None else _porta_livre(8765)
    ind = buscar_indicadores_atuais(forcar=False)
    server = ThreadingHTTPServer(("127.0.0.1", porta_final), criar_handler(ind))
    url = f"http://127.0.0.1:{porta_final}"
    print(f"\n=== CALCULADORA 3D PRO (INTERFACE WEB) ===")
    print(f"Servidor local rodando em: {url}")
    print("Pressione Ctrl+C para encerrar.\n")
    if abrir_navegador:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor encerrado.")
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Calculadora de Lucro para Impressão 3D (v2.0)")
    parser.add_argument("--web", action="store_true", help="Abre a interface web local no navegador.")
    parser.add_argument("--cli", action="store_true", help="Força o modo terminal (CLI).")
    parser.add_argument("--porta", type=int, default=None, help="Porta do servidor web (padrão: 8765).")
    parser.add_argument("--no-browser", action="store_true", help="Não abre o navegador automaticamente no modo --web.")
    parser.add_argument("--atualizar", action="store_true", help="Força atualização online dos indicadores antes de rodar.")
    args = parser.parse_args(argv)

    usar_web = args.web or (getattr(sys, "frozen", False) and not args.cli)
    if usar_web:
        iniciar_servidor_web(porta=args.porta, abrir_navegador=not args.no_browser)
    else:
        calcular_cli(forcar_online=args.atualizar)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyboardInterrupt, EOFError) as erro:
        msg = str(erro).strip() or "Entrada encerrada pelo usuário."
        print(f"\nCálculo interrompido: {msg}")
