# -*- coding: utf-8 -*-
"""
Gerenciador de Automações e Agendamentos em Segundo Plano.
- Respeita intervalos configuráveis pelo administrador.
- Evita execuções simultâneas duplicadas (locks por tarefa).
- Monitora saúde do Ollama, indicadores, filamentos, radar, relatórios e backups.
"""

from __future__ import annotations

from datetime import datetime
import threading
from typing import Any

from .calculator import buscar_indicadores_atuais
from .database import Database
from .ollama_agent import OllamaAgent
from .research_engine import executar_garimpo_filamentos, executar_radar_produtos


class AutomationManager:
    def __init__(self, db: Database, ollama: OllamaAgent) -> None:
        self.db = db
        self.ollama = ollama
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running_tasks: set[str] = set()
        self._lock = threading.Lock()
        self.indicadores_cache: dict[str, Any] = buscar_indicadores_atuais(forcar=False)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="plataforma3d-scheduler")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)

    def _loop(self) -> None:
        # Espera 10s após o boot antes do primeiro ciclo para não disputar recursos
        if self._stop_event.wait(10):
            return
        while not self._stop_event.is_set():
            try:
                agora = datetime.now()
                for aut in self.db.listar_automacoes():
                    if not aut["ativa"]:
                        continue
                    chave = aut["chave_tarefa"]
                    ultima = aut.get("ultima_execucao")
                    intervalo_min = int(aut.get("intervalo_minutos") or 1440)
                    deve_rodar = False
                    if not ultima:
                        # No primeiro boot só dispara saúde do Ollama e indicadores; pesquisas pesadas rodam após intervalo ou clique
                        deve_rodar = chave in ("saude_ollama", "atualizar_indicadores")
                    else:
                        try:
                            dt_ult = datetime.strptime(ultima, "%Y-%m-%d %H:%M:%S")
                            if (agora - dt_ult).total_seconds() >= intervalo_min * 60:
                                deve_rodar = True
                        except ValueError:
                            deve_rodar = False
                    if deve_rodar:
                        self.executar_tarefa(chave, origem="agendador")
            except Exception:
                pass
            self._stop_event.wait(60)

    def executar_tarefa(self, chave_tarefa: str, origem: str = "manual") -> dict[str, Any]:
        with self._lock:
            if chave_tarefa in self._running_tasks:
                return {"ok": False, "status": "ja_em_execucao", "resumo": "Tarefa já está em andamento."}
            self._running_tasks.add(chave_tarefa)

        try:
            if chave_tarefa == "saude_ollama":
                st = self.ollama.verificar_status()
                if not st["online"]:
                    self.db.criar_notificacao(
                        "sistema", "alta", "Ollama offline ou inacessível",
                        st["erro"], "#agente",
                    )
                    resumo = f"Ollama offline ({st['url']})"
                    status = "alerta"
                elif not st["modelos"]:
                    resumo = f"Ollama online v{st['versao']} (nenhum modelo baixado)"
                    status = "aviso"
                else:
                    resumo = f"Ollama online v{st['versao']} ({len(st['modelos'])} modelo(s), {st['latencia_ms']} ms)"
                    status = "ok"
                self.db.registrar_execucao_automacao(chave_tarefa, status, resumo)
                return {"ok": st["online"], "status": status, "resumo": resumo, "dados": st}

            if chave_tarefa == "atualizar_indicadores":
                self.indicadores_cache = buscar_indicadores_atuais(forcar=True)
                resumo = (
                    f"Dólar R$ {self.indicadores_cache['dolar_brl']:.2f} | "
                    f"Bandeira {self.indicadores_cache['bandeira_nome']} | IPCA {self.indicadores_cache['ipca_pct']}%"
                )
                self.db.registrar_execucao_automacao(chave_tarefa, "ok", resumo)
                return {"ok": True, "status": "ok", "resumo": resumo, "dados": self.indicadores_cache}

            if chave_tarefa == "garimpo_filamentos":
                res = executar_garimpo_filamentos(self.db)
                resumo = f"{res['salvas']} ofertas coletadas ({res['abaixo_referencia']} abaixo da referência)"
                self.db.registrar_execucao_automacao(chave_tarefa, "ok", resumo)
                return {"ok": True, "status": "ok", "resumo": resumo, "dados": res}

            if chave_tarefa == "radar_produtos":
                res = executar_radar_produtos(self.db, ollama_agent=self.ollama)
                resumo = f"{res['analisadas']} categorias analisadas ({res['salvas']} oportunidades salvas)"
                self.db.registrar_execucao_automacao(chave_tarefa, "ok", resumo)
                return {"ok": True, "status": "ok", "resumo": resumo, "dados": res}

            if chave_tarefa == "analise_rentabilidade":
                rel = self.ollama.analisar_operacao_e_gerar_relatorio(tipo="rentabilidade", gerado_por=origem)
                self.db.registrar_execucao_automacao(chave_tarefa, "ok", rel["resumo"])
                return {"ok": True, "status": "ok", "resumo": rel["resumo"], "dados": rel}

            if chave_tarefa == "relatorio_diario":
                rel = self.ollama.analisar_operacao_e_gerar_relatorio(tipo="diario", gerado_por=origem)
                self.db.registrar_execucao_automacao(chave_tarefa, "ok", rel["resumo"])
                return {"ok": True, "status": "ok", "resumo": rel["resumo"], "dados": rel}

            if chave_tarefa == "relatorio_semanal":
                rel = self.ollama.analisar_operacao_e_gerar_relatorio(tipo="semanal", gerado_por=origem)
                self.db.registrar_execucao_automacao(chave_tarefa, "ok", rel["resumo"])
                return {"ok": True, "status": "ok", "resumo": rel["resumo"], "dados": rel}

            if chave_tarefa == "backup_automatico":
                bkp = self.db.criar_backup("auto")
                resumo = f"Backup criado: {bkp['arquivo']} ({bkp['tamanho_bytes']} bytes)"
                self.db.registrar_execucao_automacao(chave_tarefa, "ok", resumo)
                return {"ok": True, "status": "ok", "resumo": resumo, "dados": bkp}

            raise ValueError(f"Tarefa desconhecida: {chave_tarefa}")
        except Exception as exc:
            self.db.registrar_execucao_automacao(chave_tarefa, "erro", str(exc))
            self.db.criar_notificacao(
                "sistema", "alta", f"Erro na rotina {chave_tarefa}",
                str(exc), "#automacoes",
            )
            return {"ok": False, "status": "erro", "resumo": str(exc)}
        finally:
            with self._lock:
                self._running_tasks.discard(chave_tarefa)
