# -*- coding: utf-8 -*-
"""
Agente Local de Inteligência Artificial integrado ao Ollama.
- Endereço e modelo totalmente configuráveis (sem hardcode).
- Limite de concorrência (Semaphore(1)) para respeitar CPU/RAM do servidor.
- Isolamento de segurança: sem acesso ao terminal, arquivos pessoais ou ações
  críticas automáticas — recomendações exigem aprovação do ADMINISTRADOR.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any
import urllib.error
import urllib.request

from .calculator import moeda, percentual_br
from .database import Database
from .security import tem_permissao


class OllamaAgent:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._infer_lock = threading.Semaphore(1)
        self._pull_lock = threading.Lock()
        self.pull_status: dict[str, Any] = {
            "em_andamento": False,
            "modelo": "",
            "status": "ocioso",
            "progresso_pct": 0,
            "erro": "",
        }

    def get_config(self) -> dict[str, Any]:
        url = str(self.db.get_config("ollama_url", "http://127.0.0.1:11434") or "http://127.0.0.1:11434").rstrip("/")
        return {
            "url": url,
            "modelo": str(self.db.get_config("ollama_modelo", "") or "").strip(),
            "temperatura": float(self.db.get_config("ollama_temperatura", 0.3) or 0.3),
            "max_tokens": int(self.db.get_config("ollama_max_tokens", 900) or 900),
            "timeout_seg": int(self.db.get_config("ollama_timeout_seg", 90) or 90),
        }

    def _request_json(self, url: str, payload: dict | None = None, timeout: float = 8.0) -> dict:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"User-Agent": "Plataforma3D-OllamaAgent/3.0"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def verificar_status(self, url_override: str | None = None) -> dict[str, Any]:
        cfg = self.get_config()
        base_url = (url_override or cfg["url"]).rstrip("/")
        t0 = time.monotonic()
        try:
            tags = self._request_json(f"{base_url}/api/tags", timeout=4.0)
            versao = ""
            try:
                v = self._request_json(f"{base_url}/api/version", timeout=3.0)
                versao = str(v.get("version", ""))
            except Exception:
                pass
            modelos = []
            for m in tags.get("models", []):
                det = m.get("details") or {}
                modelos.append({
                    "name": m.get("name", ""),
                    "size_gb": round(float(m.get("size", 0)) / (1024 ** 3), 2),
                    "family": det.get("family", ""),
                    "parameter_size": det.get("parameter_size", ""),
                    "quantization": det.get("quantization_level", ""),
                })
            lat_ms = int((time.monotonic() - t0) * 1000)

            # Se houver modelos instalados mas nenhum selecionado ainda, sugere o primeiro (sem alterar silenciosamente sem log)
            modelo_cfg = cfg["modelo"]
            nomes = [m["name"] for m in modelos]
            modelo_valido = bool(modelo_cfg and modelo_cfg in nomes)
            return {
                "online": True,
                "url": base_url,
                "versao": versao,
                "modelos": modelos,
                "modelo_configurado": modelo_cfg,
                "modelo_valido": modelo_valido,
                "latencia_ms": lat_ms,
                "erro": "" if modelos else "Ollama online, mas nenhum modelo está baixado ainda.",
                "pull_status": dict(self.pull_status),
            }
        except Exception as exc:
            return {
                "online": False,
                "url": base_url,
                "versao": "",
                "modelos": [],
                "modelo_configurado": cfg["modelo"],
                "modelo_valido": False,
                "latencia_ms": int((time.monotonic() - t0) * 1000),
                "erro": f"Não foi possível conectar ao Ollama em {base_url}: {exc}",
                "pull_status": dict(self.pull_status),
            }

    def testar_comunicacao(self, url_override: str | None = None, modelo_override: str | None = None) -> dict[str, Any]:
        st = self.verificar_status(url_override=url_override)
        if not st["online"]:
            self.db.criar_notificacao(
                "sistema", "alta", "Falha de comunicação com o Ollama",
                st["erro"], "#agente"
            )
            return {"ok": False, "status": st, "erro": st["erro"]}

        modelo = (modelo_override or st["modelo_configurado"] or "").strip()
        if not modelo:
            if st["modelos"]:
                modelo = st["modelos"][0]["name"]
            else:
                return {
                    "ok": False,
                    "status": st,
                    "erro": "Ollama está ativo, mas não há modelos instalados. Baixe um modelo (ex.: llama3.2:3b ou qwen2.5:3b) na Central do Agente IA ou via 'ollama pull llama3.2:3b'.",
                }

        t0 = time.monotonic()
        try:
            resp = self.gerar_chat(
                system_prompt="Você é o assistente local da Plataforma 3D. Responda em português em 1 frase curta.",
                user_prompt="Confirme que a comunicação local com o Ollama está funcionando.",
                url_override=st["url"],
                modelo_override=modelo,
                max_tokens=80,
            )
            ms = int((time.monotonic() - t0) * 1000)
            self.db.registrar_atividade_agente(
                "teste_ollama", "concluida", f"Teste OK com modelo {modelo} ({ms} ms)",
                detalhes=resp[:300], modelo_ia=modelo, duracao_ms=ms
            )
            return {"ok": True, "modelo": modelo, "latencia_ms": ms, "resposta": resp, "status": st}
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            self.db.registrar_atividade_agente(
                "teste_ollama", "erro", f"Falha no teste com {modelo}: {exc}",
                modelo_ia=modelo, duracao_ms=ms
            )
            return {"ok": False, "modelo": modelo, "erro": str(exc), "status": st}

    def iniciar_download_modelo(self, nome_modelo: str, admin_username: str) -> dict[str, Any]:
        modelo = str(nome_modelo or "").strip()
        if not modelo or len(modelo) > 80 or any(c in modelo for c in " ;&|<>`$()"):
            raise ValueError("Nome de modelo inválido. Exemplo: llama3.2:3b ou qwen2.5:3b")
        cfg = self.get_config()
        with self._pull_lock:
            if self.pull_status["em_andamento"]:
                raise ValueError(f"Já existe um download em andamento: {self.pull_status['modelo']}.")
            self.pull_status = {
                "em_andamento": True,
                "modelo": modelo,
                "status": "iniciando download...",
                "progresso_pct": 0,
                "erro": "",
            }

        def _worker() -> None:
            try:
                req = urllib.request.Request(
                    f"{cfg['url']}/api/pull",
                    data=json.dumps({"name": modelo, "stream": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "User-Agent": "Plataforma3D-OllamaAgent/3.0"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=600) as resp:
                    for raw_line in resp:
                        line = raw_line.decode("utf-8", errors="ignore").strip()
                        if not line:
                            continue
                        try:
                            ev = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        st_txt = str(ev.get("status", ""))
                        tot = float(ev.get("total") or 0)
                        comp = float(ev.get("completed") or 0)
                        pct = int(min(100, (comp / tot) * 100)) if tot > 0 else self.pull_status["progresso_pct"]
                        with self._pull_lock:
                            self.pull_status["status"] = st_txt
                            self.pull_status["progresso_pct"] = pct
                self.db.set_config("ollama_modelo", modelo, admin_username)
                self.db.registrar_atividade_agente(
                    "download_modelo", "concluida", f"Modelo {modelo} baixado e ativado no Ollama.",
                    modelo_ia=modelo
                )
                self.db.criar_notificacao(
                    "sistema", "media", f"Modelo {modelo} pronto no Ollama",
                    "O download foi concluído e o modelo já está selecionado na Central do Agente IA.",
                    "#agente",
                )
                with self._pull_lock:
                    self.pull_status.update({"em_andamento": False, "status": "concluido", "progresso_pct": 100})
            except Exception as exc:
                with self._pull_lock:
                    self.pull_status.update({"em_andamento": False, "status": "erro", "erro": str(exc)})
                self.db.registrar_atividade_agente(
                    "download_modelo", "erro", f"Erro ao baixar modelo {modelo}: {exc}", modelo_ia=modelo
                )

        threading.Thread(target=_worker, daemon=True, name="ollama-pull").start()
        return dict(self.pull_status)

    def gerar_chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        historico: list[dict] | None = None,
        url_override: str | None = None,
        modelo_override: str | None = None,
        max_tokens: int | None = None,
    ) -> str:
        cfg = self.get_config()
        base_url = (url_override or cfg["url"]).rstrip("/")
        modelo = (modelo_override or cfg["modelo"] or "").strip()
        if not modelo:
            st = self.verificar_status(base_url)
            if st["online"] and st["modelos"]:
                modelo = st["modelos"][0]["name"]
            else:
                raise RuntimeError("Nenhum modelo configurado ou instalado no Ollama local.")

        messages = [{"role": "system", "content": system_prompt}]
        if historico:
            for h in historico[-8:]:
                role = "assistant" if h.get("papel") == "assistant" else "user"
                messages.append({"role": role, "content": str(h.get("mensagem", ""))[:1200]})
        messages.append({"role": "user", "content": user_prompt})

        payload = {
            "model": modelo,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": cfg["temperatura"],
                "num_predict": max_tokens or cfg["max_tokens"],
            },
        }
        adquirido = self._infer_lock.acquire(timeout=30)
        if not adquirido:
            raise RuntimeError("O agente Ollama está ocupado processando outra tarefa. Tente novamente em instantes.")
        try:
            data = self._request_json(f"{base_url}/api/chat", payload=payload, timeout=float(cfg["timeout_seg"]))
            msg = (data.get("message") or {}).get("content", "").strip()
            if not msg:
                raise RuntimeError("Ollama retornou resposta vazia.")
            return msg
        finally:
            self._infer_lock.release()

    def _montar_contexto_autorizado(self, usuario: dict) -> str:
        """Monta resumo estritamente com dados aos quais o usuário tem permissão."""
        papel = usuario["papel"]
        dash = self.db.resumo_dashboard(usuario["id"])
        k = dash["kpis"]
        linhas = [
            f"Usuário atual: {usuario['nome_completo']} (perfil: {papel}).",
            f"KPIs reais: Faturamento {moeda(k['faturamento'])}, Lucro líquido {moeda(k['lucro_liquido'])}, "
            f"Custo de produção {moeda(k['custo_producao'])}, Margem média {percentual_br(k['margem_media_pct'])}, "
            f"Vendas registradas: {k['total_vendas']} ({k['total_unidades']} unidades), Produtos cadastrados: {k['total_produtos']}.",
        ]
        if tem_permissao(papel, "produtos.ver") and dash["top_produtos"]:
            prods = "; ".join(
                f"{p['nome']} ({p['canal']}: venda {moeda(p['preco_venda'])}, custo {moeda(p['custo_total'])}, lucro {moeda(p['lucro_liquido'])}, margem {percentual_br(p['margem_pct'])})"
                for p in dash["top_produtos"][:5]
            )
            linhas.append(f"Principais produtos: {prods}.")
        if tem_permissao(papel, "garimpo.ver") and dash["top_filamentos"]:
            fils = "; ".join(
                f"{f['tipo_material']} {f['marca']} {moeda(f['preco_por_kg'])}/kg em {f['fornecedor']}"
                for f in dash["top_filamentos"][:5]
            )
            linhas.append(f"Menores preços de filamento pesquisados: {fils}.")
        if tem_permissao(papel, "radar.ver") and dash["oportunidades"]:
            ops = "; ".join(
                f"{o['nome']} ({o['categoria']}, {o['classificacao']}, preço sugerido {moeda(o['preco_sugerido'])}, margem {percentual_br(o['margem_estimada'])})"
                for o in dash["oportunidades"][:5]
            )
            linhas.append(f"Oportunidades recentes no Radar 3D: {ops}.")
        if tem_permissao(papel, "agente.configurar"):
            linhas.append(
                f"Alertas não lidos: {k['notificacoes_nao_lidas']}, Recomendações pendentes de aprovação: {k['recomendacoes_pendentes']}."
            )
        return "\n".join(linhas)

    def chat_usuario(self, usuario: dict, pergunta: str) -> dict[str, Any]:
        texto = str(pergunta or "").strip()
        if not texto:
            raise ValueError("Digite uma pergunta para o agente.")
        self.db.salvar_mensagem_chat(usuario["id"], "user", texto)

        contexto = self._montar_contexto_autorizado(usuario)
        historico = self.db.listar_chat(usuario["id"], limite=10)
        st = self.verificar_status()
        modelo = st["modelo_configurado"] or (st["modelos"][0]["name"] if st["modelos"] else "")

        system_prompt = (
            "Você é o Agente IA local de uma plataforma de gestão de impressão 3D no Brasil.\n"
            "Regras obrigatórias:\n"
            "1. Responda sempre em português claro, objetivo e prático.\n"
            "2. Use APENAS os dados reais fornecidos no contexto abaixo. Nunca invente preços, vendas ou links.\n"
            "3. Diferencie claramente dados observados no sistema de sugestões/estimativas.\n"
            "4. Você NÃO pode alterar preços, comprar itens ou executar comandos no computador sem aprovação do administrador.\n\n"
            f"DADOS REAIS AUTORIZADOS:\n{contexto}"
        )

        t0 = time.monotonic()
        usou_ollama = False
        if st["online"] and modelo:
            try:
                resposta = self.gerar_chat(system_prompt, texto, historico=historico[:-1], modelo_override=modelo)
                usou_ollama = True
            except Exception as exc:
                resposta = (
                    f"[Ollama indisponível no momento: {exc}]\n\n"
                    f"Resumo direto dos seus dados atuais:\n{contexto}\n\n"
                    "Verifique a conexão e o modelo selecionado em Central do Agente IA."
                )
        else:
            motivo = st["erro"] or "Nenhum modelo instalado no Ollama local."
            resposta = (
                f"O agente Ollama local ainda não está pronto para gerar respostas ({motivo}).\n\n"
                "Como ativar em 1 passo:\n"
                "- Se você é ADMINISTRADOR, abra a aba 'Central do Agente IA' e baixe um modelo leve (ex.: llama3.2:3b ou qwen2.5:3b).\n\n"
                f"Enquanto isso, aqui está o panorama real do seu sistema agora:\n{contexto}"
            )

        ms = int((time.monotonic() - t0) * 1000)
        self.db.salvar_mensagem_chat(usuario["id"], "assistant", resposta, modelo if usou_ollama else "fallback_dados")
        self.db.registrar_atividade_agente(
            "chat_usuario",
            "concluida" if usou_ollama else "aviso",
            f"Atendimento ao usuário {usuario['username']}",
            detalhes=f"Pergunta: {texto[:160]}",
            modelo_ia=modelo if usou_ollama else "sem_modelo",
            duracao_ms=ms,
        )
        return {
            "resposta": resposta,
            "usou_ollama": usou_ollama,
            "modelo": modelo if usou_ollama else "",
            "duracao_ms": ms,
        }

    def analisar_operacao_e_gerar_relatorio(self, tipo: str = "diario", gerado_por: str = "agente_ia") -> dict[str, Any]:
        """
        Monitora produtos, vendas, margens, dados incompletos, filamentos e erros do sistema,
        gera recomendações pendentes de aprovação e salva um relatório completo.
        """
        t0 = time.monotonic()
        produtos = self.db.listar_produtos(limite=200)
        vendas = self.db.listar_vendas(limite=200)
        filamentos = self.db.listar_filamentos(limite=30)
        radar = self.db.listar_radar(limite=20)
        margem_min = float(self.db.get_config("margem_minima_alerta_pct", 20.0) or 20.0)

        alertas_margem = []
        incompletos = []
        for p in produtos:
            if p["preco_venda"] > 0 and p["margem_pct"] < margem_min:
                alertas_margem.append(p)
            if p["peso_g"] <= 0 or p["tempo_horas"] <= 0:
                incompletos.append(p)

        # Registra recomendações pendentes para margens baixas (NUNCA altera preço sozinho!)
        for p in alertas_margem[:5]:
            rec = (
                f"Produto '{p['nome']}' está com margem de {percentual_br(p['margem_pct'])} "
                f"(abaixo da meta mínima de {percentual_br(margem_min)}). "
                f"Considere revisar preço de venda ({moeda(p['preco_venda'])}) ou reduzir custo ({moeda(p['custo_total'])})."
            )
            self.db.registrar_atividade_agente(
                "analise_rentabilidade", "alerta",
                f"Margem baixa detectada em '{p['nome']}' ({percentual_br(p['margem_pct'])})",
                recomendacao=rec, requer_aprovacao=True,
            )
            self.db.criar_notificacao(
                "rentabilidade", "alta",
                f"Margem baixa: {p['nome']}",
                rec, "#produtos",
            )

        if incompletos:
            nomes = ", ".join(p["nome"] for p in incompletos[:4])
            self.db.criar_notificacao(
                "sistema", "baixa",
                f"{len(incompletos)} produto(s) com dados incompletos",
                f"Complete peso (g) e tempo (h) para melhorar a precisão de custos em: {nomes}.",
                "#produtos",
            )

        receita_total = sum(float(v["receita_total"]) for v in vendas)
        lucro_total = sum(float(v["lucro_total"]) for v in vendas)
        margem_geral = (lucro_total / receita_total * 100.0) if receita_total > 0 else 0.0
        melhor_fil = filamentos[0] if filamentos else None

        linhas_md = [
            f"# Relatório {tipo.capitalize()} — Plataforma 3D",
            "",
            "## 1. Indicadores Financeiros Observados",
            f"- **Produtos ativos cadastrados:** {len(produtos)}",
            f"- **Vendas registradas:** {len(vendas)}",
            f"- **Faturamento acumulado:** {moeda(receita_total)}",
            f"- **Lucro líquido acumulado:** {moeda(lucro_total)} ({percentual_br(margem_geral)})",
            f"- **Produtos abaixo da margem mínima ({percentual_br(margem_min)}):** {len(alertas_margem)}",
            f"- **Produtos com cadastro incompleto (peso/tempo):** {len(incompletos)}",
            "",
            "## 2. Oportunidades de Filamentos Pesquisadas",
        ]
        if melhor_fil and melhor_fil.get("preco_por_kg"):
            linhas_md.append(
                f"- **Menor preço encontrado:** {melhor_fil['tipo_material']} {melhor_fil['marca']} — "
                f"{moeda(melhor_fil['preco_por_kg'])}/kg em {melhor_fil['fornecedor']} ({melhor_fil['link_compra']})"
            )
        else:
            linhas_md.append("- Nenhuma pesquisa de filamento registrada ainda. Execute o Garimpo Inteligente.")

        linhas_md.append("")
        linhas_md.append("## 3. Radar de Produtos 3D")
        if radar:
            for r in radar[:5]:
                linhas_md.append(
                    f"- **{r['nome']}** ({r['categoria']}) — {r['classificacao']} | "
                    f"Preço sugerido: {moeda(r['preco_sugerido'])} | Margem estimada: {percentual_br(r['margem_estimada'])}"
                )
        else:
            linhas_md.append("- Nenhuma varredura do Radar executada ainda.")

        # Se Ollama estiver disponível com modelo, acrescenta comentário estratégico rotulado
        st = self.verificar_status()
        modelo = st["modelo_configurado"] or (st["modelos"][0]["name"] if st["modelos"] else "")
        modelo_usado = ""
        if st["online"] and modelo:
            try:
                analise_ia = self.gerar_chat(
                    system_prompt="Você é um consultor de negócios para impressão 3D. Com base apenas no relatório abaixo, dê 3 recomendações práticas curtas em português.",
                    user_prompt="\n".join(linhas_md),
                    modelo_override=modelo,
                    max_tokens=400,
                )
                linhas_md.extend(["", f"## 4. Análise e Recomendações do Agente IA ({modelo})", analise_ia])
                modelo_usado = modelo
            except Exception as exc:
                linhas_md.extend(["", "## 4. Análise IA (Ollama)", f"_Ollama não respondeu durante o relatório: {exc}_"])
        else:
            linhas_md.extend([
                "", "## 4. Análise IA (Ollama)",
                "_Relatório gerado com dados reais do banco. Conecte/baixe um modelo no Ollama na Central do Agente IA para enriquecer com parecer de IA._",
            ])

        conteudo = "\n".join(linhas_md)
        titulo = f"Relatório {tipo.capitalize()} de Gestão 3D"
        resumo = (
            f"{len(produtos)} produtos, {len(vendas)} vendas ({moeda(receita_total)}), "
            f"{len(alertas_margem)} alerta(s) de margem baixa."
        )
        rel = self.db.salvar_relatorio(tipo, titulo, resumo, conteudo, gerado_por, modelo_usado)
        ms = int((time.monotonic() - t0) * 1000)
        self.db.registrar_atividade_agente(
            f"relatorio_{tipo}", "concluida", f"{titulo} gerado: {resumo}",
            modelo_ia=modelo_usado or "deterministico", duracao_ms=ms,
        )
        self.db.criar_notificacao(
            "relatorio", "media", f"Novo {titulo}", resumo, "#agente"
        )
        return rel
