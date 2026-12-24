# -*- coding: utf-8 -*-
"""
Banco de Dados SQLite Persistente (modo WAL) + Isolamento Multiusuário + 2FA +
Criptografia de Segredos em Repouso + Auditoria Imutável + Backup Completo ZIP + LGPD.
Armazena fisicamente no computador servidor todos os usuários, sessões, produtos,
filamentos, fornecedores, pesquisas, preços históricos, vendas, relatórios,
notificações, histórico/chat do agente IA, compartilhamentos, monitoramento de produção,
configurações, automações e auditoria.
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import threading
from typing import Any
import zipfile

from .security import (
    LIMITES_PADRAO_POR_PAPEL,
    SecretVault,
    eh_superadmin,
    gerar_codigos_recuperacao,
    gerar_csrf_token,
    gerar_segredo_totp,
    gerar_token_sessao,
    gerar_uri_totp,
    hash_senha,
    hash_token,
    obter_limites_usuario,
    obter_permissoes_usuario,
    pode_inspecionar_todos,
    sanitizar_detalhes_auditoria,
    sanitizar_texto,
    validar_email,
    validar_papel,
    validar_status_conta,
    validar_username,
    verificar_codigo_totp,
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
    Diretório PERSISTENTE de dados (banco SQLite, modelos 3D, projetos e backups).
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
    "lgpd_retencao_logs_dias": 365,
    "politica_compartilhamento": "proprietario_ou_admin",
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
    """Camada de acesso ao SQLite thread-safe em modo WAL com isolamento multiusuário."""

    def __init__(self, db_path: Path | None = None, backup_dir: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else DB_PATH
        self.backup_dir = Path(backup_dir) if backup_dir else BACKUP_DIR
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self.vault = SecretVault(self.db_path.parent / ".p3d_master.key")
        self._init_schema()
        self._migrar_seguranca_v360()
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

    @staticmethod
    def _colunas_tabela(conn: sqlite3.Connection, tabela: str) -> set[str]:
        rows = conn.execute(f"PRAGMA table_info({tabela})").fetchall()
        return {str(r["name"]) for r in rows}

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
                    papel TEXT NOT NULL CHECK (papel IN ('SUPERADMINISTRADOR', 'ADMINISTRADOR', 'OPERADOR', 'USUARIO', 'CONSULTA')),
                    ativo INTEGER NOT NULL DEFAULT 1,
                    status_conta TEXT NOT NULL DEFAULT 'ativo' CHECK (status_conta IN ('ativo', 'bloqueado', 'suspenso', 'excluido')),
                    precisa_trocar_senha INTEGER NOT NULL DEFAULT 0,
                    tentativas_falhas INTEGER NOT NULL DEFAULT 0,
                    bloqueado_ate TEXT,
                    permissoes_json TEXT NOT NULL DEFAULT '{}',
                    limites_json TEXT NOT NULL DEFAULT '{}',
                    totp_secret_enc TEXT DEFAULT '',
                    totp_ativo INTEGER NOT NULL DEFAULT 0,
                    totp_codigos_hash_json TEXT NOT NULL DEFAULT '[]',
                    lgpd_aceite_em TEXT DEFAULT '',
                    excluido_em TEXT,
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
                    excluido_em TEXT,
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
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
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
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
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
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    categoria TEXT NOT NULL DEFAULT 'geral',
                    chave TEXT NOT NULL,
                    conteudo TEXT NOT NULL,
                    fonte TEXT NOT NULL DEFAULT 'sistema',
                    escopo TEXT NOT NULL DEFAULT 'COMPARTILHADO'
                        CHECK (escopo IN ('ADMIN_ONLY', 'COMPARTILHADO', 'PRIVADO_USUARIO')),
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
                    excluido_em TEXT,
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
                    resultado TEXT NOT NULL DEFAULT 'ok',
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
                    excluido_em TEXT,
                    criado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS compartilhamentos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recurso_tipo TEXT NOT NULL CHECK (recurso_tipo IN ('produto', 'modelo_3d', 'recon3d')),
                    recurso_id INTEGER NOT NULL,
                    proprietario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                    destinatario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                    permissao TEXT NOT NULL DEFAULT 'leitura' CHECK (permissao IN ('leitura', 'edicao')),
                    criado_por TEXT NOT NULL,
                    criado_em TEXT NOT NULL,
                    UNIQUE(recurso_tipo, recurso_id, destinatario_id)
                );
                CREATE INDEX IF NOT EXISTS idx_compart_dest ON compartilhamentos(destinatario_id, recurso_tipo);

                CREATE TABLE IF NOT EXISTS historico_acessos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    username TEXT NOT NULL DEFAULT '',
                    evento TEXT NOT NULL,
                    ip TEXT DEFAULT '',
                    user_agent TEXT DEFAULT '',
                    resultado TEXT NOT NULL DEFAULT 'ok',
                    suspeito INTEGER NOT NULL DEFAULT 0,
                    detalhes TEXT DEFAULT '',
                    criado_em TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_acessos_data ON historico_acessos(criado_em DESC);

                CREATE TABLE IF NOT EXISTS producao_eventos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    username TEXT NOT NULL DEFAULT '',
                    tipo_operacao TEXT NOT NULL,
                    categoria TEXT NOT NULL DEFAULT 'geral',
                    recurso_tipo TEXT DEFAULT '',
                    recurso_id INTEGER,
                    titulo TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'concluido',
                    detalhes TEXT DEFAULT '',
                    criado_em TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_prod_ev_user ON producao_eventos(usuario_id, criado_em DESC);
                """
            )

    def _migrar_seguranca_v360(self) -> None:
        """
        Migração NÃO-DESTRUTIVA de bancos pré-v3.6.0 para suportar:
        - SUPERADMINISTRADOR + USUARIO + status_conta + permissoes_json + limites_json + 2FA TOTP + LGPD
        - Soft-delete (excluido_em) em produtos, estudio_modelos e recon3d_projetos
        - Colunas usuario_id em relatorios/agente_historico/ia_memoria e resultado em logs_auditoria
        - Criptografia em repouso de chaves API existentes
        Preserva 100% das contas, senhas, projetos, modelos e históricos existentes!
        """
        with self._write_lock:
            conn = self.connect()
            try:
                # 1. Verifica se a tabela usuarios precisa migrar o CHECK constraint de papel
                row_ddl = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='usuarios'"
                ).fetchone()
                ddl = str(row_ddl["sql"] if row_ddl else "")
                if "SUPERADMINISTRADOR" not in ddl:
                    conn.execute("PRAGMA foreign_keys=OFF")
                    cols_old = self._colunas_tabela(conn, "usuarios")
                    conn.execute(
                        """
                        CREATE TABLE usuarios_v360 (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            username TEXT NOT NULL UNIQUE,
                            email TEXT NOT NULL UNIQUE,
                            nome_completo TEXT NOT NULL,
                            senha_hash TEXT NOT NULL,
                            papel TEXT NOT NULL CHECK (papel IN ('SUPERADMINISTRADOR', 'ADMINISTRADOR', 'OPERADOR', 'USUARIO', 'CONSULTA')),
                            ativo INTEGER NOT NULL DEFAULT 1,
                            status_conta TEXT NOT NULL DEFAULT 'ativo' CHECK (status_conta IN ('ativo', 'bloqueado', 'suspenso', 'excluido')),
                            precisa_trocar_senha INTEGER NOT NULL DEFAULT 0,
                            tentativas_falhas INTEGER NOT NULL DEFAULT 0,
                            bloqueado_ate TEXT,
                            permissoes_json TEXT NOT NULL DEFAULT '{}',
                            limites_json TEXT NOT NULL DEFAULT '{}',
                            totp_secret_enc TEXT DEFAULT '',
                            totp_ativo INTEGER NOT NULL DEFAULT 0,
                            totp_codigos_hash_json TEXT NOT NULL DEFAULT '[]',
                            lgpd_aceite_em TEXT DEFAULT '',
                            excluido_em TEXT,
                            criado_em TEXT NOT NULL,
                            ultimo_login TEXT
                        )
                        """
                    )
                    rows_u = conn.execute("SELECT * FROM usuarios ORDER BY id ASC").fetchall()
                    ja_promoveu = False
                    for u in rows_u:
                        ud = dict(u)
                        papel_novo = str(ud.get("papel") or "OPERADOR").upper()
                        if papel_novo == "ADMINISTRADOR" and not ja_promoveu:
                            papel_novo = "SUPERADMINISTRADOR"
                            ja_promoveu = True
                        status_c = str(ud.get("status_conta") or ("ativo" if ud.get("ativo", 1) else "bloqueado"))
                        conn.execute(
                            """
                            INSERT INTO usuarios_v360 (
                                id, username, email, nome_completo, senha_hash, papel, ativo, status_conta,
                                precisa_trocar_senha, tentativas_falhas, bloqueado_ate,
                                permissoes_json, limites_json, totp_secret_enc, totp_ativo,
                                totp_codigos_hash_json, lgpd_aceite_em, excluido_em, criado_em, ultimo_login
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                ud["id"], ud["username"], ud["email"], ud["nome_completo"], ud["senha_hash"],
                                papel_novo, int(ud.get("ativo", 1)), status_c,
                                int(ud.get("precisa_trocar_senha", 0)), int(ud.get("tentativas_falhas", 0)),
                                ud.get("bloqueado_ate"),
                                ud.get("permissoes_json", "{}") if "permissoes_json" in cols_old else "{}",
                                ud.get("limites_json", "{}") if "limites_json" in cols_old else "{}",
                                ud.get("totp_secret_enc", "") if "totp_secret_enc" in cols_old else "",
                                int(ud.get("totp_ativo", 0)) if "totp_ativo" in cols_old else 0,
                                ud.get("totp_codigos_hash_json", "[]") if "totp_codigos_hash_json" in cols_old else "[]",
                                ud.get("lgpd_aceite_em", "") if "lgpd_aceite_em" in cols_old else "",
                                ud.get("excluido_em") if "excluido_em" in cols_old else None,
                                ud["criado_em"], ud.get("ultimo_login"),
                            ),
                        )
                    conn.execute("DROP TABLE usuarios")
                    conn.execute("ALTER TABLE usuarios_v360 RENAME TO usuarios")
                    conn.commit()
                    conn.execute("PRAGMA foreign_keys=ON")

                # 2. Garante que se existem usuários e nenhum SUPERADMINISTRADOR, promove o 1º ADMINISTRADOR
                tot_u = int(conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0])
                tot_sa = int(conn.execute("SELECT COUNT(*) FROM usuarios WHERE papel = 'SUPERADMINISTRADOR'").fetchone()[0])
                if tot_u > 0 and tot_sa == 0:
                    adm = conn.execute(
                        "SELECT id FROM usuarios WHERE papel = 'ADMINISTRADOR' ORDER BY id ASC LIMIT 1"
                    ).fetchone()
                    if adm:
                        conn.execute("UPDATE usuarios SET papel = 'SUPERADMINISTRADOR' WHERE id = ?", (adm["id"],))
                        conn.commit()

                # 3. Migra ia_memoria se não tiver PRIVADO_USUARIO ou usuario_id
                row_mem_ddl = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='ia_memoria'"
                ).fetchone()
                mem_ddl = str(row_mem_ddl["sql"] if row_mem_ddl else "")
                if "PRIVADO_USUARIO" not in mem_ddl:
                    conn.execute("PRAGMA foreign_keys=OFF")
                    cols_m = self._colunas_tabela(conn, "ia_memoria")
                    conn.execute(
                        """
                        CREATE TABLE ia_memoria_v360 (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                            categoria TEXT NOT NULL DEFAULT 'geral',
                            chave TEXT NOT NULL,
                            conteudo TEXT NOT NULL,
                            fonte TEXT NOT NULL DEFAULT 'sistema',
                            escopo TEXT NOT NULL DEFAULT 'COMPARTILHADO'
                                CHECK (escopo IN ('ADMIN_ONLY', 'COMPARTILHADO', 'PRIVADO_USUARIO')),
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
                        )
                        """
                    )
                    old_rows = conn.execute("SELECT * FROM ia_memoria").fetchall()
                    for r in old_rows:
                        d = dict(r)
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO ia_memoria_v360 (
                                id, usuario_id, categoria, chave, conteudo, fonte, escopo, status,
                                confianca, acessos, util_positivo, util_negativo, criado_por, criado_em, atualizado_em
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                d["id"], d.get("usuario_id") if "usuario_id" in cols_m else None,
                                d["categoria"], d["chave"], d["conteudo"], d["fonte"], d["escopo"], d["status"],
                                d["confianca"], d["acessos"], d["util_positivo"], d["util_negativo"],
                                d["criado_por"], d["criado_em"], d["atualizado_em"],
                            ),
                        )
                    conn.execute("DROP TABLE ia_memoria")
                    conn.execute("ALTER TABLE ia_memoria_v360 RENAME TO ia_memoria")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_ia_memoria_status ON ia_memoria(status, escopo, atualizado_em DESC)")
                    conn.commit()
                    conn.execute("PRAGMA foreign_keys=ON")

                # 4. Adiciona colunas incrementais de forma segura (idempotente)
                alteracoes = [
                    ("produtos", "excluido_em", "TEXT"),
                    ("estudio_modelos", "excluido_em", "TEXT"),
                    ("recon3d_projetos", "excluido_em", "TEXT"),
                    ("relatorios", "usuario_id", "INTEGER REFERENCES usuarios(id) ON DELETE SET NULL"),
                    ("agente_historico", "usuario_id", "INTEGER REFERENCES usuarios(id) ON DELETE SET NULL"),
                    ("logs_auditoria", "resultado", "TEXT NOT NULL DEFAULT 'ok'"),
                ]
                for tab, col, definicao in alteracoes:
                    if col not in self._colunas_tabela(conn, tab):
                        conn.execute(f"ALTER TABLE {tab} ADD COLUMN {col} {definicao}")
                conn.commit()

                # 5. Criptografa em repouso qualquer chave de API legada em ia_colaboradores
                colabs = conn.execute("SELECT id, api_key FROM ia_colaboradores WHERE api_key != ''").fetchall()
                for c in colabs:
                    chave = str(c["api_key"] or "")
                    if chave and not chave.startswith("enc1$"):
                        conn.execute(
                            "UPDATE ia_colaboradores SET api_key = ? WHERE id = ?",
                            (self.vault.criptografar(chave), c["id"]),
                        )
                conn.commit()
            finally:
                conn.close()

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
                    "INSERT OR IGNORE INTO automacoes (nome, chave_tarefa, ativa, intervalo_minutos) VALUES (?, ?, ?, ?)",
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
                    sa = conn.execute("SELECT id FROM usuarios WHERE papel = 'SUPERADMINISTRADOR' LIMIT 1").fetchone()
                    owner_id = int(sa["id"]) if sa else None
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
                                usuario_id, nome, categoria, descricao, canal, custo_total, preco_venda,
                                lucro_liquido, margem_pct, criado_em, atualizado_em
                            ) VALUES (?, ?, 'Importado', 'Importado do histórico legado', ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (owner_id, nome, canal, custo, preco, lucro, margem, dt, dt),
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
    # Usuários, Superadmin, 2FA (TOTP), Sessões e Acessos
    # ------------------------------------------------------------------
    @staticmethod
    def _serializar_usuario(row: sqlite3.Row | dict) -> dict[str, Any]:
        d = dict(row)
        try:
            perms = json.loads(d.get("permissoes_json") or "{}")
            if not isinstance(perms, dict):
                perms = {}
        except json.JSONDecodeError:
            perms = {}
        try:
            lims = json.loads(d.get("limites_json") or "{}")
            if not isinstance(lims, dict):
                lims = {}
        except json.JSONDecodeError:
            lims = {}
        out = {
            "id": d["id"],
            "username": d["username"],
            "email": d["email"],
            "nome_completo": d["nome_completo"],
            "papel": d["papel"],
            "ativo": bool(d.get("ativo", 1)),
            "status_conta": d.get("status_conta") or ("ativo" if d.get("ativo", 1) else "bloqueado"),
            "precisa_trocar_senha": bool(d.get("precisa_trocar_senha", 0)),
            "tentativas_falhas": int(d.get("tentativas_falhas") or 0),
            "bloqueado_ate": d.get("bloqueado_ate"),
            "permissoes": perms,
            "limites": obter_limites_usuario({"papel": d["papel"], "limites": lims}),
            "totp_ativo": bool(d.get("totp_ativo", 0)),
            "lgpd_aceite_em": d.get("lgpd_aceite_em") or "",
            "excluido_em": d.get("excluido_em"),
            "criado_em": d.get("criado_em"),
            "ultimo_login": d.get("ultimo_login"),
        }
        out["permissoes_efetivas"] = sorted(obter_permissoes_usuario(out))
        return out

    def contar_usuarios(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM usuarios WHERE excluido_em IS NULL").fetchone()[0])

    def obter_usuario_por_id(self, usuario_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM usuarios WHERE id = ?", (int(usuario_id),)).fetchone()
        return self._serializar_usuario(row) if row else None

    def criar_usuario(
        self,
        username: str,
        email: str,
        nome_completo: str,
        senha: str,
        papel: str = "USUARIO",
        *,
        precisa_trocar_senha: bool = False,
        permissoes: dict | None = None,
        limites: dict | None = None,
        criador: dict | None = None,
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
            if p == "SUPERADMINISTRADOR":
                ja_existe_sa = int(conn.execute(
                    "SELECT COUNT(*) FROM usuarios WHERE papel = 'SUPERADMINISTRADOR' AND excluido_em IS NULL"
                ).fetchone()[0])
                if ja_existe_sa > 0:
                    raise ValueError(
                        "Somente o proprietário principal pode ter a conta SUPERADMINISTRADOR."
                    )
            if p == "ADMINISTRADOR" and criador is not None and not eh_superadmin(criador):
                raise PermissionError("Somente o SUPERADMINISTRADOR pode criar contas de ADMINISTRADOR.")

            perms_json = json.dumps(permissoes if isinstance(permissoes, dict) else {}, ensure_ascii=False)
            lim_pad = dict(LIMITES_PADRAO_POR_PAPEL.get(p, LIMITES_PADRAO_POR_PAPEL["USUARIO"]))
            if isinstance(limites, dict):
                for k in ("max_armazenamento_mb", "max_tarefas_dia"):
                    if k in limites and limites[k] is not None:
                        lim_pad[k] = max(1, int(limites[k]))
            lim_json = json.dumps(lim_pad, ensure_ascii=False)

            try:
                cur = conn.execute(
                    """
                    INSERT INTO usuarios (
                        username, email, nome_completo, senha_hash, papel, ativo, status_conta,
                        precisa_trocar_senha, permissoes_json, limites_json, criado_em
                    ) VALUES (?, ?, ?, ?, ?, 1, 'ativo', ?, ?, ?, ?)
                    """,
                    (u, e, n, s_hash, p, 1 if precisa_trocar_senha else 0, perms_json, lim_json, agora),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("Nome de usuário ou e-mail já cadastrado.") from exc
            row = conn.execute("SELECT * FROM usuarios WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._serializar_usuario(row)

    def _registrar_acesso_conn(
        self,
        conn: sqlite3.Connection,
        usuario_id: int | None,
        username: str,
        evento: str,
        ip: str,
        user_agent: str,
        resultado: str,
        suspeito: bool = False,
        detalhes: str = "",
    ) -> None:
        conn.execute(
            """
            INSERT INTO historico_acessos (
                usuario_id, username, evento, ip, user_agent, resultado, suspeito, detalhes, criado_em
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                usuario_id,
                sanitizar_texto(username, 64),
                sanitizar_texto(evento, 60),
                sanitizar_texto(ip, 64),
                sanitizar_texto(user_agent, 200),
                sanitizar_texto(resultado, 30),
                1 if suspeito else 0,
                sanitizar_detalhes_auditoria(detalhes, 300),
                self._now(),
            ),
        )

    def autenticar(
        self,
        login_id: str,
        senha: str,
        ip: str = "",
        user_agent: str = "",
        totp_codigo: str = "",
    ) -> dict:
        ident = str(login_id or "").strip().lower()
        if not ident or not senha:
            raise ValueError("Informe usuário/e-mail e senha.")

        with self._write_lock, self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM usuarios WHERE username = ? OR email = ?",
                (ident, ident),
            ).fetchone()
            if not row:
                self._registrar_auditoria_conn(conn, None, ident, "login_falhou", "auth", ip, "Usuário inexistente", resultado="negado")
                self._registrar_acesso_conn(conn, None, ident, "login", ip, user_agent, "negado", True, "Usuário inexistente")
                conn.commit()
                raise ValueError("Usuário ou senha inválidos.")

            status_c = str(row["status_conta"] or ("ativo" if row["ativo"] else "bloqueado"))
            if row["excluido_em"] or status_c == "excluido":
                self._registrar_auditoria_conn(conn, row["id"], row["username"], "login_bloqueado", "auth", ip, "Conta excluída", resultado="negado")
                self._registrar_acesso_conn(conn, row["id"], row["username"], "login", ip, user_agent, "negado", True, "Conta excluída")
                conn.commit()
                raise ValueError("Esta conta foi encerrada. Procure o SUPERADMINISTRADOR.")

            if not row["ativo"] or status_c in ("bloqueado", "suspenso"):
                msg_st = "Conta suspensa temporariamente." if status_c == "suspenso" else "Conta bloqueada ou desativada."
                self._registrar_auditoria_conn(conn, row["id"], row["username"], "login_bloqueado", "auth", ip, msg_st, resultado="negado")
                self._registrar_acesso_conn(conn, row["id"], row["username"], "login", ip, user_agent, "negado", True, msg_st)
                conn.commit()
                raise ValueError(f"{msg_st} Procure o SUPERADMINISTRADOR.")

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
                suspeito = tentativas >= 3
                det = f"Senha inválida ({tentativas}/{MAX_LOGIN_TENTATIVAS})"
                self._registrar_auditoria_conn(conn, row["id"], row["username"], "login_falhou", "auth", ip, det, resultado="negado")
                self._registrar_acesso_conn(conn, row["id"], row["username"], "login", ip, user_agent, "negado", suspeito, det)
                if novo_bloq:
                    # Alerta de segurança para o SUPERADMINISTRADOR
                    sa = conn.execute("SELECT id FROM usuarios WHERE papel = 'SUPERADMINISTRADOR' LIMIT 1").fetchone()
                    if sa:
                        conn.execute(
                            """
                            INSERT INTO notificacoes (usuario_id, categoria, prioridade, titulo, descricao, link_detalhe, lida, criado_em)
                            VALUES (?, 'seguranca', 'alta', ?, ?, '#auditoria', 0, ?)
                            """,
                            (
                                sa["id"],
                                f"Tentativas excessivas de login: {row['username']}",
                                f"Conta bloqueada temporariamente por {BLOQUEIO_MINUTOS} min após {tentativas} tentativas falhas do IP {ip}.",
                                self._now(),
                            ),
                        )
                conn.commit()
                if novo_bloq:
                    raise ValueError(f"Conta bloqueada por {BLOQUEIO_MINUTOS} minutos após {MAX_LOGIN_TENTATIVAS} tentativas inválidas.")
                raise ValueError("Usuário ou senha inválidos.")

            # Verificação 2FA (TOTP RFC 6238 ou código de recuperação único)
            if int(row["totp_ativo"] or 0) == 1 and row["totp_secret_enc"]:
                cod_in = str(totp_codigo or "").strip()
                if not cod_in:
                    conn.commit()
                    return {
                        "requer_2fa": True,
                        "mensagem": "Autenticação de dois fatores (2FA) ativa. Informe o código de 6 dígitos do aplicativo autenticador ou um código de recuperação.",
                    }
                segredo = self.vault.descriptografar(row["totp_secret_enc"])
                ok_2fa = verificar_codigo_totp(segredo, cod_in, window=1)
                usou_rec = False
                if not ok_2fa:
                    # Tenta código de recuperação de uso único
                    try:
                        hashes_rec = json.loads(row["totp_codigos_hash_json"] or "[]")
                    except json.JSONDecodeError:
                        hashes_rec = []
                    h_cand = hash_token(cod_in.upper().replace("-", "").replace(" ", ""))
                    if h_cand in hashes_rec:
                        ok_2fa = True
                        usou_rec = True
                        hashes_rec.remove(h_cand)
                        conn.execute(
                            "UPDATE usuarios SET totp_codigos_hash_json = ? WHERE id = ?",
                            (json.dumps(hashes_rec), row["id"]),
                        )
                if not ok_2fa:
                    self._registrar_auditoria_conn(conn, row["id"], row["username"], "login_2fa_falhou", "auth", ip, "Código 2FA inválido", resultado="negado")
                    self._registrar_acesso_conn(conn, row["id"], row["username"], "login_2fa", ip, user_agent, "negado", True, "Código 2FA inválido")
                    conn.commit()
                    raise ValueError("Código 2FA inválido ou expirado.")
                if usou_rec:
                    self._registrar_auditoria_conn(conn, row["id"], row["username"], "login_2fa_recuperacao", "auth", ip, "Código de recuperação utilizado", resultado="ok")

            # Detecta login de IP novo/incomum para sinalização transparente
            ips_previos = [
                r["ip"] for r in conn.execute(
                    "SELECT DISTINCT ip FROM historico_acessos WHERE usuario_id = ? AND resultado = 'ok' ORDER BY id DESC LIMIT 10",
                    (row["id"],),
                ).fetchall()
            ]
            ip_novo = bool(ips_previos and ip and ip not in ips_previos)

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
            det_ok = "Sessão iniciada (IP novo)" if ip_novo else "Sessão iniciada"
            self._registrar_auditoria_conn(conn, row["id"], row["username"], "login_sucesso", "auth", ip, det_ok, resultado="ok")
            self._registrar_acesso_conn(conn, row["id"], row["username"], "login", ip, user_agent, "ok", ip_novo, det_ok)
            user_ser = self._serializar_usuario(row)
            return {
                "requer_2fa": False,
                "token": token_cookie,
                "csrf_token": csrf,
                "usuario": user_ser,
            }

    def obter_sessao(self, token_cookie: str) -> dict | None:
        if not token_cookie:
            return None
        th = hash_token(token_cookie)
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT s.id AS sessao_id, s.csrf_token, s.expira_em, s.ip AS sessao_ip, s.criado_em AS sessao_criada_em,
                       u.*
                FROM sessoes s
                JOIN usuarios u ON u.id = s.usuario_id
                WHERE s.token_hash = ?
                """,
                (th,),
            ).fetchone()
        if not row:
            return None
        status_c = str(row["status_conta"] or ("ativo" if row["ativo"] else "bloqueado"))
        if not row["ativo"] or status_c != "ativo" or row["excluido_em"]:
            self.encerrar_sessao(token_cookie)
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
            "usuario": self._serializar_usuario(row),
        }

    def encerrar_sessao(self, token_cookie: str) -> None:
        if not token_cookie:
            return
        with self._write_lock, self.connect() as conn:
            conn.execute("DELETE FROM sessoes WHERE token_hash = ?", (hash_token(token_cookie),))

    def encerrar_sessao_por_id(self, sessao_id: int) -> bool:
        with self._write_lock, self.connect() as conn:
            cur = conn.execute("DELETE FROM sessoes WHERE id = ?", (int(sessao_id),))
            return cur.rowcount > 0

    def invalidar_sessoes_usuario(self, usuario_id: int) -> int:
        with self._write_lock, self.connect() as conn:
            cur = conn.execute("DELETE FROM sessoes WHERE usuario_id = ?", (int(usuario_id),))
            return int(cur.rowcount)

    def listar_sessoes_ativas(self, usuario_id: int | None = None) -> list[dict]:
        agora = self._now()
        with self.connect() as conn:
            if usuario_id is not None:
                rows = conn.execute(
                    """
                    SELECT s.id, s.usuario_id, u.username, u.nome_completo, u.papel, s.ip, s.user_agent, s.criado_em, s.expira_em
                    FROM sessoes s
                    JOIN usuarios u ON u.id = s.usuario_id
                    WHERE s.usuario_id = ? AND s.expira_em > ?
                    ORDER BY s.id DESC
                    """,
                    (int(usuario_id), agora),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT s.id, s.usuario_id, u.username, u.nome_completo, u.papel, s.ip, s.user_agent, s.criado_em, s.expira_em
                    FROM sessoes s
                    JOIN usuarios u ON u.id = s.usuario_id
                    WHERE s.expira_em > ?
                    ORDER BY s.id DESC
                    """,
                    (agora,),
                ).fetchall()
        return [dict(r) for r in rows]

    # ---- 2FA TOTP (Setup, Ativação e Desativação) ----
    def iniciar_configuracao_2fa(self, usuario_id: int) -> dict[str, Any]:
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT id, username, totp_ativo FROM usuarios WHERE id = ?", (int(usuario_id),)).fetchone()
            if not row:
                raise ValueError("Usuário não encontrado.")
            segredo = gerar_segredo_totp()
            codigos, hashes = gerar_codigos_recuperacao(8)
            conn.execute(
                """
                UPDATE usuarios
                SET totp_secret_enc = ?, totp_ativo = 0, totp_codigos_hash_json = ?
                WHERE id = ?
                """,
                (self.vault.criptografar(segredo), json.dumps(hashes), int(usuario_id)),
            )
        return {
            "segredo": segredo,
            "otpauth_uri": gerar_uri_totp(row["username"], segredo),
            "codigos_recuperacao": codigos,
            "instrucao": "Adicione o segredo no Google Authenticator, Authy ou Bitwarden e confirme com o código de 6 dígitos.",
        }

    def confirmar_ativacao_2fa(self, usuario_id: int, codigo: str) -> dict[str, Any]:
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT totp_secret_enc FROM usuarios WHERE id = ?", (int(usuario_id),)).fetchone()
            if not row or not row["totp_secret_enc"]:
                raise ValueError("Inicie a configuração do 2FA antes de confirmar.")
            segredo = self.vault.descriptografar(row["totp_secret_enc"])
            if not verificar_codigo_totp(segredo, codigo, window=1):
                raise ValueError("Código 2FA incorreto. Verifique o horário do celular e tente novamente.")
            conn.execute("UPDATE usuarios SET totp_ativo = 1 WHERE id = ?", (int(usuario_id),))
        return {"ok": True, "totp_ativo": True}

    def desativar_2fa(self, usuario_id: int) -> dict[str, Any]:
        with self._write_lock, self.connect() as conn:
            conn.execute(
                "UPDATE usuarios SET totp_ativo = 0, totp_secret_enc = '', totp_codigos_hash_json = '[]' WHERE id = ?",
                (int(usuario_id),),
            )
        return {"ok": True, "totp_ativo": False}

    def registrar_aceite_lgpd(self, usuario_id: int) -> str:
        agora = self._now()
        with self._write_lock, self.connect() as conn:
            conn.execute("UPDATE usuarios SET lgpd_aceite_em = ? WHERE id = ?", (agora, int(usuario_id)))
        return agora

    def listar_usuarios(self, *, incluir_excluidos: bool = False) -> list[dict]:
        with self.connect() as conn:
            if incluir_excluidos:
                rows = conn.execute("SELECT * FROM usuarios ORDER BY id ASC").fetchall()
            else:
                rows = conn.execute("SELECT * FROM usuarios WHERE excluido_em IS NULL ORDER BY id ASC").fetchall()
        return [self._serializar_usuario(r) for r in rows]

    def atualizar_usuario(
        self,
        usuario_id: int,
        *,
        executor: dict | None = None,
        nome_completo: str | None = None,
        email: str | None = None,
        papel: str | None = None,
        ativo: bool | None = None,
        status_conta: str | None = None,
        nova_senha: str | None = None,
        desbloquear: bool = False,
        precisa_trocar_senha: bool | None = None,
        permissoes: dict | None = None,
        limites: dict | None = None,
        excluir_reversivel: bool | None = None,
    ) -> dict:
        with self._write_lock, self.connect() as conn:
            alvo = conn.execute("SELECT * FROM usuarios WHERE id = ?", (int(usuario_id),)).fetchone()
            if not alvo:
                raise ValueError("Usuário não encontrado.")

            alvo_eh_sa = str(alvo["papel"]).upper() == "SUPERADMINISTRADOR"
            exec_eh_sa = executor is None or eh_superadmin(executor)
            exec_proprio = executor is not None and int(executor["id"]) == int(usuario_id)

            # PROTEÇÃO ABSOLUTA DO PROPRIETÁRIO (SUPERADMINISTRADOR)
            if alvo_eh_sa and not exec_eh_sa:
                raise PermissionError("Nenhum usuário pode alterar a conta, permissões ou configurações do SUPERADMINISTRADOR.")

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
                p_novo = validar_papel(papel)
                if alvo_eh_sa and p_novo != "SUPERADMINISTRADOR":
                    raise ValueError("Não é permitido rebaixar a conta principal de SUPERADMINISTRADOR.")
                if p_novo == "SUPERADMINISTRADOR" and not alvo_eh_sa:
                    raise ValueError("Somente o proprietário principal pode ter o perfil SUPERADMINISTRADOR.")
                if p_novo == "ADMINISTRADOR" and not exec_eh_sa:
                    raise PermissionError("Somente o SUPERADMINISTRADOR pode atribuir o perfil ADMINISTRADOR.")
                campos.append("papel = ?")
                valores.append(p_novo)
            if status_conta is not None:
                sc = validar_status_conta(status_conta)
                if alvo_eh_sa and sc != "ativo":
                    raise ValueError("Não é permitido bloquear, suspender ou excluir a conta do SUPERADMINISTRADOR.")
                campos.append("status_conta = ?")
                valores.append(sc)
                campos.append("ativo = ?")
                valores.append(1 if sc == "ativo" else 0)
                if sc == "excluido":
                    campos.append("excluido_em = ?")
                    valores.append(self._now())
                else:
                    campos.append("excluido_em = NULL")
                if sc != "ativo":
                    invalidar_sessoes = True
            elif ativo is not None:
                if alvo_eh_sa and not ativo:
                    raise ValueError("Não é permitido desativar a conta do SUPERADMINISTRADOR.")
                campos.append("ativo = ?")
                valores.append(1 if ativo else 0)
                campos.append("status_conta = ?")
                valores.append("ativo" if ativo else "bloqueado")
                if not ativo:
                    invalidar_sessoes = True

            if excluir_reversivel is True:
                if alvo_eh_sa:
                    raise ValueError("Não é permitido excluir a conta do SUPERADMINISTRADOR.")
                campos.append("ativo = 0")
                campos.append("status_conta = 'excluido'")
                campos.append("excluido_em = ?")
                valores.append(self._now())
                invalidar_sessoes = True
            elif excluir_reversivel is False:
                campos.append("ativo = 1")
                campos.append("status_conta = 'ativo'")
                campos.append("excluido_em = NULL")

            if nova_senha is not None and nova_senha != "":
                campos.append("senha_hash = ?")
                valores.append(hash_senha(nova_senha))
                campos.append("tentativas_falhas = 0")
                campos.append("bloqueado_ate = NULL")
                invalidar_sessoes = True

            if desbloquear:
                campos.append("tentativas_falhas = 0")
                campos.append("bloqueado_ate = NULL")
                if alvo["status_conta"] in ("bloqueado", "suspenso") and not alvo["excluido_em"]:
                    campos.append("ativo = 1")
                    campos.append("status_conta = 'ativo'")

            if precisa_trocar_senha is not None:
                campos.append("precisa_trocar_senha = ?")
                valores.append(1 if precisa_trocar_senha else 0)

            if permissoes is not None:
                if not exec_eh_sa:
                    raise PermissionError("Somente o SUPERADMINISTRADOR pode editar permissões individuais.")
                if not isinstance(permissoes, dict):
                    raise ValueError("Permissões devem ser enviadas em formato de objeto.")
                campos.append("permissoes_json = ?")
                valores.append(json.dumps(permissoes, ensure_ascii=False))

            if limites is not None:
                if not exec_eh_sa:
                    raise PermissionError("Somente o SUPERADMINISTRADOR pode definir limites de uso.")
                if not isinstance(limites, dict):
                    raise ValueError("Limites inválidos.")
                lim_ok = {}
                for k in ("max_armazenamento_mb", "max_tarefas_dia"):
                    if k in limites and limites[k] is not None:
                        lim_ok[k] = max(1, int(limites[k]))
                campos.append("limites_json = ?")
                valores.append(json.dumps(lim_ok, ensure_ascii=False))

            if not campos:
                raise ValueError("Nenhuma alteração informada.")

            if alvo_eh_sa and not exec_proprio and not exec_eh_sa:
                raise PermissionError("Acesso negado.")

            valores.append(int(usuario_id))
            try:
                conn.execute(f"UPDATE usuarios SET {', '.join(campos)} WHERE id = ?", valores)
            except sqlite3.IntegrityError as exc:
                raise ValueError("E-mail já está em uso por outro usuário.") from exc
            if invalidar_sessoes:
                conn.execute("DELETE FROM sessoes WHERE usuario_id = ?", (int(usuario_id),))
            row = conn.execute("SELECT * FROM usuarios WHERE id = ?", (int(usuario_id),)).fetchone()
        return self._serializar_usuario(row)

    # ------------------------------------------------------------------
    # Auditoria, Histórico de Acessos, Produção e Notificações
    # ------------------------------------------------------------------
    def _registrar_auditoria_conn(
        self,
        conn: sqlite3.Connection,
        usuario_id: int | None,
        username: str,
        acao: str,
        recurso: str,
        ip: str,
        detalhes: str,
        resultado: str = "ok",
    ) -> None:
        conn.execute(
            """
            INSERT INTO logs_auditoria (usuario_id, username, acao, recurso, resultado, ip, detalhes, criado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                usuario_id,
                sanitizar_texto(username, 64),
                sanitizar_texto(acao, 80),
                sanitizar_texto(recurso, 80),
                sanitizar_texto(resultado, 24),
                sanitizar_texto(ip, 64),
                sanitizar_detalhes_auditoria(detalhes, 400),
                self._now(),
            ),
        )

    def registrar_auditoria(
        self,
        usuario_id: int | None,
        username: str,
        acao: str,
        recurso: str,
        ip: str = "",
        detalhes: str = "",
        *,
        resultado: str = "ok",
    ) -> None:
        with self._write_lock, self.connect() as conn:
            self._registrar_auditoria_conn(conn, usuario_id, username, acao, recurso, ip, detalhes, resultado=resultado)

    def listar_auditoria(
        self,
        *,
        limite: int = 120,
        username: str = "",
        acao: str = "",
        resultado: str = "",
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if username:
            clauses.append("LOWER(username) LIKE ?")
            params.append(f"%{username.strip().lower()}%")
        if acao:
            clauses.append("LOWER(acao) LIKE ?")
            params.append(f"%{acao.strip().lower()}%")
        if resultado:
            clauses.append("LOWER(resultado) = ?")
            params.append(resultado.strip().lower())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limite))
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM logs_auditoria {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def listar_historico_acessos(self, *, usuario_id: int | None = None, apenas_suspeitos: bool = False, limite: int = 100) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if usuario_id is not None:
            clauses.append("usuario_id = ?")
            params.append(int(usuario_id))
        if apenas_suspeitos:
            clauses.append("suspeito = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limite))
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM historico_acessos {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def registrar_evento_producao(
        self,
        usuario_id: int | None,
        username: str,
        tipo_operacao: str,
        *,
        categoria: str = "geral",
        recurso_tipo: str = "",
        recurso_id: int | None = None,
        titulo: str = "",
        status: str = "concluido",
        detalhes: str = "",
    ) -> int:
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO producao_eventos (
                    usuario_id, username, tipo_operacao, categoria, recurso_tipo,
                    recurso_id, titulo, status, detalhes, criado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    usuario_id,
                    sanitizar_texto(username, 64),
                    sanitizar_texto(tipo_operacao, 60),
                    sanitizar_texto(categoria, 40),
                    sanitizar_texto(recurso_tipo, 40),
                    recurso_id,
                    sanitizar_texto(titulo, 160),
                    sanitizar_texto(status, 40),
                    sanitizar_detalhes_auditoria(detalhes, 300),
                    self._now(),
                ),
            )
            return int(cur.lastrowid)

    def listar_producao(
        self,
        *,
        usuario_id: int | None = None,
        categoria: str = "",
        tipo_operacao: str = "",
        data_inicio: str = "",
        data_fim: str = "",
        limite: int = 120,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[Any] = []
        if usuario_id is not None:
            clauses.append("usuario_id = ?")
            params.append(int(usuario_id))
        if categoria:
            clauses.append("LOWER(categoria) = ?")
            params.append(categoria.strip().lower())
        if tipo_operacao:
            clauses.append("LOWER(tipo_operacao) = ?")
            params.append(tipo_operacao.strip().lower())
        if data_inicio:
            clauses.append("criado_em >= ?")
            params.append(f"{data_inicio.strip()} 00:00:00")
        if data_fim:
            clauses.append("criado_em <= ?")
            params.append(f"{data_fim.strip()} 23:59:59")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limite))
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM producao_eventos {where} ORDER BY id DESC LIMIT ?",
                params,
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
                conn.execute(
                    "UPDATE notificacoes SET lida = 1 WHERE id = ? AND (usuario_id IS NULL OR usuario_id = ?)",
                    (int(notif_id), usuario_id),
                )
            else:
                conn.execute(
                    "UPDATE notificacoes SET lida = 1 WHERE usuario_id IS NULL OR usuario_id = ?",
                    (usuario_id,),
                )

    # ------------------------------------------------------------------
    # Compartilhamento Explícito + Controle de Propriedade (Anti-IDOR)
    # ------------------------------------------------------------------
    def compartilhar_recurso(
        self,
        recurso_tipo: str,
        recurso_id: int,
        proprietario_id: int,
        destinatario_id: int,
        *,
        permissao: str = "leitura",
        criado_por: str = "",
    ) -> dict:
        if recurso_tipo not in ("produto", "modelo_3d", "recon3d"):
            raise ValueError("Tipo de recurso inválido para compartilhamento.")
        if int(proprietario_id) == int(destinatario_id):
            raise ValueError("Não é necessário compartilhar um recurso com o próprio proprietário.")
        perm = "edicao" if str(permissao).lower() == "edicao" else "leitura"
        agora = self._now()
        with self._write_lock, self.connect() as conn:
            dest = conn.execute("SELECT id, username FROM usuarios WHERE id = ? AND excluido_em IS NULL", (int(destinatario_id),)).fetchone()
            if not dest:
                raise ValueError("Usuário destinatário não encontrado.")
            conn.execute(
                """
                INSERT INTO compartilhamentos (
                    recurso_tipo, recurso_id, proprietario_id, destinatario_id, permissao, criado_por, criado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(recurso_tipo, recurso_id, destinatario_id) DO UPDATE SET
                    permissao = excluded.permissao,
                    criado_por = excluded.criado_por,
                    criado_em = excluded.criado_em
                """,
                (recurso_tipo, int(recurso_id), int(proprietario_id), int(destinatario_id), perm, sanitizar_texto(criado_por, 64), agora),
            )
            row = conn.execute(
                "SELECT * FROM compartilhamentos WHERE recurso_tipo = ? AND recurso_id = ? AND destinatario_id = ?",
                (recurso_tipo, int(recurso_id), int(destinatario_id)),
            ).fetchone()
        return dict(row)

    def revogar_compartilhamento(self, compartilhamento_id: int, usuario: dict) -> bool:
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM compartilhamentos WHERE id = ?", (int(compartilhamento_id),)).fetchone()
            if not row:
                raise ValueError("Compartilhamento não encontrado.")
            if not pode_inspecionar_todos(usuario) and int(row["proprietario_id"]) != int(usuario["id"]):
                raise PermissionError("Sem permissão para revogar este compartilhamento.")
            cur = conn.execute("DELETE FROM compartilhamentos WHERE id = ?", (int(compartilhamento_id),))
            return cur.rowcount > 0

    def listar_compartilhamentos(self, *, usuario_id: int | None = None, ver_todos: bool = False) -> list[dict]:
        with self.connect() as conn:
            if ver_todos:
                rows = conn.execute(
                    """
                    SELECT c.*, u1.username AS proprietario_username, u2.username AS destinatario_username
                    FROM compartilhamentos c
                    JOIN usuarios u1 ON u1.id = c.proprietario_id
                    JOIN usuarios u2 ON u2.id = c.destinatario_id
                    ORDER BY c.id DESC LIMIT 200
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT c.*, u1.username AS proprietario_username, u2.username AS destinatario_username
                    FROM compartilhamentos c
                    JOIN usuarios u1 ON u1.id = c.proprietario_id
                    JOIN usuarios u2 ON u2.id = c.destinatario_id
                    WHERE c.proprietario_id = ? OR c.destinatario_id = ?
                    ORDER BY c.id DESC LIMIT 200
                    """,
                    (int(usuario_id or 0), int(usuario_id or 0)),
                ).fetchall()
        return [dict(r) for r in rows]

    def usuario_pode_acessar_recurso(
        self,
        usuario: dict,
        recurso_tipo: str,
        recurso_id: int,
        proprietario_id: int | None,
        *,
        exigir_escrita: bool = False,
    ) -> bool:
        """
        Validação centralizada Anti-IDOR no backend:
        - SUPERADMINISTRADOR / Admin com `producao.monitorar` pode consultar (e Superadmin pode administrar).
        - Proprietário sempre tem acesso total ao seu próprio recurso.
        - Outros usuários SOMENTE se existir registro explícito em `compartilhamentos`!
        """
        if eh_superadmin(usuario):
            return True
        if not exigir_escrita and pode_inspecionar_todos(usuario):
            return True
        if proprietario_id is not None and int(proprietario_id) == int(usuario["id"]):
            return True
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT permissao FROM compartilhamentos
                WHERE recurso_tipo = ? AND recurso_id = ? AND destinatario_id = ?
                """,
                (recurso_tipo, int(recurso_id), int(usuario["id"])),
            ).fetchone()
        if not row:
            return False
        if exigir_escrita:
            return row["permissao"] == "edicao"
        return True

    # ------------------------------------------------------------------
    # Cotas de Armazenamento e Tarefas por Usuário
    # ------------------------------------------------------------------
    def calcular_armazenamento_usuario_mb(self, usuario_id: int) -> float:
        total_bytes = 0
        with self.connect() as conn:
            row_m = conn.execute(
                "SELECT COALESCE(SUM(tamanho_bytes), 0) AS b FROM estudio_modelos WHERE usuario_id = ? AND excluido_em IS NULL",
                (int(usuario_id),),
            ).fetchone()
            total_bytes += int(row_m["b"] or 0)
            proj_ids = [
                int(r["id"]) for r in conn.execute(
                    "SELECT id FROM recon3d_projetos WHERE usuario_id = ? AND excluido_em IS NULL",
                    (int(usuario_id),),
                ).fetchall()
            ]
        for pid in proj_ids:
            pasta = self.db_path.parent / "recon3d_projetos" / f"proj_{pid}"
            if pasta.is_dir():
                for f in pasta.rglob("*"):
                    if f.is_file():
                        try:
                            total_bytes += f.stat().st_size
                        except OSError:
                            pass
        return round(total_bytes / (1024.0 * 1024.0), 2)

    def contar_tarefas_hoje_usuario(self, usuario_id: int) -> int:
        hoje = datetime.now().strftime("%Y-%m-%d")
        with self.connect() as conn:
            c = conn.execute(
                "SELECT COUNT(*) FROM producao_eventos WHERE usuario_id = ? AND criado_em >= ?",
                (int(usuario_id), f"{hoje} 00:00:00"),
            ).fetchone()[0]
        return int(c)

    # ------------------------------------------------------------------
    # Produtos e Vendas (Estritamente Isolados por Usuário + Soft-Delete)
    # ------------------------------------------------------------------
    def obter_produto(self, produto_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM produtos WHERE id = ?", (int(produto_id),)).fetchone()
        return dict(row) if row else None

    def salvar_produto(self, dados: dict, usuario_id: int | None = None, *, usuario: dict | None = None) -> dict:
        agora = self._now()
        pid = dados.get("id")
        with self._write_lock, self.connect() as conn:
            if pid:
                existente = conn.execute("SELECT * FROM produtos WHERE id = ?", (int(pid),)).fetchone()
                if not existente:
                    raise ValueError("Produto não encontrado.")
                if usuario is not None and not self.usuario_pode_acessar_recurso(
                    usuario, "produto", int(pid), existente["usuario_id"], exigir_escrita=True
                ):
                    raise PermissionError("Sem permissão para alterar produto de outro usuário.")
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

    def listar_produtos(
        self,
        *,
        usuario_id: int | None = None,
        ver_todos: bool = False,
        limite: int = 200,
    ) -> list[dict]:
        with self.connect() as conn:
            if ver_todos:
                rows = conn.execute(
                    """
                    SELECT p.*, COALESCE(u.username, '') AS proprietario_username
                    FROM produtos p
                    LEFT JOIN usuarios u ON u.id = p.usuario_id
                    WHERE p.ativo = 1 AND p.excluido_em IS NULL
                    ORDER BY p.atualizado_em DESC, p.id DESC LIMIT ?
                    """,
                    (limite,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT DISTINCT p.*, COALESCE(u.username, '') AS proprietario_username
                    FROM produtos p
                    LEFT JOIN usuarios u ON u.id = p.usuario_id
                    LEFT JOIN compartilhamentos c
                      ON c.recurso_tipo = 'produto' AND c.recurso_id = p.id AND c.destinatario_id = ?
                    WHERE p.ativo = 1 AND p.excluido_em IS NULL
                      AND (p.usuario_id = ? OR c.id IS NOT NULL)
                    ORDER BY p.atualizado_em DESC, p.id DESC LIMIT ?
                    """,
                    (int(usuario_id or 0), int(usuario_id or 0), limite),
                ).fetchall()
        return [dict(r) for r in rows]

    def excluir_produto(self, produto_id: int, *, usuario: dict | None = None, definitivo: bool = False) -> None:
        agora = self._now()
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM produtos WHERE id = ?", (int(produto_id),)).fetchone()
            if not row:
                raise ValueError("Produto não encontrado.")
            if usuario is not None and not eh_superadmin(usuario) and int(row["usuario_id"] or 0) != int(usuario["id"]):
                raise PermissionError("Você não pode excluir produtos de outro usuário.")
            if definitivo:
                conn.execute("DELETE FROM produtos WHERE id = ?", (int(produto_id),))
            else:
                conn.execute(
                    "UPDATE produtos SET ativo = 0, excluido_em = ?, atualizado_em = ? WHERE id = ?",
                    (agora, agora, int(produto_id)),
                )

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

    def listar_vendas(
        self,
        *,
        usuario_id: int | None = None,
        ver_todos: bool = False,
        limite: int = 100,
    ) -> list[dict]:
        with self.connect() as conn:
            if ver_todos:
                rows = conn.execute(
                    """
                    SELECT v.*, COALESCE(u.username, '') AS proprietario_username
                    FROM vendas v
                    LEFT JOIN usuarios u ON u.id = v.usuario_id
                    ORDER BY v.data_venda DESC, v.id DESC LIMIT ?
                    """,
                    (limite,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM vendas WHERE usuario_id = ? ORDER BY data_venda DESC, id DESC LIMIT ?",
                    (int(usuario_id or 0), limite),
                ).fetchall()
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
        usuario_id: int | None = None,
    ) -> int:
        status_ap = "pendente" if requer_aprovacao else "informativa"
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO agente_historico (
                    usuario_id, tipo_tarefa, status, resumo, detalhes, recomendacao,
                    requer_aprovacao, status_aprovacao, modelo_ia, duracao_ms, criado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    usuario_id,
                    tipo_tarefa,
                    status,
                    sanitizar_texto(resumo, 260),
                    sanitizar_detalhes_auditoria(detalhes, 2000),
                    sanitizar_texto(recomendacao, 1000),
                    1 if requer_aprovacao else 0,
                    status_ap,
                    sanitizar_texto(modelo_ia, 80),
                    int(duracao_ms),
                    self._now(),
                ),
            )
            return int(cur.lastrowid)

    def listar_atividades_agente(self, *, usuario_id: int | None = None, ver_todos: bool = True, limite: int = 60) -> list[dict]:
        with self.connect() as conn:
            if ver_todos:
                rows = conn.execute("SELECT * FROM agente_historico ORDER BY id DESC LIMIT ?", (limite,)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM agente_historico WHERE usuario_id = ? ORDER BY id DESC LIMIT ?",
                    (int(usuario_id or 0), limite),
                ).fetchall()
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
    # Memória Persistente e Aprendizado Contínuo da IA (RAG Isolado por Conta)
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
        usuario_id: int | None = None,
    ) -> dict:
        cat = sanitizar_texto(categoria or "geral", 40).lower()
        ch = sanitizar_texto(chave or "fato", 120).lower()
        txt = sanitizar_texto(conteudo, 1200)
        if not txt or len(txt) < 4:
            raise ValueError("Conteúdo do aprendizado deve ter pelo menos 4 caracteres.")
        esc_up = str(escopo).upper()
        if esc_up not in ("ADMIN_ONLY", "COMPARTILHADO", "PRIVADO_USUARIO"):
            esc_up = "COMPARTILHADO"
        st = status if status in ("ativo", "pendente_aprovacao", "arquivado") else "ativo"
        conf = max(0.1, min(1.0, float(confianca)))
        agora = self._now()

        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO ia_memoria (
                    usuario_id, categoria, chave, conteudo, fonte, escopo, status,
                    confianca, criado_por, criado_em, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(categoria, chave, escopo) DO UPDATE SET
                    usuario_id = COALESCE(excluded.usuario_id, ia_memoria.usuario_id),
                    conteudo = excluded.conteudo,
                    fonte = excluded.fonte,
                    status = excluded.status,
                    confianca = MIN(1.0, MAX(ia_memoria.confianca, excluded.confianca)),
                    criado_por = excluded.criado_por,
                    atualizado_em = excluded.atualizado_em
                """,
                (usuario_id, cat, ch, txt, sanitizar_texto(fonte, 80), esc_up, st, conf, sanitizar_texto(criado_por, 60), agora, agora),
            )
            row = conn.execute(
                "SELECT * FROM ia_memoria WHERE categoria = ? AND chave = ? AND escopo = ?",
                (cat, ch, esc_up),
            ).fetchone()
        return dict(row)

    def listar_memorias_ia(
        self,
        *,
        incluir_admin_only: bool = False,
        incluir_pendentes: bool = False,
        usuario_id: int | None = None,
        categoria: str = "",
        limite: int = 80,
    ) -> list[dict]:
        wheres = []
        params: list[Any] = []
        if incluir_admin_only:
            wheres.append("escopo IN ('ADMIN_ONLY', 'COMPARTILHADO', 'PRIVADO_USUARIO')")
        elif usuario_id is not None:
            wheres.append("(escopo = 'COMPARTILHADO' OR (escopo = 'PRIVADO_USUARIO' AND usuario_id = ?))")
            params.append(int(usuario_id))
        else:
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
        usuario_id: int | None = None,
        limite: int = 6,
    ) -> list[dict]:
        """Recuperação local (RAG) isolada por conta + relevância lexical + confiança."""
        candidatas = self.listar_memorias_ia(
            incluir_admin_only=incluir_admin_only,
            incluir_pendentes=False,
            usuario_id=usuario_id,
            limite=250,
        )
        if not candidatas:
            return []
        q_tokens = set(self._normalizar_tokens(consulta))
        ranqueadas: list[tuple[float, dict]] = []
        for idx, mem in enumerate(candidatas):
            m_tokens = set(self._normalizar_tokens(f"{mem['categoria']} {mem['chave']} {mem['conteudo']}"))
            inter = len(q_tokens & m_tokens) if q_tokens else 0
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
                conn.execute("UPDATE ia_memoria SET status = 'ativo', atualizado_em = ? WHERE id = ?", (self._now(), mem_id))
            elif acao == "arquivar":
                conn.execute("UPDATE ia_memoria SET status = 'arquivado', atualizado_em = ? WHERE id = ?", (self._now(), mem_id))
            elif acao == "restringir_admin":
                conn.execute("UPDATE ia_memoria SET escopo = 'ADMIN_ONLY', atualizado_em = ? WHERE id = ?", (self._now(), mem_id))
            elif acao == "compartilhar":
                conn.execute("UPDATE ia_memoria SET escopo = 'COMPARTILHADO', atualizado_em = ? WHERE id = ?", (self._now(), mem_id))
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
            is_admin = eh_superadmin(usuario_papel)
            memoria_criada = self.salvar_memoria_ia(
                categoria="correcao_usuario",
                chave=f"correcao_chat_{chat_id}",
                conteudo=corr,
                fonte="feedback_admin" if is_admin else "feedback_usuario",
                escopo="COMPARTILHADO" if is_admin else "PRIVADO_USUARIO",
                status="ativo" if is_admin else "pendente_aprovacao",
                confianca=0.95 if is_admin else 0.75,
                criado_por=username,
                usuario_id=usuario_id,
            )
        return {"ok": True, "avaliacao": av, "memoria_criada": memoria_criada}

    def estatisticas_memoria_ia(self, incluir_admin_only: bool = False, usuario_id: int | None = None) -> dict:
        with self.connect() as conn:
            if incluir_admin_only:
                ativas = int(conn.execute("SELECT COUNT(*) FROM ia_memoria WHERE status = 'ativo'").fetchone()[0])
                pendentes = int(conn.execute("SELECT COUNT(*) FROM ia_memoria WHERE status = 'pendente_aprovacao'").fetchone()[0])
                admin_only = int(conn.execute("SELECT COUNT(*) FROM ia_memoria WHERE status = 'ativo' AND escopo = 'ADMIN_ONLY'").fetchone()[0])
            else:
                ativas = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM ia_memoria WHERE status = 'ativo' AND (escopo = 'COMPARTILHADO' OR (escopo = 'PRIVADO_USUARIO' AND usuario_id = ?))",
                        (int(usuario_id or 0),),
                    ).fetchone()[0]
                )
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

    # ------------------------------------------------------------------
    # IAs Colaboradoras (API Keys Criptografadas em Repouso via SecretVault)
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
            raise ValueError("Informe um nome para a IA colaboradora.")
        if provedor not in ("gemini", "openai_compat", "ollama_remoto"):
            raise ValueError("Provedor inválido. Use: gemini, openai_compat ou ollama_remoto.")
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("URL base deve começar com http:// ou https://.")
        if not modelo:
            raise ValueError("Informe o nome do modelo da IA colaboradora.")

        agora = self._now()
        with self._write_lock, self.connect() as conn:
            existente = conn.execute("SELECT id, api_key FROM ia_colaboradores WHERE nome = ?", (nome,)).fetchone()
            if api_key and not api_key.startswith("****"):
                chave_enc = self.vault.criptografar(api_key)
            else:
                chave_enc = existente["api_key"] if existente else ""
            if existente:
                conn.execute(
                    """
                    UPDATE ia_colaboradores
                    SET provedor = ?, base_url = ?, modelo = ?, api_key = ?,
                        especialidade = ?, ativo = ?, prioridade = ?, atualizado_em = ?
                    WHERE id = ?
                    """,
                    (provedor, base_url, modelo, chave_enc, especialidade, ativo, prioridade, agora, existente["id"]),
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
                    (nome, provedor, base_url, modelo, chave_enc, especialidade, ativo, prioridade, agora, agora),
                )
                cid = cur.lastrowid
            row = conn.execute("SELECT * FROM ia_colaboradores WHERE id = ?", (cid,)).fetchone()
        return self._mascarar_colaborador(dict(row))

    def _mascarar_colaborador(self, d: dict, incluir_chave_real: bool = False) -> dict:
        out = dict(d)
        raw_enc = str(out.get("api_key") or "")
        chave_real = self.vault.descriptografar(raw_enc) if raw_enc else ""
        out["tem_api_key"] = bool(chave_real)
        out["criptografada"] = raw_enc.startswith("enc1$")
        if incluir_chave_real:
            out["api_key"] = chave_real
        else:
            out["api_key"] = f"****{chave_real[-4:]}" if len(chave_real) >= 4 else ("****" if chave_real else "")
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
    # Histórico de Pesquisas Profundas (Isolado por Usuário)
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
    # Projetos de Reconstrução 3D por Imagens / Vídeos (Isolados + Soft-Delete)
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

    def obter_recon3d_projeto(self, projeto_id: int, *, incluir_excluido: bool = False) -> dict:
        with self.connect() as conn:
            if incluir_excluido:
                row = conn.execute("SELECT * FROM recon3d_projetos WHERE id = ?", (int(projeto_id),)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM recon3d_projetos WHERE id = ? AND excluido_em IS NULL",
                    (int(projeto_id),),
                ).fetchone()
        if not row:
            raise ValueError("Projeto de reconstrução 3D não encontrado.")
        return self._deserializar_recon3d(dict(row))

    def listar_recon3d_projetos(
        self,
        *,
        apenas_usuario_id: int | None = None,
        incluir_compartilhados: bool = True,
        limite: int = 50,
    ) -> list[dict]:
        with self.connect() as conn:
            if apenas_usuario_id is not None:
                if incluir_compartilhados:
                    rows = conn.execute(
                        """
                        SELECT DISTINCT p.*
                        FROM recon3d_projetos p
                        LEFT JOIN compartilhamentos c
                          ON c.recurso_tipo = 'recon3d' AND c.recurso_id = p.id AND c.destinatario_id = ?
                        WHERE p.excluido_em IS NULL AND (p.usuario_id = ? OR c.id IS NOT NULL)
                        ORDER BY p.id DESC LIMIT ?
                        """,
                        (int(apenas_usuario_id), int(apenas_usuario_id), limite),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM recon3d_projetos WHERE excluido_em IS NULL AND usuario_id = ? ORDER BY id DESC LIMIT ?",
                        (int(apenas_usuario_id), limite),
                    ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM recon3d_projetos WHERE excluido_em IS NULL ORDER BY id DESC LIMIT ?",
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

    def excluir_recon3d_projeto(self, projeto_id: int, *, usuario: dict, definitivo: bool = False) -> None:
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM recon3d_projetos WHERE id = ?", (int(projeto_id),)).fetchone()
            if not row:
                raise ValueError("Projeto de reconstrução 3D não encontrado.")
            if not eh_superadmin(usuario) and int(row["usuario_id"]) != int(usuario["id"]):
                raise PermissionError("Você não pode excluir projetos de outro usuário.")
            if definitivo:
                conn.execute("DELETE FROM recon3d_projetos WHERE id = ?", (int(projeto_id),))
            else:
                conn.execute(
                    "UPDATE recon3d_projetos SET excluido_em = ?, atualizado_em = ? WHERE id = ?",
                    (self._now(), self._now(), int(projeto_id)),
                )
        if definitivo:
            pasta = self.db_path.parent / "recon3d_projetos" / f"proj_{int(projeto_id)}"
            if pasta.is_dir():
                shutil.rmtree(pasta, ignore_errors=True)

    # ------------------------------------------------------------------
    # Relatórios & Automações
    # ------------------------------------------------------------------
    def salvar_relatorio(
        self,
        tipo: str,
        titulo: str,
        resumo: str,
        conteudo_md: str,
        gerado_por: str,
        modelo_ia: str = "",
        *,
        usuario_id: int | None = None,
    ) -> dict:
        with self._write_lock, self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO relatorios (usuario_id, tipo, titulo, resumo, conteudo_md, gerado_por, modelo_ia, criado_em)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (usuario_id, tipo, titulo, resumo, conteudo_md, gerado_por, modelo_ia, self._now()),
            )
            row = conn.execute("SELECT * FROM relatorios WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def listar_relatorios(self, *, usuario_id: int | None = None, ver_todos: bool = False, limite: int = 30) -> list[dict]:
        with self.connect() as conn:
            if ver_todos:
                rows = conn.execute("SELECT * FROM relatorios ORDER BY id DESC LIMIT ?", (limite,)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM relatorios WHERE usuario_id = ? ORDER BY id DESC LIMIT ?",
                    (int(usuario_id or 0), limite),
                ).fetchall()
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

    # ------------------------------------------------------------------
    # Dashboard Isolado por Conta (Global apenas para Superadmin autorizado)
    # ------------------------------------------------------------------
    def resumo_dashboard(self, usuario_id: int, *, ver_todos: bool = False) -> dict:
        with self.connect() as conn:
            if ver_todos:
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
                    dict(r) for r in conn.execute(
                        "SELECT id, nome, canal, preco_venda, custo_total, lucro_liquido, margem_pct, rentabilidade_hora FROM produtos WHERE ativo = 1 AND excluido_em IS NULL ORDER BY lucro_liquido DESC LIMIT 6"
                    ).fetchall()
                ]
                total_produtos = int(conn.execute("SELECT COUNT(*) FROM produtos WHERE ativo = 1 AND excluido_em IS NULL").fetchone()[0])
                atividades = [
                    dict(r) for r in conn.execute(
                        "SELECT id, tipo_tarefa, status, resumo, status_aprovacao, criado_em FROM agente_historico ORDER BY id DESC LIMIT 6"
                    ).fetchall()
                ]
                pendentes_aprovacao = int(
                    conn.execute("SELECT COUNT(*) FROM agente_historico WHERE status_aprovacao = 'pendente'").fetchone()[0]
                )
                vendas_por_dia = [
                    dict(r) for r in conn.execute(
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
            else:
                vendas_agg = conn.execute(
                    """
                    SELECT COALESCE(SUM(receita_total), 0) AS faturamento,
                           COALESCE(SUM(lucro_total), 0) AS lucro,
                           COALESCE(SUM(custo_unitario * quantidade), 0) AS custo,
                           COUNT(*) AS total_vendas,
                           COALESCE(SUM(quantidade), 0) AS total_unidades
                    FROM vendas WHERE usuario_id = ?
                    """,
                    (int(usuario_id),),
                ).fetchone()
                top_produtos = [
                    dict(r) for r in conn.execute(
                        "SELECT id, nome, canal, preco_venda, custo_total, lucro_liquido, margem_pct, rentabilidade_hora FROM produtos WHERE ativo = 1 AND excluido_em IS NULL AND usuario_id = ? ORDER BY lucro_liquido DESC LIMIT 6",
                        (int(usuario_id),),
                    ).fetchall()
                ]
                total_produtos = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM produtos WHERE ativo = 1 AND excluido_em IS NULL AND usuario_id = ?",
                        (int(usuario_id),),
                    ).fetchone()[0]
                )
                atividades = [
                    dict(r) for r in conn.execute(
                        "SELECT id, tipo_tarefa, status, resumo, status_aprovacao, criado_em FROM agente_historico WHERE usuario_id = ? ORDER BY id DESC LIMIT 6",
                        (int(usuario_id),),
                    ).fetchall()
                ]
                pendentes_aprovacao = 0
                vendas_por_dia = [
                    dict(r) for r in conn.execute(
                        """
                        SELECT substr(data_venda, 1, 10) AS dia,
                               ROUND(SUM(receita_total), 2) AS receita,
                               ROUND(SUM(lucro_total), 2) AS lucro
                        FROM vendas WHERE usuario_id = ?
                        GROUP BY substr(data_venda, 1, 10)
                        ORDER BY dia DESC LIMIT 10
                        """,
                        (int(usuario_id),),
                    ).fetchall()
                ]

            top_filamentos = [
                dict(r) for r in conn.execute(
                    """
                    SELECT id, tipo_material, nome_produto, marca, peso_g, preco_anunciado, preco_por_kg, fornecedor, link_compra, economia_estimada, consultado_em
                    FROM filamentos_pesquisas
                    WHERE preco_por_kg IS NOT NULL
                    ORDER BY preco_por_kg ASC, id DESC LIMIT 6
                    """
                ).fetchall()
            ]
            oportunidades = [
                dict(r) for r in conn.execute(
                    "SELECT id, nome, categoria, preco_sugerido, lucro_estimado, margem_estimada, classificacao, tipo_evidencia, criado_em FROM radar_oportunidades ORDER BY id DESC LIMIT 6"
                ).fetchall()
            ]
            nao_lidas = int(
                conn.execute(
                    "SELECT COUNT(*) FROM notificacoes WHERE lida = 0 AND (usuario_id IS NULL OR usuario_id = ?)",
                    (int(usuario_id),),
                ).fetchone()[0]
            )
            notifs_importantes = [
                dict(r) for r in conn.execute(
                    """
                    SELECT id, categoria, prioridade, titulo, descricao, link_detalhe, lida, criado_em
                    FROM notificacoes
                    WHERE (usuario_id IS NULL OR usuario_id = ?)
                    ORDER BY lida ASC, id DESC LIMIT 6
                    """,
                    (int(usuario_id),),
                ).fetchall()
            ]

        fat = float(vendas_agg["faturamento"])
        luc = float(vendas_agg["lucro"])
        custo = float(vendas_agg["custo"])
        margem_media = round((luc / fat * 100.0) if fat > 0 else 0.0, 1)

        return {
            "escopo_global": ver_todos,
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
    # Central de Administração & Visão Individual de Cada Usuário
    # ------------------------------------------------------------------
    def resumo_central_admin(self) -> dict[str, Any]:
        agora = self._now()
        with self.connect() as conn:
            total_u = int(conn.execute("SELECT COUNT(*) FROM usuarios WHERE excluido_em IS NULL").fetchone()[0])
            ativos_u = int(conn.execute("SELECT COUNT(*) FROM usuarios WHERE excluido_em IS NULL AND ativo = 1 AND status_conta = 'ativo'").fetchone()[0])
            bloq_u = int(conn.execute("SELECT COUNT(*) FROM usuarios WHERE excluido_em IS NULL AND (ativo = 0 OR status_conta IN ('bloqueado', 'suspenso'))").fetchone()[0])
            sessoes_ativas = int(conn.execute("SELECT COUNT(*) FROM sessoes WHERE expira_em > ?", (agora,)).fetchone()[0])
            usuarios_conectados = int(conn.execute("SELECT COUNT(DISTINCT usuario_id) FROM sessoes WHERE expira_em > ?", (agora,)).fetchone()[0])
            recon_andamento = int(conn.execute("SELECT COUNT(*) FROM recon3d_projetos WHERE excluido_em IS NULL AND status IN ('processando', 'aguardando_aprovacao')").fetchone()[0])
            recon_total = int(conn.execute("SELECT COUNT(*) FROM recon3d_projetos WHERE excluido_em IS NULL").fetchone()[0])
            recon_3mf = int(conn.execute("SELECT COUNT(*) FROM recon3d_projetos WHERE excluido_em IS NULL AND arquivo_3mf != ''").fetchone()[0])
            modelos_total = int(conn.execute("SELECT COUNT(*) FROM estudio_modelos WHERE excluido_em IS NULL").fetchone()[0])
            conversoes = int(conn.execute("SELECT COUNT(*) FROM producao_eventos WHERE tipo_operacao = 'conversao_3d'").fetchone()[0])
            impressoes_prep = int(conn.execute("SELECT COUNT(*) FROM producao_eventos WHERE tipo_operacao IN ('abrir_fatiador', 'recon3d_aprovar_3mf')").fetchone()[0])
            atividades_ia = int(conn.execute("SELECT COUNT(*) FROM agente_historico").fetchone()[0])
            alertas_seg = int(conn.execute("SELECT COUNT(*) FROM logs_auditoria WHERE resultado = 'negado' OR acao IN ('acesso_negado', 'login_falhou', 'login_bloqueado', 'tentativa_idor')").fetchone()[0])
            ultimos_acessos = [
                dict(r) for r in conn.execute("SELECT * FROM historico_acessos ORDER BY id DESC LIMIT 15").fetchall()
            ]
            atividades_recentes = [
                dict(r) for r in conn.execute("SELECT * FROM producao_eventos ORDER BY id DESC LIMIT 20").fetchall()
            ]
            alertas_recentes = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM logs_auditoria WHERE resultado = 'negado' OR acao IN ('acesso_negado', 'login_falhou', 'login_bloqueado', 'tentativa_idor') ORDER BY id DESC LIMIT 15"
                ).fetchall()
            ]

        # Disco usado pela pasta de dados
        disk_total = 0
        for p in self.db_path.parent.rglob("*"):
            if p.is_file():
                try:
                    disk_total += p.stat().st_size
                except OSError:
                    pass

        return {
            "indicadores": {
                "total_usuarios": total_u,
                "usuarios_ativos": ativos_u,
                "usuarios_bloqueados": bloq_u,
                "sessoes_ativas": sessoes_ativas,
                "usuarios_conectados": usuarios_conectados,
                "projetos_em_andamento": recon_andamento,
                "projetos_recon3d_total": recon_total,
                "arquivos_3mf_gerados": recon_3mf,
                "pecas_modeladas": modelos_total + recon_total,
                "conversoes_realizadas": conversoes,
                "impressoes_preparadas": impressoes_prep,
                "atividades_ia": atividades_ia,
                "alertas_seguranca": alertas_seg,
                "armazenamento_total_mb": round(disk_total / (1024.0 * 1024.0), 2),
                "cpu_cores": os.cpu_count() or 1,
            },
            "ultimos_acessos": ultimos_acessos,
            "atividades_recentes": atividades_recentes,
            "alertas_seguranca_lista": alertas_recentes,
            "sessoes": self.listar_sessoes_ativas(),
        }

    def detalhes_usuario_admin(self, usuario_id: int) -> dict[str, Any]:
        u = self.obter_usuario_por_id(usuario_id)
        if not u:
            raise ValueError("Usuário não encontrado.")
        return {
            "usuario": u,
            "armazenamento_usado_mb": self.calcular_armazenamento_usuario_mb(usuario_id),
            "tarefas_hoje": self.contar_tarefas_hoje_usuario(usuario_id),
            "sessoes_ativas": self.listar_sessoes_ativas(usuario_id=usuario_id),
            "ultimos_acessos": self.listar_historico_acessos(usuario_id=usuario_id, limite=15),
            "produtos": self.listar_produtos(usuario_id=usuario_id, ver_todos=False, limite=30),
            "vendas": self.listar_vendas(usuario_id=usuario_id, ver_todos=False, limite=30),
            "modelos_3d": self.listar_modelos_estudio(usuario_id=usuario_id, ver_todos=False, limite=30),
            "projetos_recon3d": self.listar_recon3d_projetos(apenas_usuario_id=usuario_id, incluir_compartilhados=False, limite=30),
            "producao": self.listar_producao(usuario_id=usuario_id, limite=30),
        }

    # ------------------------------------------------------------------
    # Lixeira (Exclusão Reversível) e Restauração
    # ------------------------------------------------------------------
    def listar_lixeira(self, usuario: dict) -> dict[str, list[dict]]:
        ver_todos = eh_superadmin(usuario)
        uid = int(usuario["id"])
        with self.connect() as conn:
            if ver_todos:
                prods = [dict(r) for r in conn.execute("SELECT id, usuario_id, nome, categoria, excluido_em FROM produtos WHERE excluido_em IS NOT NULL ORDER BY excluido_em DESC LIMIT 50").fetchall()]
                mods = [dict(r) for r in conn.execute("SELECT id, usuario_id, nome, categoria, arquivo_nome, excluido_em FROM estudio_modelos WHERE excluido_em IS NOT NULL ORDER BY excluido_em DESC LIMIT 50").fetchall()]
                recons = [dict(r) for r in conn.execute("SELECT id, usuario_id, username, nome, status, excluido_em FROM recon3d_projetos WHERE excluido_em IS NOT NULL ORDER BY excluido_em DESC LIMIT 50").fetchall()]
            else:
                prods = [dict(r) for r in conn.execute("SELECT id, usuario_id, nome, categoria, excluido_em FROM produtos WHERE excluido_em IS NOT NULL AND usuario_id = ? ORDER BY excluido_em DESC LIMIT 50", (uid,)).fetchall()]
                mods = [dict(r) for r in conn.execute("SELECT id, usuario_id, nome, categoria, arquivo_nome, excluido_em FROM estudio_modelos WHERE excluido_em IS NOT NULL AND usuario_id = ? ORDER BY excluido_em DESC LIMIT 50", (uid,)).fetchall()]
                recons = [dict(r) for r in conn.execute("SELECT id, usuario_id, username, nome, status, excluido_em FROM recon3d_projetos WHERE excluido_em IS NOT NULL AND usuario_id = ? ORDER BY excluido_em DESC LIMIT 50", (uid,)).fetchall()]
        return {"produtos": prods, "modelos_3d": mods, "recon3d": recons}

    def restaurar_da_lixeira(self, recurso_tipo: str, recurso_id: int, usuario: dict) -> bool:
        mapa = {
            "produto": ("produtos", "UPDATE produtos SET ativo = 1, excluido_em = NULL WHERE id = ?"),
            "modelo_3d": ("estudio_modelos", "UPDATE estudio_modelos SET excluido_em = NULL WHERE id = ?"),
            "recon3d": ("recon3d_projetos", "UPDATE recon3d_projetos SET excluido_em = NULL WHERE id = ?"),
        }
        if recurso_tipo not in mapa:
            raise ValueError("Tipo de recurso inválido.")
        tabela, sql_upd = mapa[recurso_tipo]
        with self._write_lock, self.connect() as conn:
            row = conn.execute(f"SELECT usuario_id FROM {tabela} WHERE id = ?", (int(recurso_id),)).fetchone()
            if not row:
                raise ValueError("Item não encontrado na lixeira.")
            if not eh_superadmin(usuario) and int(row["usuario_id"] or 0) != int(usuario["id"]):
                raise PermissionError("Sem permissão para restaurar item de outro usuário.")
            conn.execute(sql_upd, (int(recurso_id),))
        return True

    # ------------------------------------------------------------------
    # Exportação de Dados LGPD (Direito de Acesso / Portabilidade)
    # ------------------------------------------------------------------
    def exportar_dados_lgpd_usuario(self, usuario_id: int) -> dict[str, Any]:
        u = self.obter_usuario_por_id(usuario_id)
        if not u:
            raise ValueError("Usuário não encontrado.")
        return {
            "gerado_em": self._now(),
            "base_legal": "Lei Geral de Proteção de Dados (Lei nº 13.709/2018 — LGPD)",
            "titular": u,
            "produtos": self.listar_produtos(usuario_id=usuario_id, ver_todos=False, limite=500),
            "vendas": self.listar_vendas(usuario_id=usuario_id, ver_todos=False, limite=500),
            "modelos_3d": self.listar_modelos_estudio(usuario_id=usuario_id, ver_todos=False, limite=500),
            "projetos_recon3d": self.listar_recon3d_projetos(apenas_usuario_id=usuario_id, incluir_compartilhados=False, limite=500),
            "historico_chat_ia": self.listar_chat(usuario_id=usuario_id, limite=200),
            "historico_acessos": self.listar_historico_acessos(usuario_id=usuario_id, limite=100),
            "historico_producao": self.listar_producao(usuario_id=usuario_id, limite=200),
            "compartilhamentos": self.listar_compartilhamentos(usuario_id=usuario_id, ver_todos=False),
        }

    # ------------------------------------------------------------------
    # Backup Online Consistente (SQLite + Pacote Completo ZIP) e Restauração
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

    def criar_backup_completo_zip(self, motivo: str = "completo") -> dict:
        """Cria pacote ZIP completo: snapshot SQLite + modelos_3d + projetos recon3d (fotos/vídeos/3MF)."""
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        tag = "".join(c for c in motivo if c.isalnum() or c in ("-", "_"))[:24] or "completo"
        zip_path = self.backup_dir / f"plataforma_3d_completo_{ts}_{tag}.zip"
        with self._write_lock:
            with tempfile.TemporaryDirectory() as tmpdir:
                snap = Path(tmpdir) / "plataforma_3d.db"
                src = self.connect()
                try:
                    dst = sqlite3.connect(str(snap))
                    try:
                        src.backup(dst)
                    finally:
                        dst.close()
                finally:
                    src.close()

                arquivos_incluidos = 1
                with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    zf.write(snap, "plataforma_3d.db")
                    for sub in ("modelos_3d", "recon3d_projetos"):
                        pasta = self.db_path.parent / sub
                        if pasta.is_dir():
                            for item in pasta.rglob("*"):
                                if item.is_file():
                                    zf.write(item, str(item.relative_to(self.db_path.parent)))
                                    arquivos_incluidos += 1
        return {
            "arquivo": zip_path.name,
            "caminho": str(zip_path),
            "tamanho_bytes": zip_path.stat().st_size,
            "arquivos_incluidos": arquivos_incluidos,
            "criado_em": self._now(),
        }

    def listar_backups(self) -> list[dict]:
        itens = []
        padroes = list(self.backup_dir.glob("plataforma_3d_*.db")) + list(self.backup_dir.glob("plataforma_3d_completo_*.zip"))
        for p in sorted(padroes, key=lambda x: x.stat().st_mtime, reverse=True):
            st = p.stat()
            itens.append({
                "arquivo": p.name,
                "tipo": "completo_zip" if p.suffix == ".zip" else "banco_sqlite",
                "tamanho_bytes": st.st_size,
                "criado_em": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })
        return itens

    def obter_arquivo_backup(self, nome_arquivo: str) -> Path:
        if "/" in nome_arquivo or "\\" in nome_arquivo or ".." in nome_arquivo:
            raise ValueError("Nome de arquivo de backup inválido.")
        origem = (self.backup_dir / nome_arquivo).resolve()
        if origem.parent != self.backup_dir.resolve() or not origem.is_file():
            raise ValueError("Backup não encontrado.")
        return origem

    def restaurar_backup(self, nome_arquivo: str) -> dict:
        origem = self.obter_arquivo_backup(nome_arquivo)
        if origem.suffix != ".db":
            raise ValueError("Para restaurar automaticamente pelo painel, selecione um backup .db (ou extraia o pacote .zip na pasta de dados).")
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
    # Biblioteca de Modelos do Estúdio 3D (Isolada por Usuário + Soft-Delete)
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
        arquivo_nome = f"u{usuario_id or 0}_{ts}_{slug}.{ext}"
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

    def listar_modelos_estudio(
        self,
        *,
        usuario_id: int | None = None,
        ver_todos: bool = False,
        limite: int = 100,
    ) -> list[dict]:
        with self.connect() as conn:
            if ver_todos:
                rows = conn.execute(
                    """
                    SELECT m.*, COALESCE(u.username, '') AS proprietario_username
                    FROM estudio_modelos m
                    LEFT JOIN usuarios u ON u.id = m.usuario_id
                    WHERE m.excluido_em IS NULL
                    ORDER BY m.id DESC LIMIT ?
                    """,
                    (limite,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT DISTINCT m.*, COALESCE(u.username, '') AS proprietario_username
                    FROM estudio_modelos m
                    LEFT JOIN usuarios u ON u.id = m.usuario_id
                    LEFT JOIN compartilhamentos c
                      ON c.recurso_tipo = 'modelo_3d' AND c.recurso_id = m.id AND c.destinatario_id = ?
                    WHERE m.excluido_em IS NULL AND (m.usuario_id = ? OR c.id IS NOT NULL)
                    ORDER BY m.id DESC LIMIT ?
                    """,
                    (int(usuario_id or 0), int(usuario_id or 0), limite),
                ).fetchall()
        return [dict(r) for r in rows]

    def obter_modelo_estudio(self, modelo_id: int, *, usuario: dict | None = None) -> tuple[dict, bytes]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM estudio_modelos WHERE id = ? AND excluido_em IS NULL",
                (int(modelo_id),),
            ).fetchone()
        if not row:
            raise ValueError("Modelo 3D não encontrado na biblioteca.")
        if usuario is not None and not self.usuario_pode_acessar_recurso(
            usuario, "modelo_3d", int(modelo_id), row["usuario_id"], exigir_escrita=False
        ):
            raise PermissionError("Sem permissão para acessar este modelo 3D.")
        arq = (self.pasta_modelos_3d() / row["arquivo_nome"]).resolve()
        if arq.parent != self.pasta_modelos_3d().resolve() or not arq.exists():
            raise ValueError("Arquivo físico do modelo não encontrado no servidor.")
        return dict(row), arq.read_bytes()

    def excluir_modelo_estudio(self, modelo_id: int, *, usuario: dict | None = None, definitivo: bool = False) -> None:
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM estudio_modelos WHERE id = ?", (int(modelo_id),)).fetchone()
            if not row:
                raise ValueError("Modelo 3D não encontrado.")
            if usuario is not None and not eh_superadmin(usuario) and int(row["usuario_id"] or 0) != int(usuario["id"]):
                raise PermissionError("Você não pode excluir modelos 3D de outro usuário.")
            if definitivo:
                conn.execute("DELETE FROM estudio_modelos WHERE id = ?", (int(modelo_id),))
            else:
                conn.execute("UPDATE estudio_modelos SET excluido_em = ? WHERE id = ?", (self._now(), int(modelo_id)))
        if definitivo:
            arq = (self.pasta_modelos_3d() / row["arquivo_nome"]).resolve()
            if arq.parent == self.pasta_modelos_3d().resolve() and arq.exists():
                try:
                    arq.unlink()
                except OSError:
                    pass
