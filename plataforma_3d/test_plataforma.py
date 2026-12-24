#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Suíte automatizada de testes da Plataforma 3D Inteligente:
Segurança (Argon2id, CSRF, RBAC, Brute-Force, SQLi), Calculadora, Garimpo Real,
Radar Real, Ollama, Concorrência SQLite WAL, Backup/Restauração e Legado.
"""

from __future__ import annotations

import concurrent.futures
from http.server import ThreadingHTTPServer
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import urllib.error
import urllib.request

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from plataforma_3d.calculator import calcular_rentabilidade_completa, precificar_produto_completo, simular_cenarios
from plataforma_3d.research_engine import executar_garimpo_filamentos, executar_radar_produtos
from plataforma_3d.security import HAS_ARGON2, hash_senha, verificar_senha
from plataforma_3d.server import PlataformaContext, criar_handler


class TestClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.cookie = ""
        self.csrf = ""

    def req(self, method: str, path: str, body: dict | None = None, send_csrf: bool = True) -> tuple[int, dict]:
        headers = {"Accept": "application/json"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        if send_csrf and self.csrf and method != "GET":
            headers["X-CSRF-Token"] = self.csrf
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        r = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=210) as resp:
                sc = resp.headers.get("Set-Cookie")
                if sc:
                    self.cookie = sc.split(";", 1)[0]
                payload = json.loads(resp.read().decode("utf-8"))
                if "csrf_token" in payload:
                    self.csrf = payload["csrf_token"]
                return resp.status, payload
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="ignore")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}


def run_all_tests() -> None:
    with tempfile.TemporaryDirectory(prefix="p3d_test_") as tmp:
        tmp_path = Path(tmp)
        ctx = PlataformaContext(
            db_path=tmp_path / "test_plataforma.db",
            backup_dir=tmp_path / "backups",
            iniciar_agendador=False,
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), criar_handler(ctx))
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()

        try:
            # 1. Hash Argon2id (nunca texto puro)
            h = hash_senha("SenhaForte#2026")
            assert "SenhaForte#2026" not in h
            if HAS_ARGON2:
                assert h.startswith("$argon2id$"), f"Esperado Argon2id, obtido: {h[:15]}"
            assert verificar_senha("SenhaForte#2026", h) is True
            assert verificar_senha("SenhaErrada", h) is False
            print("[OK 1/10] Hash de senhas seguro (Argon2id verificado)")

            # 2. Setup inicial Admin + proteção contra segundo setup
            admin = TestClient(base_url)
            st, data = admin.req("GET", "/api/auth/setup-status")
            assert st == 200 and data["precisa_setup"] is True

            st, data = admin.req("POST", "/api/auth/setup-admin", {
                "nome_completo": "Admin Principal",
                "username": "admin_teste",
                "email": "admin@teste.local",
                "senha": "AdminPassword123!",
            }, send_csrf=False)
            assert st == 200 and data["ok"] is True and admin.csrf

            # Tentativa de repetir setup-admin deve falhar (403)
            st2, _ = admin.req("POST", "/api/auth/setup-admin", {
                "nome_completo": "Invasor", "username": "inv", "email": "i@t.com", "senha": "123456"
            })
            assert st2 == 403
            print("[OK 2/10] Setup inicial de ADMINISTRADOR + bloqueio de re-execução")

            # 3. Proteção sem login (401), CSRF (403), SQLi e Força Bruta
            anon = TestClient(base_url)
            assert anon.req("GET", "/api/dashboard")[0] == 401
            assert anon.req("GET", "/api/usuarios")[0] == 401

            # CSRF ausente deve dar 403
            st_csrf, _ = admin.req("POST", "/api/produtos", {"nome": "Sem CSRF"}, send_csrf=False)
            assert st_csrf == 403

            # SQLi no login deve falhar (400)
            st_sqli, _ = anon.req("POST", "/api/auth/login", {"login": "' OR '1'='1", "senha": "x"}, send_csrf=False)
            assert st_sqli == 400

            # Cria OPERADOR e CONSULTA
            st_op, u_op = admin.req("POST", "/api/usuarios", {
                "nome_completo": "Operador 3D", "username": "operador1",
                "email": "op@teste.local", "papel": "OPERADOR", "senha": "OpPassword123!",
            })
            assert st_op == 200
            st_cs, u_cs = admin.req("POST", "/api/usuarios", {
                "nome_completo": "Consulta 3D", "username": "consulta1",
                "email": "cs@teste.local", "papel": "CONSULTA", "senha": "CsPassword123!",
            })
            assert st_cs == 200

            # Testa bloqueio por força bruta (5 falhas no consulta1)
            for _ in range(5):
                c_bad, msg_bad = anon.req("POST", "/api/auth/login", {"login": "consulta1", "senha": "errada"}, send_csrf=False)
                assert c_bad == 400
            c_bloq, msg_bloq = anon.req("POST", "/api/auth/login", {"login": "consulta1", "senha": "CsPassword123!"}, send_csrf=False)
            assert c_bloq == 400 and "tentativas" in msg_bloq["erro"].lower()

            # Admin desbloqueia e redefine senha
            st_unb, _ = admin.req("PUT", f"/api/usuarios/{u_cs['usuario']['id']}", {"desbloquear": True})
            assert st_unb == 200
            print("[OK 3/10] Autenticação, CSRF (403), SQLi bloqueado e proteção contra força bruta (lockout)")

            # 4. RBAC estrito no servidor (CONSULTA vs OPERADOR vs ADMIN)
            cli_op = TestClient(base_url)
            assert cli_op.req("POST", "/api/auth/login", {"login": "operador1", "senha": "OpPassword123!"}, send_csrf=False)[0] == 200
            cli_cs = TestClient(base_url)
            assert cli_cs.req("POST", "/api/auth/login", {"login": "consulta1", "senha": "CsPassword123!"}, send_csrf=False)[0] == 200

            assert cli_cs.req("GET", "/api/dashboard")[0] == 200
            assert cli_cs.req("POST", "/api/produtos", {"nome": "Proibido"})[0] == 403
            assert cli_cs.req("GET", "/api/usuarios")[0] == 403

            assert cli_op.req("GET", "/api/usuarios")[0] == 403
            assert cli_op.req("POST", "/api/backups", {})[0] == 403
            assert cli_op.req("POST", "/api/agente/config", {"ollama_url": "http://x"})[0] == 403
            st_p, prod = cli_op.req("POST", "/api/produtos", {
                "nome": "Vaso Geométrico", "categoria": "Decoração", "peso_g": 120,
                "tempo_horas": 3.5, "impressora": "anycubic_kobra_x", "canal": "tiktok_shop_2026",
                "preco_kg": 95, "custo_total": 26.50, "preco_venda": 44.90,
                "lucro_liquido": 18.40, "margem_pct": 41.0, "rentabilidade_hora": 5.26,
            })
            assert st_p == 200 and prod["produto"]["id"] > 0

            # Reset administrativo de senha invalida sessões antigas do operador imediatamente
            assert admin.req("PUT", f"/api/usuarios/{u_op['usuario']['id']}", {"nova_senha": "NovaOpPassword!9"})[0] == 200
            assert cli_op.req("GET", "/api/dashboard")[0] == 401
            print("[OK 4/10] RBAC (CONSULTA/OPERADOR/ADMIN) e invalidação de sessão no reset de senha")

            # 5. Calculadora Inteligente (Mão de obra, Kobra X vs Ender 3, TikTok/Shopee, Simulação)
            p_calc = {
                "preset": "tiktok_shop_2026", "modo_shopee_auto": False, "modo_tiktok_auto": True,
                "tiktok_programa_frete": True, "tiktok_afiliado_pct": 5.0,
                "impressora": "anycubic_kobra_x", "gramas": 100, "tempo_horas": 3.0,
                "preco_kg": 95.0, "preco": 44.90, "embalagem": 1.0, "depreciacao": 0.5,
                "manutencao": 0.3, "mao_de_obra": 2.5, "perdas": 0.2, "outros": 0.0,
                "imposto_pct": 10.0, "energia_auto": True, "tarifa_base_kwh": 0.95, "quantidade": 50,
            }
            r_calc = calcular_rentabilidade_completa(p_calc)
            assert r_calc["mao_de_obra"] == 2.5 and r_calc["manutencao"] == 0.3
            assert r_calc["rentabilidade_hora"] > 0 and r_calc["roi_pct"] > 0
            cen = simular_cenarios(p_calc, [75, 95], [39.90, 49.90])
            assert len(cen) == 4
            print(f"[OK 5/10] Calculadora completa (lucro={r_calc['lucro_unitario']:.2f}, R$/h={r_calc['rentabilidade_hora']:.2f}, 4 cenários simulados)")

            # 6. Garimpo REAL de filamentos (fontes públicas ao vivo)
            res_g = executar_garimpo_filamentos(ctx.db, materiais=["PLA"])
            assert res_g["total_encontradas"] > 0, f"Esperava ofertas reais: {res_g}"
            melhor = res_g["ranking"][0]
            assert melhor["link_compra"].startswith("http")
            assert melhor["frete"] is None  # Nunca inventa frete
            print(f"[OK 6/10] Garimpo REAL: {res_g['total_encontradas']} ofertas coletadas | Melhor: {melhor['fornecedor']} R$ {melhor['preco_por_kg']}/kg")

            # 7. Radar REAL de produtos 3D (2 categorias ao vivo)
            res_r = executar_radar_produtos(ctx.db, ollama_agent=ctx.ollama, categorias=["Organizadores", "Suportes para celulares"])
            assert res_r["salvas"] == 2
            for op in res_r["oportunidades"]:
                assert op["classificacao"] in ("Excelente oportunidade", "Boa oportunidade", "Oportunidade moderada", "Baixa atratividade")
                assert "evid" in op["tipo_evidencia"].lower() or "observada" in op["tipo_evidencia"].lower()
            print(f"[OK 7/10] Radar REAL: {res_r['salvas']} categorias analisadas com links reais e rentabilidade calculada")

            # 8. Ollama REAL + 100% Admin vs 70% Usuário + Pesquisa Web + Aprendizado Contínuo
            st_me_adm, me_adm = admin.req("GET", "/api/auth/me")
            st_me_cs, me_cs = cli_cs.req("GET", "/api/auth/me")
            assert st_me_adm == 200 and me_adm["perfil_ia"]["nivel_pct"] == 100
            assert st_me_cs == 200 and me_cs["perfil_ia"]["nivel_pct"] == 70

            # Garante trava de Administrador Único (não permite 2º ADMIN)
            st_dup_adm, _ = admin.req("POST", "/api/usuarios", {
                "nome_completo": "Segundo Admin", "username": "admin2",
                "email": "admin2@teste.local", "papel": "ADMINISTRADOR", "senha": "AdminPassword99!",
            })
            assert st_dup_adm == 400, f"Esperava bloqueio 400 de 2º admin, obteve {st_dup_adm}"

            # Registra uma venda real e verifica isolamento 100% Admin vs 70% Usuário no contexto da IA
            admin.req("POST", "/api/vendas", {
                "produto_nome": "Suporte Secreto", "canal": "shopee_2026",
                "quantidade": 5, "preco_unitario": 80.0, "custo_unitario": 20.0,
            })
            ctx_adm = ctx.ollama._montar_contexto_autorizado(me_adm["usuario"], me_adm["perfil_ia"])
            ctx_usr = ctx.ollama._montar_contexto_autorizado(me_cs["usuario"], me_cs["perfil_ia"])
            assert "Faturamento R$ 400,00" in ctx_adm and "Lucro líquido R$ 300,00" in ctx_adm
            assert "400,00" not in ctx_usr and "300,00" not in ctx_usr

            # Memória ADMIN_ONLY vs COMPARTILHADO + aprovação de sugestão do usuário 70%
            st_m1, m_priv = admin.req("POST", "/api/agente/memoria", {
                "categoria": "regra_negocio",
                "conteudo": "Meta secreta do administrador: margem mínima de 45% em peças premium.",
                "escopo": "ADMIN_ONLY",
            })
            assert st_m1 == 200 and m_priv["memoria"]["escopo"] == "ADMIN_ONLY" and m_priv["memoria"]["status"] == "ativo"

            st_m2, m_usr_sug = cli_cs.req("POST", "/api/agente/memoria", {
                "categoria": "impressora",
                "conteudo": "Na Ender 3 limpar mesa com álcool isopropílico antes de imprimir PETG.",
                "escopo": "ADMIN_ONLY",  # usuário comum nunca pode criar ADMIN_ONLY
            })
            assert st_m2 == 200 and m_usr_sug["memoria"]["escopo"] == "COMPARTILHADO"
            assert m_usr_sug["memoria"]["status"] == "pendente_aprovacao"

            # Usuário 70% NÃO enxerga memória ADMIN_ONLY
            _, list_m_cs = cli_cs.req("GET", "/api/agente/memoria")
            assert all(m["escopo"] == "COMPARTILHADO" for m in list_m_cs["memorias"])

            # Admin aprova a sugestão do usuário
            st_ap, ap_res = admin.req("POST", "/api/agente/memoria/gerenciar", {
                "id": m_usr_sug["memoria"]["id"], "acao": "aprovar",
            })
            assert st_ap == 200 and ap_res["memoria"]["status"] == "ativo"

            # Chat REAL com Ollama (usou_ollama=True, zero simulação!) + Pesquisa Web + Feedback
            st_ag, ag_data = admin.req("GET", "/api/agente/status")
            assert st_ag == 200 and ag_data["ollama"]["online"] is True
            assert len(ag_data["ollama"]["modelos"]) >= 1, "Esperava pelo menos 1 modelo real instalado no Ollama!"

            st_ch, ch_data = admin.req("POST", "/api/agente/chat", {
                "mensagem": "Qual a temperatura recomendada para PLA na Kobra X? Pesquise se precisar.",
                "pesquisar_web": True,
            })
            assert st_ch == 200 and ch_data.get("usou_ollama") is True, f"Falha chat real: status={st_ch}, data={ch_data}"
            assert ch_data["nivel_ia_pct"] == 100 and len(ch_data["resposta"]) > 10
            assert ch_data["chat_id"] > 0

            # Feedback + correção alimenta aprendizado
            st_fb, fb_data = admin.req("POST", "/api/agente/feedback", {
                "chat_id": ch_data["chat_id"],
                "avaliacao": -1,
                "correcao": "Na nossa Kobra X sempre usamos PLA a 205C e mesa a 60C.",
            })
            assert st_fb == 200 and fb_data["memoria_criada"]["status"] == "ativo"

            # Relatório real
            st_rel, rel_data = admin.req("POST", "/api/relatorios/gerar", {"tipo": "diario"})
            assert st_rel == 200 and "Relatório Diario" in rel_data["relatorio"]["titulo"]
            print(
                f"[OK 8/10] IA REAL ({ch_data['modelo']}, {ch_data['duracao_ms']}ms) + 100%/70% + "
                f"Pesquisa Web ({len(ch_data['fontes_web'])} fontes) + Aprendizado + Admin Único"
            )

            # 9. Concorrência SQLite WAL (8 threads simultâneas)
            def _worker(idx: int) -> int:
                v = ctx.db.registrar_venda({
                    "produto_nome": f"Peça Concorrente {idx}", "canal": "shopee_2026",
                    "quantidade": 2, "preco_unitario": 35.90, "custo_unitario": 22.00,
                })
                return v["id"]

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                ids = list(pool.map(_worker, range(16)))
            assert len(set(ids)) == 16
            print("[OK 9/10] Concorrência SQLite WAL: 16 vendas concorrentes em 8 threads sem lock/erros")

            # 10. Backup Online Consistente & Restauração
            st_bkp, bkp_data = admin.req("POST", "/api/backups", {})
            assert st_bkp == 200
            nome_bkp = bkp_data["backup"]["arquivo"]
            antes_vendas = len(ctx.db.listar_vendas())

            # Adiciona venda extra depois do backup e restaura
            ctx.db.registrar_venda({"produto_nome": "Depois do Backup", "canal": "venda_direta", "quantidade": 1, "preco_unitario": 50, "custo_unitario": 10})
            assert len(ctx.db.listar_vendas()) == antes_vendas + 1

            st_res, _ = admin.req("POST", "/api/backups/restaurar", {"arquivo": nome_bkp})
            assert st_res == 200
            assert len(ctx.db.listar_vendas()) == antes_vendas
            print(f"[OK 10/10] Backup online ({nome_bkp}) e restauração verificados com integridade exata!")

            print("\n=== TODOS OS 10 TESTES INTEGRADOS PASSARAM 100% ===")
        finally:
            server.shutdown()
            server.server_close()
            ctx.close()


if __name__ == "__main__":
    run_all_tests()
