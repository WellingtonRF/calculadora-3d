# -*- coding: utf-8 -*-
"""
Módulos de Pesquisa Real:
1) GARIMPO INTELIGENTE DE FILAMENTOS (3D Lab API, 3D Fila API, Bing RSS público).
2) RADAR DE PRODUTOS VENCEDORES (Bing RSS + Google Trends BR + Calculadora real + Ollama opcional).

REGRAS ESTRITAS:
- Nunca inventa preços, frete ou disponibilidade.
- Quando uma fonte não fornece frete ou preço, registra explicitamente None / "Não disponível".
- Separa claramente evidências observadas de estimativas técnicas / IA.
"""

from __future__ import annotations

import concurrent.futures
from datetime import datetime
import html
import json
import re
import time
from typing import Any
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from .calculator import buscar_indicadores_atuais, calcular_rentabilidade_completa, precificar_produto_completo
from .database import Database

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Plataforma3D-Research/3.0"

MATERIAIS_PADRAO = ["PLA", "PLA+", "PETG", "ABS", "TPU"]

CATEGORIAS_RADAR: dict[str, dict[str, Any]] = {
    "Organizadores": {
        "query": 'organizador "impressao 3d" OR "impresso em 3d" comprar',
        "peso_g": 110.0, "tempo_h": 3.2, "dificuldade": "Fácil",
        "ideia_base": "Organizador modular de mesa / gaveta / cabos",
    },
    "Suportes para celulares": {
        "query": 'suporte celular "impressao 3d" OR "impresso em 3d" comprar',
        "peso_g": 45.0, "tempo_h": 1.5, "dificuldade": "Fácil",
        "ideia_base": "Suporte articulado ou ergonômico para smartphone",
    },
    "Acessórios para escritório": {
        "query": 'acessorio escritorio suporte fone headset "impressao 3d" comprar',
        "peso_g": 95.0, "tempo_h": 2.8, "dificuldade": "Fácil",
        "ideia_base": "Suporte para headset, notebook ou canetas de mesa",
    },
    "Decoração": {
        "query": 'vaso decorativo "impressao 3d" OR "impresso em 3d" comprar',
        "peso_g": 130.0, "tempo_h": 4.0, "dificuldade": "Média",
        "ideia_base": "Vaso geométrico / luminária / escultura decorativa",
    },
    "Utilidades domésticas": {
        "query": 'utilidade domestica porta esponja suporte "impressao 3d" comprar',
        "peso_g": 65.0, "tempo_h": 2.0, "dificuldade": "Fácil",
        "ideia_base": "Suporte de cozinha, porta-cápsulas ou organizador de pia",
    },
    "Peças personalizadas": {
        "query": 'chaveiro placa nome personalizado "impressao 3d" comprar',
        "peso_g": 25.0, "tempo_h": 0.9, "dificuldade": "Média",
        "ideia_base": "Placa com nome/QR Code Pix ou chaveiro personalizado",
    },
    "Acessórios para automóveis": {
        "query": 'acessorio carro suporte "impressao 3d" OR "impresso em 3d" comprar',
        "peso_g": 70.0, "tempo_h": 2.2, "dificuldade": "Média",
        "ideia_base": "Suporte interno automotivo em PETG/ABS (resistente ao calor)",
    },
    "Produtos para pets": {
        "query": 'pet comedouro plaquinha "impressao 3d" OR "impresso em 3d" comprar',
        "peso_g": 85.0, "tempo_h": 2.5, "dificuldade": "Fácil",
        "ideia_base": "Porta-saquinho higiênico, tag personalizada ou suporte de pote pet",
    },
    "Itens de organização": {
        "query": 'suporte controle videogame parede "impressao 3d" comprar',
        "peso_g": 75.0, "tempo_h": 2.3, "dificuldade": "Fácil",
        "ideia_base": "Suporte de parede para controles, ferramentas ou controles remotos",
    },
    "Produtos personalizados para presentes": {
        "query": 'presente personalizado litofania "impressao 3d" comprar',
        "peso_g": 90.0, "tempo_h": 3.5, "dificuldade": "Alta",
        "ideia_base": "Luminária litofania com foto ou porta-retrato 3D personalizado",
    },
}

_PRECO_BR_RE = re.compile(r"R\$\s*([0-9]{1,3}(?:\.[0-9]{3})*,[0-9]{2}|[0-9]+,[0-9]{2})")
_PESO_KG_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*kg\b", re.IGNORECASE)
_PESO_G_RE = re.compile(r"\b(\d{2,4})\s*g(?:ramas?)?\b", re.IGNORECASE)


def _http_get(url: str, timeout: float = 8.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "pt-BR,pt;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _extrair_peso_g(texto: str, atributos: list[dict] | None = None) -> tuple[float, bool]:
    """
    Extrai o peso em gramas do título ou atributos.
    Retorna (peso_g, tem_variacao_multipla_com_1kg).
    """
    if atributos:
        pesos_encontrados = []
        for a in atributos:
            nome_a = str(a.get("name", "")).lower()
            if "peso" in nome_a or "carretel" in nome_a:
                for t in a.get("terms", []):
                    tn = str(t.get("name", ""))
                    m_kg = _PESO_KG_RE.search(tn)
                    m_g = _PESO_G_RE.search(tn)
                    if m_kg:
                        pesos_encontrados.append(float(m_kg.group(1).replace(",", ".")) * 1000.0)
                    elif m_g:
                        pesos_encontrados.append(float(m_g.group(1)))
        if pesos_encontrados:
            if len(set(pesos_encontrados)) > 1 and 1000.0 in pesos_encontrados:
                return 1000.0, True
            if 1000.0 in pesos_encontrados:
                return 1000.0, False
            return max(pesos_encontrados), False

    m_kg = _PESO_KG_RE.search(texto)
    if m_kg:
        return float(m_kg.group(1).replace(",", ".")) * 1000.0, False
    m_g = _PESO_G_RE.search(texto)
    if m_g:
        val = float(m_g.group(1))
        if 50 <= val <= 5000:
            return val, False
    return 1000.0, False


def _detectar_marca(titulo: str, fornecedor_padrao: str) -> str:
    t = titulo.lower()
    marcas = [
        ("voolt3d", "Voolt3D"), ("voolt", "Voolt3D"), ("3d lab", "3D Lab"), ("3dlab", "3D Lab"),
        ("3d fila", "3D Fila"), ("3dfila", "3D Fila"), ("creality", "Creality"),
        ("gtmax", "GTMax3D"), ("esun", "eSUN"), ("sunlu", "SUNLU"), ("bambu", "Bambu Lab"),
        ("anycubic", "Anycubic"), ("3d prime", "3D Prime"), ("national", "National 3D"),
        ("slim", "Slim 3D"), ("f3d", "F3D"), ("cliever", "Cliever"), ("elegoo", "Elegoo"),
    ]
    for chave, nome in marcas:
        if chave in t:
            return nome
    return fornecedor_padrao


def _buscar_woocommerce_store(fornecedor: str, base_url: str, material: str, preco_ref_kg: float) -> list[dict]:
    """Consulta oficial via WooCommerce Store API pública (JSON real)."""
    termo = urllib.parse.quote(f"filamento {material}")
    url = f"{base_url}/wp-json/wc/store/v1/products?search={termo}&orderby=price&order=asc&per_page=15"
    raw = _http_get(url, timeout=8.0)
    items = json.loads(raw)
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ofertas: list[dict] = []

    mat_upper = material.upper()
    for it in items:
        if not it.get("is_in_stock", False):
            continue
        nome = html.unescape(str(it.get("name", ""))).strip()
        nome_u = nome.upper()
        # Garante correspondência real do material e filtra acessórios que não são filamento
        if "FILAMENTO" not in nome_u:
            continue
        if mat_upper == "PLA+":
            if "PLA+" not in nome_u and "PLA PLUS" not in nome_u and "PLA PREMIUM" not in nome_u and "PLA PRO" not in nome_u:
                continue
        elif mat_upper == "PLA":
            if "PLA" not in nome_u:
                continue
        elif mat_upper not in nome_u:
            continue

        prices = it.get("prices") or {}
        minor = int(prices.get("currency_minor_unit") or 2)
        divisor = 10 ** minor
        price_range = prices.get("price_range") or {}
        preco_base = int(prices.get("price") or 0) / divisor
        preco_max = int(price_range.get("max_amount") or 0) / divisor if price_range.get("max_amount") else 0.0

        peso_g, multi_com_1kg = _extrair_peso_g(nome, it.get("attributes"))
        if multi_com_1kg and preco_max > preco_base and preco_base < 40.0:
            # Produto variável com amostra (ex.: 75g por R$ 5 e rolo 1kg no max_amount)
            preco_final = preco_max
            peso_final_g = 1000.0
        else:
            preco_final = preco_base
            peso_final_g = peso_g

        if preco_final <= 10.0:
            continue
        preco_kg = round(preco_final / (peso_final_g / 1000.0), 2)
        # Filtra distorções óbvias de packs de múltiplos rolos sem indicação no título
        if preco_kg < 30.0 or preco_kg > 600.0:
            continue

        economia = round(preco_ref_kg - preco_kg, 2)
        ofertas.append({
            "tipo_material": mat_upper,
            "nome_produto": nome[:160],
            "marca": _detectar_marca(nome, fornecedor),
            "peso_g": peso_final_g,
            "preco_anunciado": round(preco_final, 2),
            "preco_por_kg": preco_kg,
            "frete": None,  # Frete depende do CEP no checkout (não inventar)
            "preco_total": round(preco_final, 2),
            "fornecedor": fornecedor,
            "link_compra": str(it.get("permalink", base_url)),
            "disponibilidade": "Em estoque (confirmado na API da loja)",
            "fonte": f"API pública {fornecedor}",
            "economia_estimada": economia,
            "preco_referencia_kg": preco_ref_kg,
            "consultado_em": agora,
        })
    return ofertas


def _buscar_bing_rss(query: str, limite: int = 8) -> list[dict]:
    """Consulta o feed RSS público do Bing Search (resultados reais da web)."""
    url = f"https://www.bing.com/search?q={urllib.parse.quote(query)}&format=rss&cc=BR&setlang=pt-BR"
    xml_txt = _http_get(url, timeout=8.0)
    root = ET.fromstring(xml_txt)
    resultados = []
    for item in root.findall(".//item")[:limite]:
        titulo = html.unescape((item.findtext("title") or "").strip())
        link = (item.findtext("link") or "").strip()
        desc = html.unescape((item.findtext("description") or "").strip())
        if titulo and link:
            resultados.append({"titulo": titulo, "link": link, "descricao": desc})
    return resultados


def _buscar_filamentos_bing(material: str, preco_ref_kg: float) -> list[dict]:
    """Busca ofertas adicionais em outros fornecedores brasileiros via Bing RSS público."""
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    itens = _buscar_bing_rss(f'filamento "{material}" 1kg "R$" comprar brasil', limite=8)
    ofertas: list[dict] = []
    dominios_vistos: set[str] = set()
    for it in itens:
        texto_full = f"{it['titulo']} {it['descricao']}"
        dom = urllib.parse.urlparse(it["link"]).netloc.replace("www.", "")
        if not dom or dom in ("3dlab.com.br", "3dfila.com.br"):
            continue
        if dom in dominios_vistos:
            continue
        dominios_vistos.add(dom)

        precos = []
        for m in _PRECO_BR_RE.findall(texto_full):
            try:
                v = float(m.replace(".", "").replace(",", "."))
                if 40.0 <= v <= 450.0:
                    precos.append(v)
            except ValueError:
                pass

        peso_g, _ = _extrair_peso_g(texto_full)
        preco_an = min(precos) if precos else None
        preco_kg = round(preco_an / (peso_g / 1000.0), 2) if preco_an is not None else None
        economia = round(preco_ref_kg - preco_kg, 2) if preco_kg is not None else None
        ofertas.append({
            "tipo_material": material.upper(),
            "nome_produto": it["titulo"][:160],
            "marca": _detectar_marca(texto_full, dom),
            "peso_g": peso_g,
            "preco_anunciado": preco_an,
            "preco_por_kg": preco_kg,
            "frete": None,
            "preco_total": preco_an,
            "fornecedor": dom,
            "link_compra": it["link"],
            "disponibilidade": "Preço observado na busca (confirmar no site)" if preco_an else "Preço não disponível no snippet — consultar no link",
            "fonte": "Busca pública (Bing RSS)",
            "economia_estimada": economia,
            "preco_referencia_kg": preco_ref_kg,
            "consultado_em": agora,
        })
    return ofertas


def executar_garimpo_filamentos(
    db: Database,
    materiais: list[str] | None = None,
    usuario_id: int | None = None,
) -> dict[str, Any]:
    """Executa o Garimpo Inteligente de Filamentos com fontes reais e grava ranking no SQLite."""
    t0 = time.monotonic()
    lista_mat = [m.strip().upper() for m in (materiais or ["PLA", "PETG", "ABS", "TPU"]) if m.strip()]
    todas_ofertas: list[dict] = []
    erros_fontes: list[str] = []

    def _ref_por_material(mat: str) -> float:
        mapa = {
            "PLA": float(db.get_config("preco_ref_pla_kg", 95.0) or 95.0),
            "PLA+": float(db.get_config("preco_ref_pla_kg", 95.0) or 95.0) + 10.0,
            "PETG": float(db.get_config("preco_ref_petg_kg", 105.0) or 105.0),
            "ABS": float(db.get_config("preco_ref_abs_kg", 100.0) or 100.0),
            "TPU": float(db.get_config("preco_ref_tpu_kg", 135.0) or 135.0),
        }
        return mapa.get(mat.upper(), 100.0)

    tarefas = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for mat in lista_mat:
            ref_kg = _ref_por_material(mat)
            tarefas.append((f"3D Lab ({mat})", pool.submit(_buscar_woocommerce_store, "3D Lab", "https://3dlab.com.br", mat, ref_kg)))
            tarefas.append((f"3D Fila ({mat})", pool.submit(_buscar_woocommerce_store, "3D Fila", "https://3dfila.com.br", mat, ref_kg)))
            tarefas.append((f"Web RSS ({mat})", pool.submit(_buscar_filamentos_bing, mat, ref_kg)))

        for nome_t, fut in tarefas:
            try:
                res = fut.result()
                todas_ofertas.extend(res)
            except Exception as exc:
                erros_fontes.append(f"{nome_t}: {exc}")

    # Remove duplicatas pelo link e ordena por menor preço/kg
    vistos: set[str] = set()
    unicas: list[dict] = []
    for o in todas_ofertas:
        chave = f"{o['tipo_material']}|{o['link_compra']}"
        if chave not in vistos:
            vistos.add(chave)
            unicas.append(o)

    unicas.sort(key=lambda x: (1 if x["preco_por_kg"] is None else 0, x["preco_por_kg"] or 999999.0))
    salvos = db.salvar_pesquisa_filamentos(unicas[:60], usuario_id=usuario_id) if unicas else 0

    # Atualiza status dos fornecedores
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db._write_lock, db.connect() as conn:
        for forn in ("3D Lab", "3D Fila"):
            qtd_f = sum(1 for o in unicas if o["fornecedor"] == forn)
            conn.execute(
                "UPDATE fornecedores SET ultima_consulta = ?, status_consulta = ? WHERE nome = ?",
                (agora, f"ok ({qtd_f} ofertas)" if qtd_f > 0 else "sem_retorno", forn),
            )

    # Notifica oportunidades abaixo do preço de referência
    boas = [o for o in unicas if o.get("economia_estimada") is not None and o["economia_estimada"] >= 8.0]
    if boas:
        melhor = boas[0]
        db.criar_notificacao(
            "filamento", "alta",
            f"Filamento barato encontrado: {melhor['tipo_material']} a R$ {melhor['preco_por_kg']:.2f}/kg",
            f"{melhor['nome_produto']} em {melhor['fornecedor']} — economia estimada de R$ {melhor['economia_estimada']:.2f}/kg frente à sua referência.",
            "#garimpo",
        )

    ms = int((time.monotonic() - t0) * 1000)
    resumo = f"Garimpo ({', '.join(lista_mat)}): {salvos} oferta(s) reais registradas, {len(boas)} abaixo da referência."
    db.registrar_atividade_agente(
        "garimpo_filamentos",
        "concluida" if salvos > 0 else "aviso",
        resumo,
        detalhes="; ".join(erros_fontes[:5]) if erros_fontes else "Todas as fontes responderam.",
        duracao_ms=ms,
    )
    return {
        "total_encontradas": len(unicas),
        "salvas": salvos,
        "abaixo_referencia": len(boas),
        "ranking": unicas[:30],
        "erros_fontes": erros_fontes,
        "duracao_ms": ms,
    }


def _buscar_trends_brasil() -> list[str]:
    try:
        xml_txt = _http_get("https://trends.google.com/trending/rss?geo=BR", timeout=6.0)
        root = ET.fromstring(xml_txt)
        return [
            html.unescape((it.findtext("title") or "").strip())
            for it in root.findall(".//item")[:15]
            if it.findtext("title")
        ]
    except Exception:
        return []


def executar_radar_produtos(
    db: Database,
    ollama_agent=None,
    categorias: list[str] | None = None,
    usuario_id: int | None = None,
) -> dict[str, Any]:
    """
    Executa o Radar de Produtos Vencedores combinando:
    - Sinais reais de mercado (Bing RSS no Brasil + Google Trends BR)
    - Cálculo financeiro real (Shopee/TikTok 2026 + impressora do usuário + energia + mão de obra)
    - Enriquecimento opcional pelo Ollama (claramente separado das evidências observadas).
    """
    t0 = time.monotonic()
    selecionadas = [c for c in (categorias or list(CATEGORIAS_RADAR.keys())[:4]) if c in CATEGORIAS_RADAR]
    if not selecionadas:
        selecionadas = list(CATEGORIAS_RADAR.keys())[:4]

    ind = buscar_indicadores_atuais(forcar=False)
    trends_br = _buscar_trends_brasil()
    cfgs = db.get_all_configs()
    preco_kg_pla = float(cfgs.get("preco_ref_pla_kg", 95.0))
    tarifa_kwh = float(cfgs.get("tarifa_base_kwh", 0.95))
    imposto_pct = float(cfgs.get("imposto_padrao_pct", 10.0))
    embalagem = float(cfgs.get("embalagem_padrao", 1.0))
    depreciacao = float(cfgs.get("depreciacao_padrao", 0.5))
    manutencao = float(cfgs.get("manutencao_padrao", 0.3))
    perdas = float(cfgs.get("perdas_padrao", 0.2))
    mao_obra_h = float(cfgs.get("mao_de_obra_hora", 15.0))

    oportunidades: list[dict] = []
    erros: list[str] = []

    for cat in selecionadas:
        perfil = CATEGORIAS_RADAR[cat]
        try:
            resultados_web = _buscar_bing_rss(perfil["query"], limite=6)
        except Exception as exc:
            resultados_web = []
            erros.append(f"{cat}: {exc}")

        precos_obs: list[float] = []
        links_fontes: list[dict] = []
        for r in resultados_web:
            links_fontes.append({"titulo": r["titulo"][:100], "url": r["link"]})
            for m in _PRECO_BR_RE.findall(f"{r['titulo']} {r['descricao']}"):
                try:
                    v = float(m.replace(".", "").replace(",", "."))
                    if 12.0 <= v <= 600.0:
                        precos_obs.append(v)
                except ValueError:
                    pass

        faixa_min = round(min(precos_obs), 2) if precos_obs else None
        faixa_max = round(max(precos_obs), 2) if precos_obs else None
        qtd_ev = len(resultados_web)

        # Cálculo financeiro REAL com as regras 2026 (Shopee padrão)
        params_calc = {
            "preset": "shopee_2026",
            "modo_shopee_auto": True,
            "modo_tiktok_auto": False,
            "impressora": "anycubic_kobra_x",
            "gramas": perfil["peso_g"],
            "tempo_horas": perfil["tempo_h"],
            "preco_kg": preco_kg_pla,
            "embalagem": embalagem,
            "depreciacao": depreciacao,
            "manutencao": manutencao,
            "mao_de_obra": round(mao_obra_h * 0.15, 2),  # ~9 min de pós-processamento/embalagem
            "perdas": perdas,
            "outros": 0.0,
            "imposto_pct": imposto_pct,
            "energia_auto": True,
            "tarifa_base_kwh": tarifa_kwh,
            "quantidade": 40,
            "modo_alvo_preco": "margem",
            "margem_desejada_pct": 30.0,
        }
        prec = precificar_produto_completo(params_calc, ind)
        preco_sug = prec["atual"]["preco_comercial"] if prec["atual"]["viavel"] else 39.90
        # Se houver preços reais observados maiores que o mínimo sugerido, usa referência realista
        preco_analise = preco_sug
        if faixa_min and faixa_max:
            mediana_obs = round((faixa_min + faixa_max) / 2.0, 2)
            if mediana_obs >= preco_sug * 0.9:
                preco_analise = mediana_obs

        met = calcular_rentabilidade_completa({**params_calc, "preco": preco_analise}, ind)
        custo_fab = round(met["custo_filamento"] + met["embalagem_e_demais"], 2)
        taxas_mkt = met["taxas_marketplace_total"]
        lucro_est = round(met["lucro_unitario"], 2)
        margem_est = round(met["margem_pct"] or 0.0, 1)

        if qtd_ev >= 4 and margem_est >= 32.0 and lucro_est >= 12.0:
            classif = "Excelente oportunidade"
        elif qtd_ev >= 2 and margem_est >= 25.0 and lucro_est >= 8.0:
            classif = "Boa oportunidade"
        elif margem_est >= 15.0:
            classif = "Oportunidade moderada"
        else:
            classif = "Baixa atratividade"

        indicios = (
            f"{qtd_ev} anúncios/fontes públicas localizadas no Brasil para '{cat}'"
            + (f"; faixa de preço observada nos anúncios: R$ {faixa_min:.2f} a R$ {faixa_max:.2f}." if faixa_min else "; faixa de preço não informada nos snippets (ver links).")
        )
        concorrencia = (
            "Alta presença de anúncios observada" if qtd_ev >= 5
            else ("Presença moderada observada" if qtd_ev >= 2 else "Poucos resultados públicos indexados nesta consulta")
        )
        descricao = f"{perfil['ideia_base']} — estimativa técnica para impressão em Anycubic Kobra X (PLA a R$ {preco_kg_pla:.2f}/kg)."
        tipo_evidencia = "Pesquisa pública observada + Estimativa técnica de custos"

        # Se Ollama estiver ativo com modelo, pede descrição/validação qualitativa rotulada
        if ollama_agent is not None:
            st = ollama_agent.verificar_status()
            modelo = st["modelo_configurado"] or (st["modelos"][0]["name"] if st["modelos"] else "")
            if st["online"] and modelo:
                try:
                    titulos = "; ".join(r["titulo"] for r in resultados_web[:4]) or "sem títulos"
                    comentario = ollama_agent.gerar_chat(
                        system_prompt="Responda em 1 frase curta em português diferenciando fatos de estimativa, sem inventar vendas.",
                        user_prompt=(
                            f"Categoria 3D: {cat}. Ideia: {perfil['ideia_base']}. Anúncios encontrados: {titulos}. "
                            f"Custo fabricação R$ {custo_fab:.2f}, preço sugerido R$ {preco_analise:.2f}, margem {margem_est:.1f}%. "
                            "Dê uma dica objetiva de diferenciação."
                        ),
                        modelo_override=modelo,
                        max_tokens=110,
                    )
                    descricao = f"{perfil['ideia_base']}. [Estimativa IA {modelo}]: {comentario}"
                    tipo_evidencia = f"Pesquisa pública observada + Estimativa IA ({modelo})"
                except Exception:
                    pass

        oportunidades.append({
            "nome": perfil["ideia_base"],
            "categoria": cat,
            "descricao": descricao,
            "imagem_url": "",
            "indicios_procura": indicios,
            "concorrencia": concorrencia,
            "faixa_preco_min": faixa_min,
            "faixa_preco_max": faixa_max,
            "peso_estimado_g": perfil["peso_g"],
            "tempo_estimado_h": perfil["tempo_h"],
            "custo_fabricacao": custo_fab,
            "taxas_marketplace": taxas_mkt,
            "lucro_estimado": lucro_est,
            "margem_estimada": margem_est,
            "dificuldade": perfil["dificuldade"],
            "preco_sugerido": preco_analise,
            "classificacao": classif,
            "tipo_evidencia": tipo_evidencia,
            "links_fontes": links_fontes,
        })

    salvos = db.salvar_oportunidades_radar(oportunidades, usuario_id=usuario_id) if oportunidades else 0
    excelentes = [o for o in oportunidades if o["classificacao"] in ("Excelente oportunidade", "Boa oportunidade")]
    if excelentes:
        top = excelentes[0]
        db.criar_notificacao(
            "radar", "media",
            f"Oportunidade 3D detectada: {top['categoria']}",
            f"{top['nome']} ({top['classificacao']}) — preço sugerido R$ {top['preco_sugerido']:.2f}, margem estimada {top['margem_estimada']:.1f}%.",
            "#radar",
        )

    ms = int((time.monotonic() - t0) * 1000)
    db.registrar_atividade_agente(
        "radar_produtos", "concluida",
        f"Radar analisou {len(selecionadas)} categoria(s): {len(excelentes)} oportunidade(s) de destaque.",
        detalhes=f"Trends BR coletados: {', '.join(trends_br[:5])}" if trends_br else "; ".join(erros),
        duracao_ms=ms,
    )
    return {
        "analisadas": len(selecionadas),
        "salvas": salvos,
        "oportunidades": oportunidades,
        "trends_brasil": trends_br[:8],
        "erros": erros,
        "duracao_ms": ms,
    }
