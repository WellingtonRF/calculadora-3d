# -*- coding: utf-8 -*-
"""
Banco de Dados SQLite Persistente (modo WAL) + Backup Automático + Restauração.
Armazena fisicamente no computador servidor todos os usuários, sessões, produtos,
filamentos, fornecedores, pesquisas, preços históricos, vendas, relatórios,
notificações, histórico/chat do agente IA, configurações, automações e auditoria.
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
from typing import Any

from .security import (
    gerar_csrf_token,
    gerar_token_sessao,
    hash_senha,
    hash_token,
    sanitizar_texto,
    validar_email,
    validar_papel,
    validar_username,
    verificar_senha,
)

def carregar_dotenv(caminhos: list[Path]) -> None:
    """Carrega variáveis de ambiente de um arquivo .env sem sobrescrever variáveis já definidas."""
    for arq in caminhos:
        if not arq.is_file():
            continue
        try:
            for linha in arq.read_text(encoding="utf-8").splitlines():
                s = linha.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
        except OSError:
            pass


def obter_diretorio_base_bundle() -> Path:
    """Diretório somente-leitura onde estão os recursos empacotados (suporta PyInstaller _MEIPASS)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


def obter_diretorio_app() -> Path:
    """Diretório do executável (quando frozen) ou da pasta do projeto."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def obter_diretorio_dados() -> Path:
    """
    Diretório PERSISTENTE de dados (banco SQLite, modelos 3D e backups).
    - Respeita P3D_DATA_DIR no ambiente/.env.
    - No modo instalado (Windows .exe): usa %LOCALAPPDATA%\\Plataforma3D\\dados
      para que atualizações e desinstalações NUNCA apaguem os dados do usuário.
    - No modo portátil (--portatil ou arquivo modo_portatil.flag): usa dados_portatil ao lado do .exe.
    - No modo código-fonte: usa <projeto>/dados.
    """
    app_dir = obter_diretorio_app()
    local_app = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "Plataforma3D" / "dados"
    carregar_dotenv([local_app / ".env", app_dir / ".env"])

    env_dir = os.environ.get("P3D_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    if getattr(sys, "frozen", False):
        if "--portatil" in sys.argv or (app_dir / "modo_portatil.flag").exists():
            return app_dir / "dados_portatil"
        return local_app

    return app_dir / "dados"


BASE_DIR = obter_diretorio_app()
BUNDLE_DIR = obter_diretorio_base_bundle()
DATA_DIR = obter_diretorio_dados()
DB_PATH = DATA_DIR / "plataforma_3d.db"
BACKUP_DIR = DATA_DIR / "backups"

MAX_LOGIN_TENTATIVAS = 5
BLOQUEIO_MINUTOS = 15
SESSAO_HORAS = 24

DEFAULT_CONFIGS: dict[str, Any] = {
    "ollama_url": os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
    "ollama_modelo": os.environ.get("OLLAMA_MODEL", "qwen2.5:0.5b"),
    "ollama_temperatura": 0.25,
    "ollama_max_tokens": 220,
    "ollama_num_ctx": 1024,
    "ollama_timeout_seg": 180,
    "preco_ref_pla_kg": 95.0,
    "preco_ref_petg_kg": 105.0,
    "preco_ref_abs_kg": 100.0,
    "preco_ref_tpu_kg": 135.0,
    "margem_minima_alerta_pct": 20.0,
    "tarifa_base_kwh": 0.95,
    "mao_de_obra_hora": 15.0,
    "imposto_padrao_pct": 10.0,
    "embalagem_padrao": 1.0,
    "depreciacao_padrao": 0.5,
    "manutencao_padrao": 0.3,
    "perdas_padrao": 0.2,
    "backups_retencao": 14,
}

DEFAULT_AUTOMACOES = [
    ("Pesquisa diária de filamentos (PLA/PETG/ABS/TPU)", "garimpo_filamentos", True, 1440),
    ("Radar periódico de produtos 3D", "radar_produtos", True, 1440),
    ("Atualização de indicadores econômicos (ANEEL/Dólar/IPCA)", "atualizar_indicadores", True, 360),
    ("Análise de rentabilidade e alertas de margem", "analise_rentabilidade", True, 720),
    ("Relatório diário automático", "relatorio_diario", True, 1440),
    ("Relatório semanal automático", "relatorio_semanal", True, 10080),
    ("Verificação de saúde do Ollama", "saude_ollama", True, 15),
    ("Backup automático do banco de dados", "backup_automatico", True, 1440),
]

DEFAULT_FORNECEDORES = [
    ("3D Lab", "https://3dlab.com.br", "woocommerce_api"),
    ("3D Fila", "https://3dfila.com.br", "woocommerce_api"),
    ("Pesquisa Web (Bing RSS — Voolt3D, 3DPrime, Marketplaces)", "https://www.bing.com", "rss_search"),
]


class _AutoCloseConnection(sqlite3.Connection):
    """Conexão SQLite que faz commit/rollback e fecha o handle automaticamente no exit."""

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()
        return False


class Database:
    """Camada de acesso ao SQLite thread-safe em modo WAL."""

    def __init__(self, db_path: Path | None = None, backup_dir: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else DB_PATH
        self.backup_dir = Path(backup_dir) if backup_dir else BACKUP_DIR
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._init_schema()
        self._seed_defaults()
        self._migrar_legado_se_existir()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            check_same_thread=False,
            factory=_AutoCloseConnection,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _now(self) -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _init_schema(self) -> None:
        with self._write_lock, self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS usuarios (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    email TEXT NOT NULL UNIQUE,
                    nome_completo TEXT NOT NULL,
                    senha_hash TEXT NOT NULL,
                    papel TEXT NOT NULL CHECK (papel IN ('ADMINISTRADOR', 'OPERADOR', 'CONSULTA')),
                    ativo INTEGER NOT NULL DEFAULT 1,
                    precisa_trocar_senha INTEGER NOT NULL DEFAULT 0,
                    tentativas_falhas INTEGER NOT NULL DEFAULT 0,
                    bloqueado_ate TEXT,
                    criado_em TEXT NOT NULL,
                    ultimo_login TEXT
                );

                CREATE TABLE IF NOT EXISTS sessoes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token_hash TEXT NOT NULL UNIQUE,
                    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                    csrf_token TEXT NOT NULL,
                    ip TEXT,
                    user_agent TEXT,
                    criado_em TEXT NOT NULL,
                    expira_em TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sessoes_token ON sessoes(token_hash);

                CREATE TABLE IF NOT EXISTS produtos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    nome TEXT NOT NULL,
                    categoria TEXT NOT NULL DEFAULT 'Geral',
                    descricao TEXT DEFAULT '',
                    peso_g REAL NOT NULL DEFAULT 0,
                    tempo_horas REAL NOT NULL DEFAULT 0,
                    impressora TEXT NOT NULL DEFAULT 'anycubic_kobra_x',
                    canal TEXT NOT NULL DEFAULT 'shopee_2026',
                    preco_kg REAL NOT NULL DEFAULT 95.0,
                    custo_filamento REAL NOT NULL DEFAULT 0,
                    custo_energia REAL NOT NULL DEFAULT 0,
                    depreciacao REAL NOT NULL DEFAULT 0.5,
                    manutencao REAL NOT NULL DEFAULT 0.3,
                    embalagem REAL NOT NULL DEFAULT 1.0,
                    mao_de_obra REAL NOT NULL DEFAULT 0,
                    outros_custos REAL NOT NULL DEFAULT 0,
                    taxa_fixa REAL NOT NULL DEFAULT 0,
                    comissao_pct REAL NOT NULL DEFAULT 0,
                    imposto_pct REAL NOT NULL DEFAULT 10.0,
                    custo_total REAL NOT NULL DEFAULT 0,
                    preco_venda REAL NOT NULL DEFAULT 0,
                    lucro_liquido REAL NOT NULL DEFAULT 0,
                    margem_pct REAL NOT NULL DEFAULT 0,
                    rentabilidade_hora REAL NOT NULL DEFAULT 0,
                    ativo INTEGER NOT NULL DEFAULT 1,
                    criado_em TEXT NOT NULL,
                    atualizado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS fornecedores (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nome TEXT NOT NULL UNIQUE,
                    site_url TEXT NOT NULL,
                    tipo_fonte TEXT NOT NULL,
                    ativo INTEGER NOT NULL DEFAULT 1,
                    ultima_consulta TEXT,
                    status_consulta TEXT DEFAULT 'pendente'
                );

                CREATE TABLE IF NOT EXISTS filamentos_pesquisas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    tipo_material TEXT NOT NULL,
                    nome_produto TEXT NOT NULL,
                    marca TEXT NOT NULL,
                    peso_g REAL NOT NULL,
                    preco_anunciado REAL,
                    preco_por_kg REAL,
                    frete REAL,
                    preco_total REAL,
                    fornecedor TEXT NOT NULL,
                    link_compra TEXT NOT NULL,
                    disponibilidade TEXT NOT NULL DEFAULT 'Indisponível',
                    fonte TEXT NOT NULL,
                    economia_estimada REAL,
                    preco_referencia_kg REAL,
                    consultado_em TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_filamentos_tipo ON filamentos_pesquisas(tipo_material, consultado_em DESC);

                CREATE TABLE IF NOT EXISTS precos_historicos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    referencia_tipo TEXT NOT NULL,
                    referencia_nome TEXT NOT NULL,
                    fornecedor TEXT NOT NULL,
                    valor REAL NOT NULL,
                    valor_por_kg REAL,
                    registrado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS radar_oportunidades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    nome TEXT NOT NULL,
                    categoria TEXT NOT NULL,
                    descricao TEXT NOT NULL,
                    imagem_url TEXT DEFAULT '',
                    indicios_procura TEXT NOT NULL,
                    concorrencia TEXT NOT NULL,
                    faixa_preco_min REAL,
                    faixa_preco_max REAL,
                    peso_estimado_g REAL NOT NULL,
                    tempo_estimado_h REAL NOT NULL,
                    custo_fabricacao REAL NOT NULL,
                    taxas_marketplace REAL NOT NULL,
                    lucro_estimado REAL NOT NULL,
                    margem_estimada REAL NOT NULL,
                    dificuldade TEXT NOT NULL,
                    preco_sugerido REAL NOT NULL,
                    classificacao TEXT NOT NULL,
                    tipo_evidencia TEXT NOT NULL,
                    links_fontes_json TEXT NOT NULL DEFAULT '[]',
                    criado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vendas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    produto_id INTEGER REFERENCES produtos(id) ON DELETE SET NULL,
                    produto_nome TEXT NOT NULL,
                    canal TEXT NOT NULL,
                    quantidade INTEGER NOT NULL DEFAULT 1,
                    preco_unitario REAL NOT NULL,
                    custo_unitario REAL NOT NULL,
                    receita_total REAL NOT NULL,
                    lucro_total REAL NOT NULL,
                    margem_pct REAL NOT NULL,
                    data_venda TEXT NOT NULL,
                    observacao TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS relatorios (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tipo TEXT NOT NULL,
                    titulo TEXT NOT NULL,
                    resumo TEXT NOT NULL,
                    conteudo_md TEXT NOT NULL,
                    gerado_por TEXT NOT NULL,
                    modelo_ia TEXT DEFAULT '',
                    criado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notificacoes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE CASCADE,
                    categoria TEXT NOT NULL,
                    prioridade TEXT NOT NULL CHECK (prioridade IN ('alta', 'media', 'baixa')),
                    titulo TEXT NOT NULL,
                    descricao TEXT NOT NULL,
                    link_detalhe TEXT DEFAULT '#dashboard',
                    lida INTEGER NOT NULL DEFAULT 0,
                    criado_em TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_notif_lida ON notificacoes(lida, criado_em DESC);

                CREATE TABLE IF NOT EXISTS agente_historico (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tipo_tarefa TEXT NOT NULL,
                    status TEXT NOT NULL,
                    resumo TEXT NOT NULL,
                    detalhes TEXT DEFAULT '',
                    recomendacao TEXT DEFAULT '',
                    requer_aprovacao INTEGER NOT NULL DEFAULT 0,
                    status_aprovacao TEXT NOT NULL DEFAULT 'informativa'
                        CHECK (status_aprovacao IN ('pendente', 'aprovada', 'rejeitada', 'informativa')),
                    aprovado_por TEXT DEFAULT '',
                    modelo_ia TEXT DEFAULT '',
                    duracao_ms INTEGER NOT NULL DEFAULT 0,
                    criado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agente_chat (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                    papel TEXT NOT NULL CHECK (papel IN ('user', 'assistant')),
                    mensagem TEXT NOT NULL,
                    modelo_ia TEXT DEFAULT '',
                    criado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ia_memoria (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    categoria TEXT NOT NULL DEFAULT 'geral',
                    chave TEXT NOT NULL,
                    conteudo TEXT NOT NULL,
                    fonte TEXT NOT NULL DEFAULT 'sistema',
                    escopo TEXT NOT NULL DEFAULT 'COMPARTILHADO'
                        CHECK (escopo IN ('ADMIN_ONLY', 'COMPARTILHADO')),
                    status TEXT NOT NULL DEFAULT 'ativo'
                        CHECK (status IN ('ativo', 'pendente_aprovacao', 'arquivado')),
                    confianca REAL NOT NULL DEFAULT 0.85,
                    acessos INTEGER NOT NULL DEFAULT 0,
                    util_positivo INTEGER NOT NULL DEFAULT 0,
                    util_negativo INTEGER NOT NULL DEFAULT 0,
                    criado_por TEXT DEFAULT 'agente_ia',
                    criado_em TEXT NOT NULL,
                    atualizado_em TEXT NOT NULL,
                    UNIQUE(categoria, chave, escopo)
                );
                CREATE INDEX IF NOT EXISTS idx_ia_memoria_status ON ia_memoria(status, escopo, atualizado_em DESC);

                CREATE TABLE IF NOT EXISTS ia_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER REFERENCES agente_chat(id) ON DELETE CASCADE,
                    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                    avaliacao INTEGER NOT NULL CHECK (avaliacao IN (-1, 1)),
                    correcao TEXT DEFAULT '',
                    criado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ia_colaboradores (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nome TEXT NOT NULL UNIQUE,
                    provedor TEXT NOT NULL CHECK (provedor IN ('gemini', 'openai_compat', 'ollama_remoto')),
                    base_url TEXT NOT NULL,
                    modelo TEXT NOT NULL,
                    api_key TEXT DEFAULT '',
                    especialidade TEXT NOT NULL DEFAULT 'pesquisa_e_analise',
                    ativo INTEGER NOT NULL DEFAULT 1,
                    prioridade INTEGER NOT NULL DEFAULT 10,
                    ultimo_status TEXT DEFAULT 'nao_testado',
                    ultima_latencia_ms INTEGER NOT NULL DEFAULT 0,
                    criado_em TEXT NOT NULL,
                    atualizado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ia_pesquisas_profundas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    consulta TEXT NOT NULL,
                    objetivo TEXT NOT NULL DEFAULT 'valor_e_acessibilidade',
                    nivel_ia_pct INTEGER NOT NULL DEFAULT 100,
                    ias_utilizadas TEXT NOT NULL DEFAULT '',
                    total_fontes INTEGER NOT NULL DEFAULT 0,
                    melhor_valor_json TEXT NOT NULL DEFAULT '{}',
                    melhor_acessibilidade_json TEXT NOT NULL DEFAULT '{}',
                    ofertas_json TEXT NOT NULL DEFAULT '[]',
                    sintese_ia TEXT NOT NULL DEFAULT '',
                    aprendizados_gerados INTEGER NOT NULL DEFAULT 0,
                    duracao_ms INTEGER NOT NULL DEFAULT 0,
                    criado_em TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ia_pesq_data ON ia_pesquisas_profundas(criado_em DESC);

                CREATE TABLE IF NOT EXISTS sync_transacoes (
                    client_tx_id TEXT PRIMARY KEY,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    tipo TEXT NOT NULL,
                    recurso_id INTEGER,
                    criado_em_cliente TEXT DEFAULT '',
                    recebido_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS recon3d_projetos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                    username TEXT NOT NULL DEFAULT '',
                    nome TEXT NOT NULL,
                    modo_uso TEXT NOT NULL DEFAULT 'visual',
                    observacoes TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'rascunho',
                    progresso_pct INTEGER NOT NULL DEFAULT 0,
                    etapa_atual TEXT DEFAULT 'Aguardando envio de imagens ou vídeo',
                    erro_msg TEXT DEFAULT '',
                    arquivos_json TEXT NOT NULL DEFAULT '[]',
                    medidas_json TEXT NOT NULL DEFAULT '{}',
                    analise_json TEXT NOT NULL DEFAULT '{}',
                    modelo_stl_arquivo TEXT DEFAULT '',
                    modelo_original_stl TEXT DEFAULT '',
                    arquivo_3mf TEXT DEFAULT '',
                    validacao_3mf_json TEXT NOT NULL DEFAULT '{}',
                    qualidade TEXT DEFAULT '',
                    problemas_json TEXT NOT NULL DEFAULT '[]',
                    simulacao_params_json TEXT NOT NULL DEFAULT '{}',
                    simulacao_json TEXT NOT NULL DEFAULT '{}',
                    historico_edicoes_json TEXT NOT NULL DEFAULT '[]',
                    aprovado_por TEXT DEFAULT '',
                    aprovado_em TEXT DEFAULT '',
                    criado_em TEXT NOT NULL,
                    atualizado_em TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_recon3d_user ON recon3d_projetos(usuario_id, id DESC);

                CREATE TABLE IF NOT EXISTS configuracoes (
                    chave TEXT PRIMARY KEY,
                    valor_json TEXT NOT NULL,
                    atualizado_em TEXT NOT NULL,
                    atualizado_por TEXT DEFAULT 'sistema'
                );

                CREATE TABLE IF NOT EXISTS automacoes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nome TEXT NOT NULL,
                    chave_tarefa TEXT NOT NULL UNIQUE,
                    ativa INTEGER NOT NULL DEFAULT 1,
                    intervalo_minutos INTEGER NOT NULL DEFAULT 1440,
                    ultima_execucao TEXT,
                    proxima_execucao TEXT,
                    ultimo_status TEXT DEFAULT 'nunca_executada',
                    ultimo_resumo TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS logs_auditoria (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    username TEXT DEFAULT 'sistema',
                    acao TEXT NOT NULL,
                    recurso TEXT NOT NULL,
                    ip TEXT DEFAULT '',
                    detalhes TEXT DEFAULT '',
                    criado_em TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_data ON logs_auditoria(criado_em DESC);

                CREATE TABLE IF NOT EXISTS estudio_modelos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    nome TEXT NOT NULL,
                    categoria TEXT NOT NULL DEFAULT 'Personalizado',
                    arquivo_nome TEXT NOT NULL,
                    formato TEXT NOT NULL DEFAULT 'stl',
                    tamanho_bytes INTEGER NOT NULL DEFAULT 0,
                    triangulos INTEGER NOT NULL DEFAULT 0,
                    dim_x_mm REAL NOT NULL DEFAULT 0,
                    dim_y_mm REAL NOT NULL DEFAULT 0,
                    dim_z_mm REAL NOT NULL DEFAULT 0,
                    volume_cm3 REAL NOT NULL DEFAULT 0,
                    peso_estimado_g REAL NOT NULL DEFAULT 0,
                    tempo_estimado_h REAL NOT NULL DEFAULT 0,
                    material TEXT NOT NULL DEFAULT 'PLA',
                    impressora TEXT NOT NULL DEFAULT 'anycubic_kobra_x',
                    criado_em TEXT NOT NULL
                );
                """
            )

    def _seed_defaults(self) -> None:
        agora = self._now()
        with self._write_lock, self.connect() as conn:
            for chave, valor in DEFAULT_CONFIGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO configuracoes (chave, valor_json, atualizado_em, atualizado_por) VALUES (?, ?, ?, ?)",
                    (chave, json.dumps(valor, ensure_ascii=False), agora, "sistema"),
                )
            for nome, chave_tarefa, ativa, intervalo in DEFAULT_AUTOMACOES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO automacoes (nome, chave_tarefa, ativa, intervalo_minutos)
                    VALUES (?, ?, ?, ?)
                    """,
                    (nome, chave_tarefa, 1 if ativa else 0, intervalo),
                )
            for nome, url, tipo in DEFAULT_FORNECEDORES:
                conn.execute(
                    "INSERT OR IGNORE INTO fornecedores (nome, site_url, tipo_fonte) VALUES (?, ?, ?)",
                    (nome, url, tipo),
                )

    def _migrar_legado_se_existir(self) -> None:
        """Importa dados de config_atual.json e historico_calculos.csv se ainda não migrados."""
        if self.get_config("legado_migrado", False):
            return
        legado_cfg = BASE_DIR / "config_atual.json"
        if legado_cfg.exists():
            try:
                dados = json.loads(legado_cfg.read_text(encoding="utf-8"))
                if isinstance(dados, dict):
                    if "preco_kg" in dados:
                        self.set_config("preco_ref_pla_kg", float(dados["preco_kg"]), "migracao_legado")
                    if "tarifa_base_kwh" in dados:
                        self.set_config("tarifa_base_kwh", float(dados["tarifa_base_kwh"]), "migracao_legado")
                    if "imposto_pct" in dados:
                        self.set_config("imposto_padrao_pct", float(dados["imposto_pct"]), "migracao_legado")
            except Exception:
                pass

        legado_csv = BASE_DIR / "historico_calculos.csv"
        if legado_csv.exists():
            try:
                with legado_csv.open("r", encoding="utf-8-sig", newline="") as f:
                    rows = list(csv.DictReader(f, delimiter=";"))
                with self._write_lock, self.connect() as conn:
                    for r in rows:
                        nome = sanitizar_texto(r.get("nome_peca") or "Peça importada", 120)
                        preco = float(r.get("preco") or 0)
                        custo = float(r.get("custo_total") or 0)
                        lucro = float(r.get("lucro_unitario") or (preco - custo))
                        margem = float(r.get("margem_pct") or (lucro / preco * 100 if preco > 0 else 0))
                        canal = sanitizar_texto(r.get("preset") or "shopee_2026", 60)
                        dt = r.get("data_hora") or self._now()
                        conn.execute(
                            """
                            INSERT INTO produtos (
                                nome, categoria, descricao, canal, custo_total, preco_venda,
                                lucro_liquido, margem_pct, criado_em, atualizado_em
                            ) VALUES (?, 'Importado', 'Importado do histórico legado', ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (nome, canal, custo, preco, lucro, margem, dt, dt),
                        )
            except Exception:
                pass
        self.set_config("legado_migrado", True, "sistema")

    # ------------------------------------------------------------------
    # Configurações
    # ------------------------------------------------------------------
    def get_config(self, chave: str, padrao: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute("SELECT valor_json FROM configuracoes WHERE chave = ?", (chave,)).fetchone()
        if not row:
            return padrao
        try:
            return json.loads(row["valor_json"])
        except json.JSONDecodeError:
            return padrao

    def get_all_configs(self) -> dict[str, Any]:
        out = dict(DEFAULT_CONFIGS)
        with self.connect() as conn:
            rows = conn.execute("SELECT chave, valor_json FROM configuracoes").fetchall()
        for r in rows:
            try:
                out[r["chave"]] = json.loads(r["valor_json"])
            except json.JSONDecodeError:
                pass
        return out

    def set_config(self, chave: str, valor: Any, usuario: str = "sistema") -> None:
        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO configuracoes (chave, valor_json, atualizado_em, atualizado_por)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chave) DO UPDATE SET
                    valor_json = excluded.valor_json,
                    atualizado_em = excluded.atualizado_em,
                    atualizado_por = excluded.atualizado_por
                """,
                (chave, json.dumps(valor, ensure_ascii=False), self._now(), usuario),
            )

    # ------------------------------------------------------------------
    # Usuários e Autenticação (Argon2id / scrypt + Lockout + Sessões)
    # ------------------------------------------------------------------
    def contar_usuarios(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0])

    def criar_usuario(
        self,
        username: str,
        email: str,
        nome_completo: str,
        senha: str,
        papel: str = "OPERADOR",
        precisa_trocar_senha: bool = False,
    ) -> dict:
        u = validar_username(username)
        e = validar_email(email)
        p = validar_papel(papel)
        n = sanitizar_texto(nome_completo, 120)
        if not n:
            raise ValueError("Informe o nome completo do usuário.")
        s_hash = hash_senha(senha)
        agora = self._now()
        with self._write_lock, self.connect() as conn:
            if p == "ADMINISTRADOR":
                ja_existe_admin = conn.execute(
                    "SELECT COUNT(*) FROM usuarios WHERE papel = 'ADMINISTRADOR'"
                ).fetchone()[0]
                if ja_existe_admin > 0:
                    raise ValueError(
                        "Apenas 1 ADMINISTRADOR principal é permitido no sistema. "
                        "Cadastre novos usuários como OPERADOR ou CONSULTA."
                    )
            try:
                cur = conn.execute(
                    """
                    INSERT INTO usuarios (
                        username, email, nome_completo, senha_hash, papel, ativo,
                        precisa_trocar_senha, criado_em
                    ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (u, e, n, s_hash, p, 1 if precisa_trocar_senha else 0, agora),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("Nome de usuário ou e-mail já cadastrado.") from exc
            uid = cur.lastrowid
            row = conn.execute(
                "SELECT id, username, email, nome_completo, papel, ativo, precisa_trocar_senha, criado_em, ultimo_login FROM usuarios WHERE id = ?",
                (uid,),
            ).fetchone()
        return dict(row)

    def autenticar(self, login_id: str, senha: str, ip: str = "", user_agent: str = "") -> dict:
        ident = str(login_id or "").strip().lower()
        if not ident or not senha:
            raise ValueError("Informe usuário/e-mail e senha.")

        with self._write_lock, self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM usuarios WHERE username = ? OR email = ?",
                (ident, ident),
            ).fetchone()
            if not row:
                self._registrar_auditoria_conn(conn, None, ident, "login_falhou", "auth", ip, "Usuário inexistente")
                conn.commit()
                raise ValueError("Usuário ou senha inválidos.")

            if not row["ativo"]:
                self._registrar_auditoria_conn(conn, row["id"], row["username"], "login_bloqueado", "auth", ip, "Conta desativada")
                conn.commit()
                raise ValueError("Conta desativada. Procure o administrador.")

            bloqueado_ate = row["bloqueado_ate"]
            if bloqueado_ate:
                try:
                    dt_bloq = datetime.strptime(bloqueado_ate, "%Y-%m-%d %H:%M:%S")
                    if datetime.now() < dt_bloq:
                        mins = max(1, int((dt_bloq - datetime.now()).total_seconds() // 60) + 1)
                        raise ValueError(f"Muitas tentativas falhas. Tente novamente em {mins} minuto(s).")
                except ValueError as ve:
                    if "Muitas tentativas" in str(ve):
                        raise

            if not verificar_senha(senha, row["senha_hash"]):
                tentativas = int(row["tentativas_falhas"] or 0) + 1
                novo_bloq = None
                if tentativas >= MAX_LOGIN_TENTATIVAS:
                    novo_bloq = (datetime.now() + timedelta(minutes=BLOQUEIO_MINUTOS)).strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    "UPDATE usuarios SET tentativas_falhas = ?, bloqueado_ate = ? WHERE id = ?",
                    (tentativas, novo_bloq, row["id"]),
                )
                self._registrar_auditoria_conn(
                    conn, row["id"], row["username"], "login_falhou", "auth", ip, f"Tentativa {tentativas}/{MAX_LOGIN_TENTATIVAS}"
                )
                conn.commit()
                if novo_bloq:
                    raise ValueError(f"Conta bloqueada por {BLOQUEIO_MINUTOS} minutos após {MAX_LOGIN_TENTATIVAS} tentativas inválidas.")
                raise ValueError("Usuário ou senha inválidos.")

            # Login válido
            agora = self._now()
            expira = (datetime.now() + timedelta(hours=SESSAO_HORAS)).strftime("%Y-%m-%d %H:%M:%S")
            token_cookie, token_h = gerar_token_sessao()
            csrf = gerar_csrf_token()
            conn.execute(
                "UPDATE usuarios SET tentativas_falhas = 0, bloqueado_ate = NULL, ultimo_login = ? WHERE id = ?",
                (agora, row["id"]),
            )
            conn.execute(
                """
                INSERT INTO sessoes (token_hash, usuario_id, csrf_token, ip, user_agent, criado_em, expira_em)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (token_h, row["id"], csrf, sanitizar_texto(ip, 64), sanitizar_texto(user_agent, 200), agora, expira),
            )
            self._registrar_auditoria_conn(conn, row["id"], row["username"], "login_sucesso", "auth", ip, "Sessão iniciada")
            return {
                "token": token_cookie,
                "csrf_token": csrf,
                "usuario": {
                    "id": row["id"],
                    "username": row["username"],
                    "email": row["email"],
                    "nome_completo": row["nome_completo"],
                    "papel": row["papel"],
                    "precisa_trocar_senha": bool(row["precisa_trocar_senha"]),
                },
            }

    def obter_sessao(self, token_cookie: str) -> dict | None:
        if not token_cookie:
            return None
        th = hash_token(token_cookie)
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT s.id AS sessao_id, s.csrf_token, s.expira_em,
                       u.id, u.username, u.email, u.nome_completo, u.papel, u.ativo, u.precisa_trocar_senha
                FROM sessoes s
                JOIN usuarios u ON u.id = s.usuario_id
                WHERE s.token_hash = ?
                """,
                (th,),
            ).fetchone()
        if not row or not row["ativo"]:
            return None
        try:
            if datetime.now() > datetime.strptime(row["expira_em"], "%Y-%m-%d %H:%M:%S"):
                self.encerrar_sessao(token_cookie)
                return None
        except Exception:
            pass
        return {
            "sessao_id": row["sessao_id"],
            "csrf_token": row["csrf_token"],
            "usuario": {
                "id": row["id"],
                "username": row["username"],
                "email": row["email"],
                "nome_completo": row["nome_completo"],
                "papel": row["papel"],
                "precisa_trocar_senha": bool(row["precisa_trocar_senha"]),
            },
        }

    def encerrar_sessao(self, token_cookie: str) -> None:
        if not token_cookie:
            return
        with self._write_lock, self.connect() as conn:
            conn.execute("DELETE FROM sessoes WHERE token_hash = ?", (hash_token(token_cookie),))

    def invalidar_sessoes_usuario(self, usuario_id: int) -> None:
        with self._write_lock, self.connect() as conn:
            conn.execute("DELETE FROM sessoes WHERE usuario_id = ?", (usuario_id,))

    def listar_usuarios(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, username, email, nome_completo, papel, ativo,
                       precisa_trocar_senha, tentativas_falhas, bloqueado_ate, criado_em, ultimo_login
                FROM usuarios ORDER BY id ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def atualizar_usuario(
        self,
        usuario_id: int,
        *,
        nome_completo: str | None = None,
        email: str | None = None,
        papel: str | None = None,
        ativo: bool | None = None,
        nova_senha: str | None = None,
        desbloquear: bool = False,
        precisa_trocar_senha: bool | None = None,
    ) -> dict:
        campos: list[str] = []
        valores: list[Any] = []
        invalidar_sessoes = False

        if nome_completo is not None:
            n = sanitizar_texto(nome_completo, 120)
            if not n:
                raise ValueError("Nome completo não pode ficar vazio.")
            campos.append("nome_completo = ?")
            valores.append(n)
        if email is not None:
            campos.append("email = ?")
            valores.append(validar_email(email))
        if papel is not None:
            campos.append("papel = ?")
            valores.append(validar_papel(papel))
        if ativo is not None:
            campos.append("ativo = ?")
            valores.append(1 if ativo else 0)
            if not ativo:
                invalidar_sessoes = True
        if nova_senha is not None and nova_senha != "":
            campos.append("senha_hash = ?")
            valores.append(hash_senha(nova_senha))
            campos.append("tentativas_falhas = 0")
            campos.append("bloqueado_ate = NULL")
            invalidar_sessoes = True
        if desbloquear:
            campos.append("tentativas_falhas = 0")
            campos.append("bloqueado_ate = NULL")
        if precisa_trocar_senha is not None:
            campos.append("precisa_trocar_senha = ?")
            valores.append(1 if precisa_trocar_senha else 0)

        if not campos:
            raise ValueError("Nenhuma alteração informada.")

        valores.append(usuario_id)
        with self._write_lock, self.connect() as conn:
            # Proteção: apenas 1 administrador permitido no sistema
            if papel is not None and papel.upper() == "ADMINISTRADOR":
                outro_admin = conn.execute(
                    "SELECT COUNT(*) FROM usuarios WHERE papel = 'ADMINISTRADOR' AND id != ?",
                    (usuario_id,),
                ).fetchone()[0]
                if outro_admin > 0:
                    raise ValueError("Apenas o administrador principal pode ter o perfil ADMINISTRADOR.")
            # Proteção: não deixar o sistema sem nenhum administrador ativo
            if ativo is False or (papel is not None and papel.upper() != "ADMINISTRADOR"):
                admins = conn.execute(
                    "SELECT COUNT(*) FROM usuarios WHERE papel = 'ADMINISTRADOR' AND ativo = 1 AND id != ?",
                    (usuario_id,),
                ).fetchone()[0]
                if admins == 0:
                    raise ValueError("O sistema precisa manter pelo menos um ADMINISTRADOR ativo.")
            try:
                conn.execute(f"UPDATE usuarios SET {', '.join(campos)} WHERE id = ?", valores)
            except sqlite3.IntegrityError as exc:
                raise ValueError("E-mail já está em uso por outro usuário.") from exc
            if invalidar_sessoes:
                conn.execute("DELETE FROM sessoes WHERE usuario_id = ?", (usuario_id,))
            row = conn.execute(
                "SELECT id, username, email, nome_completo, papel, ativo, precisa_trocar_senha, criado_em, ultimo_login FROM usuarios WHERE id = ?",
                (usuario_id,),
            ).fetchone()
            if not row:
                raise ValueError("Usuário não encontrado.")
        return dict(row)

    # ------------------------------------------------------------------
    # Auditoria e Notificações
    # ------------------------------------------------------------------
    def _registrar_auditoria_conn(
        self, conn: sqlite3.Connection, usuario_id: int | None, username: str, acao: str, recurso: str, ip: str, detalhes: str
    ) -> None:
        conn.execute(
            """
            INSERT INTO logs_auditoria (usuario_id, username, acao, recurso, ip, detalhes, criado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                usuario_id,
                sanitizar_texto(username, 64),
                sanitizar_texto(acao, 80),
                sanitizar_texto(recurso, 80),
                sanitizar_texto(ip, 64),
                sanitizar_texto(detalhes, 400),
                self._now(),
            ),
        )

    def registrar_auditoria(
        self, usuario_id: int | None, username: str, acao: str, recurso: str, ip: str = "", detalhes: str = ""
    ) -> None:
        with self._write_lock, self.connect() as conn:
            self._registrar_auditoria_conn(conn, usuario_id, username, acao, recurso, ip, detalhes)

    def listar_auditoria(self, limite: int = 80) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM logs_auditoria ORDER BY id DESC LIMIT ?", (limite,)
            ).fetchall()
        return [dict(r) for r in rows]

    def criar_notificacao(
        self,
        categoria: str,
        prioridade: str,
        titulo: str,
        descricao: str,
        link_detalhe: str = "#dashboard",
        usuario_id: int | None = None,
    ) -> int:
        prio = prioridade if prioridade in ("alta", "media", "baixa") else "media"
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO notificacoes (usuario_id, categoria, prioridade, titulo, descricao, link_detalhe, lida, criado_em)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    usuario_id,
                    sanitizar_texto(categoria, 40),
                    prio,
                    sanitizar_texto(titulo, 160),
                    sanitizar_texto(descricao, 600),
                    sanitizar_texto(link_detalhe, 120),
                    self._now(),
                ),
            )
            return int(cur.lastrowid)

    def listar_notificacoes(
        self,
        usuario_id: int,
        *,
        categoria: str = "",
        prioridade: str = "",
        apenas_nao_lidas: bool = False,
        limite: int = 60,
    ) -> list[dict]:
        clauses = ["(usuario_id IS NULL OR usuario_id = ?)"]
        params: list[Any] = [usuario_id]
        if categoria:
            clauses.append("categoria = ?")
            params.append(categoria)
        if prioridade:
            clauses.append("prioridade = ?")
            params.append(prioridade)
        if apenas_nao_lidas:
            clauses.append("lida = 0")
        params.append(limite)
        sql = f"SELECT * FROM notificacoes WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def marcar_notificacao_lida(self, notif_id: int | None = None, usuario_id: int | None = None) -> None:
        with self._write_lock, self.connect() as conn:
            if notif_id is not None:
                conn.execute("UPDATE notificacoes SET lida = 1 WHERE id = ?", (notif_id,))
            else:
                conn.execute(
                    "UPDATE notificacoes SET lida = 1 WHERE usuario_id IS NULL OR usuario_id = ?",
                    (usuario_id,),
                )

    # ------------------------------------------------------------------
    # Produtos e Vendas
    # ------------------------------------------------------------------
    def salvar_produto(self, dados: dict, usuario_id: int | None = None) -> dict:
        agora = self._now()
        pid = dados.get("id")
        with self._write_lock, self.connect() as conn:
            if pid:
                conn.execute(
                    """
                    UPDATE produtos SET
                        nome=?, categoria=?, descricao=?, peso_g=?, tempo_horas=?, impressora=?,
                        canal=?, preco_kg=?, custo_filamento=?, custo_energia=?, depreciacao=?,
                        manutencao=?, embalagem=?, mao_de_obra=?, outros_custos=?, taxa_fixa=?,
                        comissao_pct=?, imposto_pct=?, custo_total=?, preco_venda=?, lucro_liquido=?,
                        margem_pct=?, rentabilidade_hora=?, atualizado_em=?
                    WHERE id=?
                    """,
                    (
                        sanitizar_texto(dados["nome"], 140),
                        sanitizar_texto(dados.get("categoria", "Geral"), 60),
                        sanitizar_texto(dados.get("descricao", ""), 400),
                        float(dados.get("peso_g", 0)),
                        float(dados.get("tempo_horas", 0)),
                        sanitizar_texto(dados.get("impressora", "anycubic_kobra_x"), 50),
                        sanitizar_texto(dados.get("canal", "shopee_2026"), 50),
                        float(dados.get("preco_kg", 95)),
                        float(dados.get("custo_filamento", 0)),
                        float(dados.get("custo_energia", 0)),
                        float(dados.get("depreciacao", 0.5)),
                        float(dados.get("manutencao", 0.3)),
                        float(dados.get("embalagem", 1.0)),
                        float(dados.get("mao_de_obra", 0)),
                        float(dados.get("outros_custos", 0)),
                        float(dados.get("taxa_fixa", 0)),
                        float(dados.get("comissao_pct", 0)),
                        float(dados.get("imposto_pct", 10)),
                        float(dados.get("custo_total", 0)),
                        float(dados.get("preco_venda", 0)),
                        float(dados.get("lucro_liquido", 0)),
                        float(dados.get("margem_pct", 0)),
                        float(dados.get("rentabilidade_hora", 0)),
                        agora,
                        int(pid),
                    ),
                )
                target_id = int(pid)
            else:
                cur = conn.execute(
                    """
                    INSERT INTO produtos (
                        usuario_id, nome, categoria, descricao, peso_g, tempo_horas, impressora,
                        canal, preco_kg, custo_filamento, custo_energia, depreciacao, manutencao,
                        embalagem, mao_de_obra, outros_custos, taxa_fixa, comissao_pct, imposto_pct,
                        custo_total, preco_venda, lucro_liquido, margem_pct, rentabilidade_hora,
                        ativo, criado_em, atualizado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        usuario_id,
                        sanitizar_texto(dados["nome"], 140),
                        sanitizar_texto(dados.get("categoria", "Geral"), 60),
                        sanitizar_texto(dados.get("descricao", ""), 400),
                        float(dados.get("peso_g", 0)),
                        float(dados.get("tempo_horas", 0)),
                        sanitizar_texto(dados.get("impressora", "anycubic_kobra_x"), 50),
                        sanitizar_texto(dados.get("canal", "shopee_2026"), 50),
                        float(dados.get("preco_kg", 95)),
                        float(dados.get("custo_filamento", 0)),
                        float(dados.get("custo_energia", 0)),
                        float(dados.get("depreciacao", 0.5)),
                        float(dados.get("manutencao", 0.3)),
                        float(dados.get("embalagem", 1.0)),
                        float(dados.get("mao_de_obra", 0)),
                        float(dados.get("outros_custos", 0)),
                        float(dados.get("taxa_fixa", 0)),
                        float(dados.get("comissao_pct", 0)),
                        float(dados.get("imposto_pct", 10)),
                        float(dados.get("custo_total", 0)),
                        float(dados.get("preco_venda", 0)),
                        float(dados.get("lucro_liquido", 0)),
                        float(dados.get("margem_pct", 0)),
                        float(dados.get("rentabilidade_hora", 0)),
                        agora,
                        agora,
                    ),
                )
                target_id = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM produtos WHERE id = ?", (target_id,)).fetchone()
        return dict(row)

    def listar_produtos(self, limite: int = 200) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM produtos WHERE ativo = 1 ORDER BY atualizado_em DESC, id DESC LIMIT ?",
                (limite,),
            ).fetchall()
        return [dict(r) for r in rows]

    def excluir_produto(self, produto_id: int) -> None:
        with self._write_lock, self.connect() as conn:
            conn.execute("UPDATE produtos SET ativo = 0, atualizado_em = ? WHERE id = ?", (self._now(), produto_id))

    def registrar_venda(self, dados: dict, usuario_id: int | None = None) -> dict:
        qtd = max(1, int(dados.get("quantidade", 1)))
        preco_u = float(dados["preco_unitario"])
        custo_u = float(dados["custo_unitario"])
        receita = round(preco_u * qtd, 2)
        lucro = round((preco_u - custo_u) * qtd, 2)
        margem = round((lucro / receita * 100.0) if receita > 0 else 0.0, 2)
        data_v = sanitizar_texto(dados.get("data_venda") or self._now(), 32)
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO vendas (
                    usuario_id, produto_id, produto_nome, canal, quantidade,
                    preco_unitario, custo_unitario, receita_total, lucro_total,
                    margem_pct, data_venda, observacao
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    usuario_id,
                    dados.get("produto_id"),
                    sanitizar_texto(dados["produto_nome"], 140),
                    sanitizar_texto(dados.get("canal", "shopee_2026"), 60),
                    qtd,
                    preco_u,
                    custo_u,
                    receita,
                    lucro,
                    margem,
                    data_v,
                    sanitizar_texto(dados.get("observacao", ""), 300),
                ),
            )
            row = conn.execute("SELECT * FROM vendas WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def listar_vendas(self, limite: int = 100) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM vendas ORDER BY data_venda DESC, id DESC LIMIT ?", (limite,)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Filamentos, Radar, Relatórios, Agente e Automações
    # ------------------------------------------------------------------
    def salvar_pesquisa_filamentos(self, ofertas: list[dict], usuario_id: int | None = None) -> int:
        agora = self._now()
        inseridos = 0
        with self._write_lock, self.connect() as conn:
            for o in ofertas:
                conn.execute(
                    """
                    INSERT INTO filamentos_pesquisas (
                        usuario_id, tipo_material, nome_produto, marca, peso_g,
                        preco_anunciado, preco_por_kg, frete, preco_total, fornecedor,
                        link_compra, disponibilidade, fonte, economia_estimada,
                        preco_referencia_kg, consultado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        usuario_id,
                        o["tipo_material"],
                        o["nome_produto"],
                        o["marca"],
                        float(o["peso_g"]),
                        o.get("preco_anunciado"),
                        o.get("preco_por_kg"),
                        o.get("frete"),
                        o.get("preco_total"),
                        o["fornecedor"],
                        o["link_compra"],
                        o.get("disponibilidade", "Consultar no site"),
                        o["fonte"],
                        o.get("economia_estimada"),
                        o.get("preco_referencia_kg"),
                        o.get("consultado_em") or agora,
                    ),
                )
                if o.get("preco_por_kg") is not None:
                    conn.execute(
                        """
                        INSERT INTO precos_historicos (referencia_tipo, referencia_nome, fornecedor, valor, valor_por_kg, registrado_em)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            f"filamento_{o['tipo_material']}",
                            o["nome_produto"],
                            o["fornecedor"],
                            float(o.get("preco_anunciado") or o["preco_por_kg"]),
                            float(o["preco_por_kg"]),
                            agora,
                        ),
                    )
                inseridos += 1
        return inseridos

    def listar_filamentos(self, tipo_material: str = "", limite: int = 80) -> list[dict]:
        with self.connect() as conn:
            if tipo_material:
                rows = conn.execute(
                    """
                    SELECT * FROM filamentos_pesquisas
                    WHERE UPPER(tipo_material) = UPPER(?)
                    ORDER BY CASE WHEN preco_por_kg IS NULL THEN 1 ELSE 0 END, preco_por_kg ASC, id DESC
                    LIMIT ?
                    """,
                    (tipo_material, limite),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM filamentos_pesquisas
                    ORDER BY CASE WHEN preco_por_kg IS NULL THEN 1 ELSE 0 END, preco_por_kg ASC, id DESC
                    LIMIT ?
                    """,
                    (limite,),
                ).fetchall()
        return [dict(r) for r in rows]

    def salvar_oportunidades_radar(self, itens: list[dict], usuario_id: int | None = None) -> int:
        agora = self._now()
        with self._write_lock, self.connect() as conn:
            for it in itens:
                conn.execute(
                    """
                    INSERT INTO radar_oportunidades (
                        usuario_id, nome, categoria, descricao, imagem_url, indicios_procura,
                        concorrencia, faixa_preco_min, faixa_preco_max, peso_estimado_g,
                        tempo_estimado_h, custo_fabricacao, taxas_marketplace, lucro_estimado,
                        margem_estimada, dificuldade, preco_sugerido, classificacao,
                        tipo_evidencia, links_fontes_json, criado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        usuario_id,
                        it["nome"],
                        it["categoria"],
                        it["descricao"],
                        it.get("imagem_url", ""),
                        it["indicios_procura"],
                        it["concorrencia"],
                        it.get("faixa_preco_min"),
                        it.get("faixa_preco_max"),
                        float(it["peso_estimado_g"]),
                        float(it["tempo_estimado_h"]),
                        float(it["custo_fabricacao"]),
                        float(it["taxas_marketplace"]),
                        float(it["lucro_estimado"]),
                        float(it["margem_estimada"]),
                        it["dificuldade"],
                        float(it["preco_sugerido"]),
                        it["classificacao"],
                        it["tipo_evidencia"],
                        json.dumps(it.get("links_fontes", []), ensure_ascii=False),
                        agora,
                    ),
                )
        return len(itens)

    def listar_radar(self, categoria: str = "", limite: int = 50) -> list[dict]:
        with self.connect() as conn:
            if categoria:
                rows = conn.execute(
                    "SELECT * FROM radar_oportunidades WHERE categoria = ? ORDER BY id DESC LIMIT ?",
                    (categoria, limite),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM radar_oportunidades ORDER BY id DESC LIMIT ?", (limite,)
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["links_fontes"] = json.loads(d.get("links_fontes_json") or "[]")
            except json.JSONDecodeError:
                d["links_fontes"] = []
            out.append(d)
        return out

    def registrar_atividade_agente(
        self,
        tipo_tarefa: str,
        status: str,
        resumo: str,
        *,
        detalhes: str = "",
        recomendacao: str = "",
        requer_aprovacao: bool = False,
        modelo_ia: str = "",
        duracao_ms: int = 0,
    ) -> int:
        status_ap = "pendente" if requer_aprovacao else "informativa"
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO agente_historico (
                    tipo_tarefa, status, resumo, detalhes, recomendacao,
                    requer_aprovacao, status_aprovacao, modelo_ia, duracao_ms, criado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tipo_tarefa,
                    status,
                    sanitizar_texto(resumo, 260),
                    sanitizar_texto(detalhes, 2000),
                    sanitizar_texto(recomendacao, 1000),
                    1 if requer_aprovacao else 0,
                    status_ap,
                    sanitizar_texto(modelo_ia, 80),
                    int(duracao_ms),
                    self._now(),
                ),
            )
            return int(cur.lastrowid)

    def listar_atividades_agente(self, limite: int = 60) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM agente_historico ORDER BY id DESC LIMIT ?", (limite,)).fetchall()
        return [dict(r) for r in rows]

    def decidir_recomendacao_agente(self, atividade_id: int, decisao: str, admin_username: str) -> dict:
        if decisao not in ("aprovada", "rejeitada"):
            raise ValueError("Decisão deve ser 'aprovada' ou 'rejeitada'.")
        with self._write_lock, self.connect() as conn:
            conn.execute(
                "UPDATE agente_historico SET status_aprovacao = ?, aprovado_por = ? WHERE id = ?",
                (decisao, admin_username, atividade_id),
            )
            row = conn.execute("SELECT * FROM agente_historico WHERE id = ?", (atividade_id,)).fetchone()
            if not row:
                raise ValueError("Recomendação não encontrada.")
        return dict(row)

    def salvar_mensagem_chat(self, usuario_id: int, papel: str, mensagem: str, modelo_ia: str = "") -> int:
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO agente_chat (usuario_id, papel, mensagem, modelo_ia, criado_em) VALUES (?, ?, ?, ?, ?)",
                (usuario_id, papel, sanitizar_texto(mensagem, 4000), modelo_ia, self._now()),
            )
            return int(cur.lastrowid)

    def listar_chat(self, usuario_id: int, limite: int = 30) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM agente_chat WHERE usuario_id = ? ORDER BY id DESC LIMIT ?",
                (usuario_id, limite),
            ).fetchall()
        return list(reversed([dict(r) for r in rows]))

    def limpar_chat(self, usuario_id: int) -> None:
        with self._write_lock, self.connect() as conn:
            conn.execute("DELETE FROM agente_chat WHERE usuario_id = ?", (usuario_id,))

    # ------------------------------------------------------------------
    # Memória Persistente e Aprendizado Contínuo da IA (RAG Local SQLite)
    # ------------------------------------------------------------------
    @staticmethod
    def _normalizar_tokens(texto: str) -> list[str]:
        import unicodedata
        import re as _re
        norm = unicodedata.normalize("NFKD", str(texto or "").lower())
        sem_acento = "".join(c for c in norm if not unicodedata.combining(c))
        tokens = _re.findall(r"[a-z0-9]{2,}", sem_acento)
        stop = {
            "de", "da", "do", "das", "dos", "em", "no", "na", "nos", "nas", "para", "por",
            "com", "sem", "que", "qual", "quais", "como", "onde", "quando", "sobre", "uma",
            "uns", "umas", "seu", "sua", "seus", "suas", "meu", "minha", "este", "esta",
            "isso", "aqui", "mais", "menos", "muito", "pode", "quero", "preciso", "voce",
        }
        return [t for t in tokens if t not in stop]

    def salvar_memoria_ia(
        self,
        categoria: str,
        chave: str,
        conteudo: str,
        *,
        fonte: str = "agente_ia",
        escopo: str = "COMPARTILHADO",
        status: str = "ativo",
        confianca: float = 0.85,
        criado_por: str = "agente_ia",
    ) -> dict:
        cat = sanitizar_texto(categoria or "geral", 40).lower()
        ch = sanitizar_texto(chave or "fato", 120).lower()
        txt = sanitizar_texto(conteudo, 1200)
        if not txt or len(txt) < 4:
            raise ValueError("Conteúdo do aprendizado deve ter pelo menos 4 caracteres.")
        esc = "ADMIN_ONLY" if str(escopo).upper() == "ADMIN_ONLY" else "COMPARTILHADO"
        st = status if status in ("ativo", "pendente_aprovacao", "arquivado") else "ativo"
        conf = max(0.1, min(1.0, float(confianca)))
        agora = self._now()

        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO ia_memoria (
                    categoria, chave, conteudo, fonte, escopo, status,
                    confianca, criado_por, criado_em, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(categoria, chave, escopo) DO UPDATE SET
                    conteudo = excluded.conteudo,
                    fonte = excluded.fonte,
                    status = excluded.status,
                    confianca = MIN(1.0, MAX(ia_memoria.confianca, excluded.confianca)),
                    criado_por = excluded.criado_por,
                    atualizado_em = excluded.atualizado_em
                """,
                (cat, ch, txt, sanitizar_texto(fonte, 80), esc, st, conf, sanitizar_texto(criado_por, 60), agora, agora),
            )
            row = conn.execute(
                "SELECT * FROM ia_memoria WHERE categoria = ? AND chave = ? AND escopo = ?",
                (cat, ch, esc),
            ).fetchone()
        return dict(row)

    def listar_memorias_ia(
        self,
        *,
        incluir_admin_only: bool = False,
        incluir_pendentes: bool = False,
        categoria: str = "",
        limite: int = 80,
    ) -> list[dict]:
        wheres = []
        params: list[Any] = []
        if not incluir_admin_only:
            wheres.append("escopo = 'COMPARTILHADO'")
        if incluir_pendentes:
            wheres.append("status IN ('ativo', 'pendente_aprovacao')")
        else:
            wheres.append("status = 'ativo'")
        if categoria:
            wheres.append("categoria = ?")
            params.append(categoria.strip().lower())
        sql = f"SELECT * FROM ia_memoria WHERE {' AND '.join(wheres)} ORDER BY atualizado_em DESC, id DESC LIMIT ?"
        params.append(int(limite))
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def buscar_memorias_relevantes(
        self,
        consulta: str,
        *,
        incluir_admin_only: bool = False,
        limite: int = 6,
    ) -> list[dict]:
        """Recuperação local (RAG) por relevância lexical + confiança + recência + feedback."""
        candidatas = self.listar_memorias_ia(
            incluir_admin_only=incluir_admin_only,
            incluir_pendentes=False,
            limite=250,
        )
        if not candidatas:
            return []
        q_tokens = set(self._normalizar_tokens(consulta))
        ranqueadas: list[tuple[float, dict]] = []
        for idx, mem in enumerate(candidatas):
            m_tokens = set(self._normalizar_tokens(f"{mem['categoria']} {mem['chave']} {mem['conteudo']}"))
            inter = len(q_tokens & m_tokens) if q_tokens else 0
            # Recência leve + boost por regra de negócio/correção + feedback positivo
            score = float(inter) * 3.0
            if q_tokens and m_tokens:
                score += (inter / max(1, len(q_tokens))) * 2.5
            if mem["categoria"] in ("regra_negocio", "correcao_usuario"):
                score += 1.2
            score += float(mem.get("confianca", 0.8)) * 0.8
            score += min(1.5, float(mem.get("util_positivo", 0)) * 0.3)
            score -= min(2.0, float(mem.get("util_negativo", 0)) * 0.5)
            score += max(0.0, 0.5 - idx * 0.01)
            if inter > 0 or mem["categoria"] in ("regra_negocio", "correcao_usuario"):
                ranqueadas.append((score, mem))

        ranqueadas.sort(key=lambda x: x[0], reverse=True)
        selecionadas = [m for _, m in ranqueadas[:limite]]
        if not selecionadas and candidatas:
            selecionadas = candidatas[: min(3, limite)]

        if selecionadas:
            ids = [m["id"] for m in selecionadas]
            with self._write_lock, self.connect() as conn:
                conn.executemany("UPDATE ia_memoria SET acessos = acessos + 1 WHERE id = ?", [(i,) for i in ids])
        return selecionadas

    def gerenciar_memoria_ia(self, mem_id: int, acao: str) -> dict | None:
        acao = str(acao or "").strip().lower()
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM ia_memoria WHERE id = ?", (mem_id,)).fetchone()
            if not row:
                raise ValueError("Memória não encontrada.")
            if acao == "excluir":
                conn.execute("DELETE FROM ia_memoria WHERE id = ?", (mem_id,))
                return None
            if acao == "aprovar":
                conn.execute(
                    "UPDATE ia_memoria SET status = 'ativo', atualizado_em = ? WHERE id = ?",
                    (self._now(), mem_id),
                )
            elif acao == "arquivar":
                conn.execute(
                    "UPDATE ia_memoria SET status = 'arquivado', atualizado_em = ? WHERE id = ?",
                    (self._now(), mem_id),
                )
            elif acao == "restringir_admin":
                conn.execute(
                    "UPDATE ia_memoria SET escopo = 'ADMIN_ONLY', atualizado_em = ? WHERE id = ?",
                    (self._now(), mem_id),
                )
            elif acao == "compartilhar":
                conn.execute(
                    "UPDATE ia_memoria SET escopo = 'COMPARTILHADO', atualizado_em = ? WHERE id = ?",
                    (self._now(), mem_id),
                )
            else:
                raise ValueError("Ação inválida. Use: aprovar, arquivar, excluir, restringir_admin ou compartilhar.")
            upd = conn.execute("SELECT * FROM ia_memoria WHERE id = ?", (mem_id,)).fetchone()
        return dict(upd) if upd else None

    def registrar_feedback_ia(
        self,
        chat_id: int,
        usuario_id: int,
        avaliacao: int,
        correcao: str,
        usuario_papel: str,
        username: str,
    ) -> dict:
        av = 1 if int(avaliacao) >= 0 else -1
        corr = sanitizar_texto(correcao, 800)
        agora = self._now()
        with self._write_lock, self.connect() as conn:
            msg = conn.execute(
                "SELECT * FROM agente_chat WHERE id = ? AND usuario_id = ?",
                (chat_id, usuario_id),
            ).fetchone()
            if not msg:
                raise ValueError("Mensagem de chat não encontrada para este usuário.")
            conn.execute(
                "INSERT INTO ia_feedback (chat_id, usuario_id, avaliacao, correcao, criado_em) VALUES (?, ?, ?, ?, ?)",
                (chat_id, usuario_id, av, corr, agora),
            )

        memoria_criada = None
        if corr:
            is_admin = str(usuario_papel).upper() == "ADMINISTRADOR"
            memoria_criada = self.salvar_memoria_ia(
                categoria="correcao_usuario",
                chave=f"correcao_chat_{chat_id}",
                conteudo=corr,
                fonte="feedback_admin" if is_admin else "feedback_usuario",
                escopo="COMPARTILHADO",
                status="ativo" if is_admin else "pendente_aprovacao",
                confianca=0.95 if is_admin else 0.75,
                criado_por=username,
            )
        return {"ok": True, "avaliacao": av, "memoria_criada": memoria_criada}

    def estatisticas_memoria_ia(self, incluir_admin_only: bool = False) -> dict:
        with self.connect() as conn:
            if incluir_admin_only:
                ativas = int(conn.execute("SELECT COUNT(*) FROM ia_memoria WHERE status = 'ativo'").fetchone()[0])
                pendentes = int(conn.execute("SELECT COUNT(*) FROM ia_memoria WHERE status = 'pendente_aprovacao'").fetchone()[0])
                admin_only = int(conn.execute("SELECT COUNT(*) FROM ia_memoria WHERE status = 'ativo' AND escopo = 'ADMIN_ONLY'").fetchone()[0])
            else:
                ativas = int(conn.execute("SELECT COUNT(*) FROM ia_memoria WHERE status = 'ativo' AND escopo = 'COMPARTILHADO'").fetchone()[0])
                pendentes = 0
                admin_only = 0
            positivos = int(conn.execute("SELECT COUNT(*) FROM ia_feedback WHERE avaliacao = 1").fetchone()[0])
            negativos = int(conn.execute("SELECT COUNT(*) FROM ia_feedback WHERE avaliacao = -1").fetchone()[0])
        return {
            "memorias_ativas": ativas,
            "memorias_pendentes": pendentes,
            "memorias_admin_only": admin_only,
            "feedback_positivo": positivos,
            "feedback_negativo": negativos,
        }

    def reforcar_memoria_ia(self, mem_id: int, positivo: bool = True) -> dict | None:
        """Reforça ou reduz a confiança de um conhecimento aprendido (aprendizado por reforço)."""
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM ia_memoria WHERE id = ?", (mem_id,)).fetchone()
            if not row:
                return None
            if positivo:
                conn.execute(
                    """
                    UPDATE ia_memoria
                    SET util_positivo = util_positivo + 1,
                        confianca = MIN(1.0, confianca + 0.05),
                        atualizado_em = ?
                    WHERE id = ?
                    """,
                    (self._now(), mem_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE ia_memoria
                    SET util_negativo = util_negativo + 1,
                        confianca = MAX(0.15, confianca - 0.12),
                        atualizado_em = ?
                    WHERE id = ?
                    """,
                    (self._now(), mem_id),
                )
            upd = conn.execute("SELECT * FROM ia_memoria WHERE id = ?", (mem_id,)).fetchone()
        return dict(upd) if upd else None

    # ------------------------------------------------------------------
    # IAs Colaboradoras (Multi-IA: Gemini, Groq, OpenRouter, OpenAI, Ollama Rede)
    # ------------------------------------------------------------------
    def salvar_colaborador_ia(self, dados: dict) -> dict:
        nome = sanitizar_texto(dados.get("nome", ""), 80)
        provedor = str(dados.get("provedor", "openai_compat")).strip().lower()
        base_url = sanitizar_texto(dados.get("base_url", ""), 260).rstrip("/")
        modelo = sanitizar_texto(dados.get("modelo", ""), 120)
        api_key = str(dados.get("api_key", "") or "").strip()
        especialidade = sanitizar_texto(dados.get("especialidade", "pesquisa_e_analise"), 60) or "pesquisa_e_analise"
        ativo = 1 if dados.get("ativo", True) else 0
        prioridade = max(1, min(100, int(dados.get("prioridade", 10) or 10)))

        if not nome or len(nome) < 2:
            raise ValueError("Informe um nome para a IA colaboradora (ex.: Gemini Flash ou Groq Llama).")
        if provedor not in ("gemini", "openai_compat", "ollama_remoto"):
            raise ValueError("Provedor inválido. Use: gemini, openai_compat ou ollama_remoto.")
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("URL base deve começar com http:// ou https://.")
        if not modelo:
            raise ValueError("Informe o nome do modelo da IA colaboradora.")

        agora = self._now()
        with self._write_lock, self.connect() as conn:
            existente = conn.execute("SELECT id, api_key FROM ia_colaboradores WHERE nome = ?", (nome,)).fetchone()
            # Se o admin atualizar sem reenviar a chave, preserva a chave salva
            chave_final = api_key if (api_key and not api_key.startswith("****")) else (existente["api_key"] if existente else "")
            if existente:
                conn.execute(
                    """
                    UPDATE ia_colaboradores
                    SET provedor = ?, base_url = ?, modelo = ?, api_key = ?,
                        especialidade = ?, ativo = ?, prioridade = ?, atualizado_em = ?
                    WHERE id = ?
                    """,
                    (provedor, base_url, modelo, chave_final, especialidade, ativo, prioridade, agora, existente["id"]),
                )
                cid = existente["id"]
            else:
                cur = conn.execute(
                    """
                    INSERT INTO ia_colaboradores (
                        nome, provedor, base_url, modelo, api_key, especialidade,
                        ativo, prioridade, criado_em, atualizado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (nome, provedor, base_url, modelo, chave_final, especialidade, ativo, prioridade, agora, agora),
                )
                cid = cur.lastrowid
            row = conn.execute("SELECT * FROM ia_colaboradores WHERE id = ?", (cid,)).fetchone()
        return self._mascarar_colaborador(dict(row))

    @staticmethod
    def _mascarar_colaborador(d: dict, incluir_chave_real: bool = False) -> dict:
        out = dict(d)
        chave = str(out.get("api_key") or "")
        out["tem_api_key"] = bool(chave)
        if not incluir_chave_real:
            out["api_key"] = f"****{chave[-4:]}" if len(chave) >= 4 else ("****" if chave else "")
        return out

    def listar_colaboradores_ia(self, *, apenas_ativos: bool = False, incluir_chave_real: bool = False) -> list[dict]:
        sql = "SELECT * FROM ia_colaboradores"
        if apenas_ativos:
            sql += " WHERE ativo = 1"
        sql += " ORDER BY prioridade ASC, id ASC"
        with self.connect() as conn:
            rows = conn.execute(sql).fetchall()
        return [self._mascarar_colaborador(dict(r), incluir_chave_real=incluir_chave_real) for r in rows]

    def obter_colaborador_ia(self, colab_id: int, *, incluir_chave_real: bool = False) -> dict:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM ia_colaboradores WHERE id = ?", (colab_id,)).fetchone()
        if not row:
            raise ValueError("IA colaboradora não encontrada.")
        return self._mascarar_colaborador(dict(row), incluir_chave_real=incluir_chave_real)

    def atualizar_status_colaborador_ia(self, colab_id: int, status: str, latencia_ms: int = 0) -> None:
        with self._write_lock, self.connect() as conn:
            conn.execute(
                "UPDATE ia_colaboradores SET ultimo_status = ?, ultima_latencia_ms = ?, atualizado_em = ? WHERE id = ?",
                (sanitizar_texto(status, 120), int(latencia_ms), self._now(), colab_id),
            )

    def excluir_colaborador_ia(self, colab_id: int) -> None:
        with self._write_lock, self.connect() as conn:
            conn.execute("DELETE FROM ia_colaboradores WHERE id = ?", (colab_id,))

    # ------------------------------------------------------------------
    # Histórico de Pesquisas Profundas (Valor & Acessibilidade Multi-IA)
    # ------------------------------------------------------------------
    def salvar_pesquisa_profunda(self, dados: dict) -> dict:
        agora = self._now()
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO ia_pesquisas_profundas (
                    usuario_id, consulta, objetivo, nivel_ia_pct, ias_utilizadas,
                    total_fontes, melhor_valor_json, melhor_acessibilidade_json,
                    ofertas_json, sintese_ia, aprendizados_gerados, duracao_ms, criado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dados.get("usuario_id"),
                    sanitizar_texto(dados.get("consulta", ""), 260),
                    sanitizar_texto(dados.get("objetivo", "valor_e_acessibilidade"), 60),
                    int(dados.get("nivel_ia_pct", 100)),
                    sanitizar_texto(dados.get("ias_utilizadas", ""), 240),
                    int(dados.get("total_fontes", 0)),
                    json.dumps(dados.get("melhor_valor") or {}, ensure_ascii=False),
                    json.dumps(dados.get("melhor_acessibilidade") or {}, ensure_ascii=False),
                    json.dumps(dados.get("ofertas") or [], ensure_ascii=False),
                    sanitizar_texto(dados.get("sintese_ia", ""), 5000),
                    int(dados.get("aprendizados_gerados", 0)),
                    int(dados.get("duracao_ms", 0)),
                    agora,
                ),
            )
            row = conn.execute("SELECT * FROM ia_pesquisas_profundas WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._deserializar_pesquisa_profunda(dict(row))

    @staticmethod
    def _deserializar_pesquisa_profunda(d: dict) -> dict:
        for campo_json, campo_out, padrao in (
            ("melhor_valor_json", "melhor_valor", {}),
            ("melhor_acessibilidade_json", "melhor_acessibilidade", {}),
            ("ofertas_json", "ofertas", []),
        ):
            try:
                d[campo_out] = json.loads(d.get(campo_json) or json.dumps(padrao))
            except json.JSONDecodeError:
                d[campo_out] = padrao
        return d

    def listar_pesquisas_profundas(self, *, apenas_usuario_id: int | None = None, limite: int = 20) -> list[dict]:
        with self.connect() as conn:
            if apenas_usuario_id is not None:
                rows = conn.execute(
                    "SELECT * FROM ia_pesquisas_profundas WHERE usuario_id = ? ORDER BY id DESC LIMIT ?",
                    (apenas_usuario_id, limite),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM ia_pesquisas_profundas ORDER BY id DESC LIMIT ?",
                    (limite,),
                ).fetchall()
        return [self._deserializar_pesquisa_profunda(dict(r)) for r in rows]

    # ------------------------------------------------------------------
    # Sincronização Offline -> Servidor (Idempotente por client_tx_id)
    # ------------------------------------------------------------------
    def sync_ja_processada(self, client_tx_id: str) -> dict | None:
        tx = sanitizar_texto(client_tx_id, 120)
        if not tx:
            return None
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM sync_transacoes WHERE client_tx_id = ?", (tx,)).fetchone()
        return dict(row) if row else None

    def registrar_sync_transacao(
        self,
        client_tx_id: str,
        usuario_id: int | None,
        tipo: str,
        recurso_id: int | None = None,
        criado_em_cliente: str = "",
    ) -> None:
        tx = sanitizar_texto(client_tx_id, 120)
        if not tx:
            return
        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO sync_transacoes (
                    client_tx_id, usuario_id, tipo, recurso_id, criado_em_cliente, recebido_em
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (tx, usuario_id, sanitizar_texto(tipo, 60), recurso_id, sanitizar_texto(criado_em_cliente, 40), self._now()),
            )

    # ------------------------------------------------------------------
    # Projetos de Reconstrução 3D por Imagens / Vídeos (Estúdio 3D)
    # ------------------------------------------------------------------
    def pasta_recon3d_projeto(self, projeto_id: int) -> Path:
        pasta = self.db_path.parent / "recon3d_projetos" / f"proj_{int(projeto_id)}"
        pasta.mkdir(parents=True, exist_ok=True)
        return pasta

    @staticmethod
    def _deserializar_recon3d(row_dict: dict) -> dict:
        d = dict(row_dict)
        mapa = (
            ("arquivos_json", "arquivos", []),
            ("medidas_json", "medidas", {}),
            ("analise_json", "analise", {}),
            ("validacao_3mf_json", "validacao_3mf", {}),
            ("problemas_json", "problemas", []),
            ("simulacao_params_json", "simulacao_params", {}),
            ("simulacao_json", "simulacao", {}),
            ("historico_edicoes_json", "historico_edicoes", []),
        )
        for src, dst, pad in mapa:
            try:
                d[dst] = json.loads(d.get(src) or json.dumps(pad))
            except json.JSONDecodeError:
                d[dst] = pad
        return d

    def criar_recon3d_projeto(
        self,
        usuario_id: int,
        username: str,
        nome: str,
        *,
        modo_uso: str = "visual",
        observacoes: str = "",
        medidas: dict | None = None,
    ) -> dict:
        nome_limpo = sanitizar_texto(nome or "Objeto Reconstruído 3D", 120) or "Objeto Reconstruído 3D"
        modo = str(modo_uso or "visual").lower()
        if modo not in ("visual", "funcional", "reposicao", "parcial", "modificado"):
            modo = "visual"
        agora = self._now()
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO recon3d_projetos (
                    usuario_id, username, nome, modo_uso, observacoes,
                    medidas_json, criado_em, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    usuario_id,
                    sanitizar_texto(username, 60),
                    nome_limpo,
                    modo,
                    sanitizar_texto(observacoes, 1000),
                    json.dumps(medidas or {}, ensure_ascii=False),
                    agora,
                    agora,
                ),
            )
            row = conn.execute("SELECT * FROM recon3d_projetos WHERE id = ?", (cur.lastrowid,)).fetchone()
        self.pasta_recon3d_projeto(int(row["id"]))
        return self._deserializar_recon3d(dict(row))

    def obter_recon3d_projeto(self, projeto_id: int) -> dict:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM recon3d_projetos WHERE id = ?", (int(projeto_id),)).fetchone()
        if not row:
            raise ValueError("Projeto de reconstrução 3D não encontrado.")
        return self._deserializar_recon3d(dict(row))

    def listar_recon3d_projetos(self, *, apenas_usuario_id: int | None = None, limite: int = 50) -> list[dict]:
        with self.connect() as conn:
            if apenas_usuario_id is not None:
                rows = conn.execute(
                    "SELECT * FROM recon3d_projetos WHERE usuario_id = ? ORDER BY id DESC LIMIT ?",
                    (apenas_usuario_id, limite),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM recon3d_projetos ORDER BY id DESC LIMIT ?",
                    (limite,),
                ).fetchall()
        return [self._deserializar_recon3d(dict(r)) for r in rows]

    def atualizar_recon3d_projeto(self, projeto_id: int, **campos: Any) -> dict:
        permitidos = {
            "nome", "modo_uso", "observacoes", "status", "progresso_pct", "etapa_atual",
            "erro_msg", "arquivos_json", "medidas_json", "analise_json",
            "modelo_stl_arquivo", "modelo_original_stl", "arquivo_3mf", "validacao_3mf_json",
            "qualidade", "problemas_json", "simulacao_params_json", "simulacao_json",
            "historico_edicoes_json", "aprovado_por", "aprovado_em",
        }
        sets: list[str] = []
        vals: list[Any] = []
        for k, v in campos.items():
            if k not in permitidos:
                continue
            if k.endswith("_json") and not isinstance(v, str):
                v = json.dumps(v, ensure_ascii=False)
            sets.append(f"{k} = ?")
            vals.append(v)
        sets.append("atualizado_em = ?")
        vals.append(self._now())
        vals.append(int(projeto_id))
        with self._write_lock, self.connect() as conn:
            conn.execute(f"UPDATE recon3d_projetos SET {', '.join(sets)} WHERE id = ?", vals)
            row = conn.execute("SELECT * FROM recon3d_projetos WHERE id = ?", (int(projeto_id),)).fetchone()
            if not row:
                raise ValueError("Projeto de reconstrução 3D não encontrado.")
        return self._deserializar_recon3d(dict(row))

    def salvar_relatorio(self, tipo: str, titulo: str, resumo: str, conteudo_md: str, gerado_por: str, modelo_ia: str = "") -> dict:
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO relatorios (tipo, titulo, resumo, conteudo_md, gerado_por, modelo_ia, criado_em)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (tipo, titulo, resumo, conteudo_md, gerado_por, modelo_ia, self._now()),
            )
            row = conn.execute("SELECT * FROM relatorios WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def listar_relatorios(self, limite: int = 30) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM relatorios ORDER BY id DESC LIMIT ?", (limite,)).fetchall()
        return [dict(r) for r in rows]

    def listar_automacoes(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM automacoes ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def atualizar_automacao(self, chave_tarefa: str, *, ativa: bool | None = None, intervalo_minutos: int | None = None) -> dict:
        campos, vals = [], []
        if ativa is not None:
            campos.append("ativa = ?")
            vals.append(1 if ativa else 0)
        if intervalo_minutos is not None:
            iv = max(5, min(43200, int(intervalo_minutos)))
            campos.append("intervalo_minutos = ?")
            vals.append(iv)
        if not campos:
            raise ValueError("Informe 'ativa' ou 'intervalo_minutos'.")
        vals.append(chave_tarefa)
        with self._write_lock, self.connect() as conn:
            conn.execute(f"UPDATE automacoes SET {', '.join(campos)} WHERE chave_tarefa = ?", vals)
            row = conn.execute("SELECT * FROM automacoes WHERE chave_tarefa = ?", (chave_tarefa,)).fetchone()
            if not row:
                raise ValueError("Automação não encontrada.")
        return dict(row)

    def registrar_execucao_automacao(self, chave_tarefa: str, status: str, resumo: str) -> None:
        agora_dt = datetime.now()
        agora = agora_dt.strftime("%Y-%m-%d %H:%M:%S")
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT intervalo_minutos FROM automacoes WHERE chave_tarefa = ?", (chave_tarefa,)).fetchone()
            intervalo = int(row["intervalo_minutos"]) if row else 1440
            prox = (agora_dt + timedelta(minutes=intervalo)).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                """
                UPDATE automacoes
                SET ultima_execucao = ?, proxima_execucao = ?, ultimo_status = ?, ultimo_resumo = ?
                WHERE chave_tarefa = ?
                """,
                (agora, prox, status, sanitizar_texto(resumo, 260), chave_tarefa),
            )

    def resumo_dashboard(self, usuario_id: int) -> dict:
        with self.connect() as conn:
            vendas_agg = conn.execute(
                """
                SELECT COALESCE(SUM(receita_total), 0) AS faturamento,
                       COALESCE(SUM(lucro_total), 0) AS lucro,
                       COALESCE(SUM(custo_unitario * quantidade), 0) AS custo,
                       COUNT(*) AS total_vendas,
                       COALESCE(SUM(quantidade), 0) AS total_unidades
                FROM vendas
                """
            ).fetchone()
            top_produtos = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, nome, canal, preco_venda, custo_total, lucro_liquido, margem_pct, rentabilidade_hora FROM produtos WHERE ativo = 1 ORDER BY lucro_liquido DESC LIMIT 6"
                ).fetchall()
            ]
            top_filamentos = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, tipo_material, nome_produto, marca, peso_g, preco_anunciado, preco_por_kg, fornecedor, link_compra, economia_estimada, consultado_em
                    FROM filamentos_pesquisas
                    WHERE preco_por_kg IS NOT NULL
                    ORDER BY preco_por_kg ASC, id DESC LIMIT 6
                    """
                ).fetchall()
            ]
            oportunidades = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, nome, categoria, preco_sugerido, lucro_estimado, margem_estimada, classificacao, tipo_evidencia, criado_em FROM radar_oportunidades ORDER BY id DESC LIMIT 6"
                ).fetchall()
            ]
            atividades = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, tipo_tarefa, status, resumo, status_aprovacao, criado_em FROM agente_historico ORDER BY id DESC LIMIT 6"
                ).fetchall()
            ]
            nao_lidas = int(
                conn.execute(
                    "SELECT COUNT(*) FROM notificacoes WHERE lida = 0 AND (usuario_id IS NULL OR usuario_id = ?)",
                    (usuario_id,),
                ).fetchone()[0]
            )
            notifs_importantes = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, categoria, prioridade, titulo, descricao, link_detalhe, lida, criado_em
                    FROM notificacoes
                    WHERE (usuario_id IS NULL OR usuario_id = ?)
                    ORDER BY lida ASC, id DESC LIMIT 6
                    """,
                    (usuario_id,),
                ).fetchall()
            ]
            total_produtos = int(conn.execute("SELECT COUNT(*) FROM produtos WHERE ativo = 1").fetchone()[0])
            pendentes_aprovacao = int(
                conn.execute("SELECT COUNT(*) FROM agente_historico WHERE status_aprovacao = 'pendente'").fetchone()[0]
            )
            vendas_por_dia = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT substr(data_venda, 1, 10) AS dia,
                           ROUND(SUM(receita_total), 2) AS receita,
                           ROUND(SUM(lucro_total), 2) AS lucro
                    FROM vendas
                    GROUP BY substr(data_venda, 1, 10)
                    ORDER BY dia DESC LIMIT 10
                    """
                ).fetchall()
            ]

        fat = float(vendas_agg["faturamento"])
        luc = float(vendas_agg["lucro"])
        custo = float(vendas_agg["custo"])
        margem_media = round((luc / fat * 100.0) if fat > 0 else 0.0, 1)

        return {
            "kpis": {
                "faturamento": round(fat, 2),
                "lucro_liquido": round(luc, 2),
                "custo_producao": round(custo, 2),
                "margem_media_pct": margem_media,
                "total_vendas": int(vendas_agg["total_vendas"]),
                "total_unidades": int(vendas_agg["total_unidades"]),
                "total_produtos": total_produtos,
                "notificacoes_nao_lidas": nao_lidas,
                "recomendacoes_pendentes": pendentes_aprovacao,
            },
            "top_produtos": top_produtos,
            "top_filamentos": top_filamentos,
            "oportunidades": oportunidades,
            "atividades_agente": atividades,
            "notificacoes_recentes": notifs_importantes,
            "vendas_por_dia": list(reversed(vendas_por_dia)),
        }

    # ------------------------------------------------------------------
    # Backup Online Consistente e Restauração
    # ------------------------------------------------------------------
    def criar_backup(self, motivo: str = "manual") -> dict:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        tag = "".join(c for c in motivo if c.isalnum() or c in ("-", "_"))[:24] or "manual"
        destino = self.backup_dir / f"plataforma_3d_{ts}_{tag}.db"
        with self._write_lock:
            src = self.connect()
            try:
                dst = sqlite3.connect(str(destino))
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            finally:
                src.close()

            # Retenção de backups antigos
            retencao = int(self.get_config("backups_retencao", 14) or 14)
            arquivos = sorted(self.backup_dir.glob("plataforma_3d_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
            for antigo in arquivos[retencao:]:
                try:
                    antigo.unlink()
                except OSError:
                    pass

        return {
            "arquivo": destino.name,
            "caminho": str(destino),
            "tamanho_bytes": destino.stat().st_size,
            "criado_em": self._now(),
        }

    def listar_backups(self) -> list[dict]:
        itens = []
        for p in sorted(self.backup_dir.glob("plataforma_3d_*.db"), key=lambda x: x.stat().st_mtime, reverse=True):
            st = p.stat()
            itens.append({
                "arquivo": p.name,
                "tamanho_bytes": st.st_size,
                "criado_em": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })
        return itens

    def restaurar_backup(self, nome_arquivo: str) -> dict:
        if "/" in nome_arquivo or "\\" in nome_arquivo or ".." in nome_arquivo:
            raise ValueError("Nome de arquivo de backup inválido.")
        origem = (self.backup_dir / nome_arquivo).resolve()
        if origem.parent != self.backup_dir.resolve() or not origem.exists():
            raise ValueError("Backup não encontrado.")

        # Cria backup de segurança antes de restaurar
        seguranca = self.criar_backup("pre_restore")
        with self._write_lock:
            src = sqlite3.connect(str(origem))
            try:
                dst = self.connect()
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            finally:
                src.close()
        return {"restaurado": origem.name, "backup_seguranca": seguranca["arquivo"]}

    # ------------------------------------------------------------------
    # Biblioteca de Modelos do Estúdio 3D (metadados SQLite + arquivos locais)
    # ------------------------------------------------------------------
    def pasta_modelos_3d(self) -> Path:
        pasta = self.db_path.parent / "modelos_3d"
        pasta.mkdir(parents=True, exist_ok=True)
        return pasta

    def salvar_modelo_estudio(
        self,
        *,
        usuario_id: int | None,
        nome: str,
        categoria: str,
        formato: str,
        conteudo_bytes: bytes,
        analise: dict,
    ) -> dict:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        slug = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in nome.lower())[:40] or "modelo"
        ext = "obj" if formato.lower() == "obj" else "stl"
        arquivo_nome = f"{ts}_{slug}.{ext}"
        destino = self.pasta_modelos_3d() / arquivo_nome
        destino.write_bytes(conteudo_bytes)

        agora = self._now()
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO estudio_modelos (
                    usuario_id, nome, categoria, arquivo_nome, formato, tamanho_bytes,
                    triangulos, dim_x_mm, dim_y_mm, dim_z_mm, volume_cm3,
                    peso_estimado_g, tempo_estimado_h, material, impressora, criado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    usuario_id,
                    sanitizar_texto(nome, 140),
                    sanitizar_texto(categoria or "Personalizado", 60),
                    arquivo_nome,
                    ext,
                    len(conteudo_bytes),
                    int(analise.get("triangulos", 0)),
                    float(analise.get("dim_x_mm", 0)),
                    float(analise.get("dim_y_mm", 0)),
                    float(analise.get("dim_z_mm", 0)),
                    float(analise.get("volume_solido_cm3", 0)),
                    float(analise.get("peso_estimado_g", 0)),
                    float(analise.get("tempo_estimado_h", 0)),
                    sanitizar_texto(analise.get("material", "PLA"), 20),
                    sanitizar_texto(analise.get("impressora", "anycubic_kobra_x"), 50),
                    agora,
                ),
            )
            row = conn.execute("SELECT * FROM estudio_modelos WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def listar_modelos_estudio(self, limite: int = 100) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM estudio_modelos ORDER BY id DESC LIMIT ?", (limite,)).fetchall()
        return [dict(r) for r in rows]

    def obter_modelo_estudio(self, modelo_id: int) -> tuple[dict, bytes]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM estudio_modelos WHERE id = ?", (modelo_id,)).fetchone()
        if not row:
            raise ValueError("Modelo 3D não encontrado na biblioteca.")
        arq = (self.pasta_modelos_3d() / row["arquivo_nome"]).resolve()
        if arq.parent != self.pasta_modelos_3d().resolve() or not arq.exists():
            raise ValueError("Arquivo físico do modelo não encontrado no servidor.")
        return dict(row), arq.read_bytes()

    def excluir_modelo_estudio(self, modelo_id: int) -> None:
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT arquivo_nome FROM estudio_modelos WHERE id = ?", (modelo_id,)).fetchone()
            if not row:
                raise ValueError("Modelo 3D não encontrado.")
            conn.execute("DELETE FROM estudio_modelos WHERE id = ?", (modelo_id,))
        arq = (self.pasta_modelos_3d() / row["arquivo_nome"]).resolve()
        if arq.parent == self.pasta_modelos_3d().resolve() and arq.exists():
            try:
                arq.unlink()
            except OSError:
                pass
