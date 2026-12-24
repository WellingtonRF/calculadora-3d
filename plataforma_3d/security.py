# -*- coding: utf-8 -*-
"""
Módulo de Segurança Avançada, Autenticação, 2FA (TOTP RFC 6238), Criptografia em Repouso,
Sessões, CSRF, Rate-Limit, RBAC Granular e Sanitização de Logs.
- Hash de senhas com Argon2id (argon2-cffi) e fallback transparente para scrypt (OWASP).
- Nunca armazena senhas ou tokens de sessão em texto puro.
- Criptografia autenticada (Encrypt-then-MAC com chave local do servidor) para segredos
  armazenados (chaves de API de IAs colaboradoras e segredos TOTP 2FA).
- 5 perfis hierárquicos (SUPERADMINISTRADOR, ADMINISTRADOR, OPERADOR, USUARIO, CONSULTA)
  com permissões configuráveis individualmente por módulo e cotas por usuário.
"""

from __future__ import annotations

import base64
from collections import defaultdict, deque
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import struct
import threading
import time
from typing import Any
import urllib.parse

try:
    from argon2 import PasswordHasher as _Argon2Hasher
    _ARGON2 = _Argon2Hasher(time_cost=2, memory_cost=65536, parallelism=2)
    HAS_ARGON2 = True
except Exception:
    _ARGON2 = None
    HAS_ARGON2 = False

PAPEIS_VALIDOS = ("SUPERADMINISTRADOR", "ADMINISTRADOR", "OPERADOR", "USUARIO", "CONSULTA")
STATUS_CONTA_VALIDOS = ("ativo", "bloqueado", "suspenso", "excluido")

# Catálogo de módulos configuráveis individualmente pelo SUPERADMINISTRADOR
MODULOS_CONFIGURAVEIS: list[dict[str, Any]] = [
    {"chave": "estudio_3d", "rotulo": "Estúdio 3D (visualizador e editor)", "perms": ["estudio.ver", "estudio.editar"]},
    {"chave": "ia_modelagem", "rotulo": "IA de Modelagem 3D por Imagens", "perms": ["ia_modelagem.usar"]},
    {"chave": "conversao", "rotulo": "Conversão de Arquivos 3D (STL/OBJ/3MF)", "perms": ["conversao.usar"]},
    {"chave": "biblioteca", "rotulo": "Biblioteca de Peças 3D", "perms": ["biblioteca.usar"]},
    {"chave": "garimpo", "rotulo": "Pesquisas de Filamentos (Garimpo)", "perms": ["garimpo.ver", "garimpo.executar"]},
    {"chave": "radar", "rotulo": "Radar de Produtos Vencedores", "perms": ["radar.ver", "radar.executar"]},
    {"chave": "financeiro", "rotulo": "Cálculos Financeiros, Produtos e Vendas", "perms": ["calculadora.usar", "produtos.ver", "produtos.editar", "vendas.ver", "vendas.registrar"]},
    {"chave": "relatorios", "rotulo": "Relatórios", "perms": ["relatorios.ver", "relatorios.gerar"]},
    {"chave": "compartilhamento", "rotulo": "Compartilhamento de Projetos", "perms": ["compartilhamento.usar"]},
    {"chave": "agente_ia", "rotulo": "Assistente IA Local (Ollama)", "perms": ["agente.chat", "agente.ver"]},
]

# Permissões administrativas que somente o SUPERADMINISTRADOR pode conceder a um ADMINISTRADOR
PERMS_ADMIN_DELEGAVEIS = {
    "admin.central",
    "producao.monitorar",
    "auditoria.ver",
    "usuarios.gerenciar",
    "automacoes.gerenciar",
    "backup.gerenciar",
    "agente.aprovar",
}

PERMISSOES_TODAS: set[str] = {
    "dashboard.ver",
    "calculadora.usar",
    "estudio.ver",
    "estudio.editar",
    "ia_modelagem.usar",
    "conversao.usar",
    "biblioteca.usar",
    "produtos.ver",
    "produtos.editar",
    "vendas.ver",
    "vendas.registrar",
    "garimpo.ver",
    "garimpo.executar",
    "radar.ver",
    "radar.executar",
    "relatorios.ver",
    "relatorios.gerar",
    "notificacoes.ver",
    "compartilhamento.usar",
    "agente.chat",
    "agente.ver",
    "agente.configurar",
    "agente.aprovar",
    "automacoes.gerenciar",
    "usuarios.gerenciar",
    "servidor.gerenciar",
    "backup.gerenciar",
    "auditoria.ver",
    "admin.central",
    "producao.monitorar",
    "superadmin.only",
}

# Permissões padrão por perfil (refinadas no servidor por overrides individuais do usuário)
PERMISSOES_POR_PAPEL: dict[str, set[str]] = {
    "SUPERADMINISTRADOR": set(PERMISSOES_TODAS),
    "ADMINISTRADOR": {
        "dashboard.ver",
        "calculadora.usar",
        "estudio.ver",
        "estudio.editar",
        "ia_modelagem.usar",
        "conversao.usar",
        "biblioteca.usar",
        "produtos.ver",
        "produtos.editar",
        "vendas.ver",
        "vendas.registrar",
        "garimpo.ver",
        "garimpo.executar",
        "radar.ver",
        "radar.executar",
        "relatorios.ver",
        "relatorios.gerar",
        "notificacoes.ver",
        "compartilhamento.usar",
        "agente.chat",
        "agente.ver",
        "admin.central",
        "producao.monitorar",
        "auditoria.ver",
    },
    "OPERADOR": {
        "dashboard.ver",
        "calculadora.usar",
        "estudio.ver",
        "estudio.editar",
        "ia_modelagem.usar",
        "conversao.usar",
        "biblioteca.usar",
        "produtos.ver",
        "produtos.editar",
        "vendas.ver",
        "vendas.registrar",
        "garimpo.ver",
        "garimpo.executar",
        "radar.ver",
        "radar.executar",
        "relatorios.ver",
        "notificacoes.ver",
        "compartilhamento.usar",
        "agente.chat",
        "agente.ver",
    },
    "USUARIO": {
        "dashboard.ver",
        "calculadora.usar",
        "estudio.ver",
        "estudio.editar",
        "ia_modelagem.usar",
        "conversao.usar",
        "biblioteca.usar",
        "produtos.ver",
        "produtos.editar",
        "vendas.ver",
        "vendas.registrar",
        "garimpo.ver",
        "radar.ver",
        "notificacoes.ver",
        "compartilhamento.usar",
        "agente.chat",
    },
    "CONSULTA": {
        "dashboard.ver",
        "calculadora.usar",
        "estudio.ver",
        "biblioteca.usar",
        "produtos.ver",
        "vendas.ver",
        "garimpo.ver",
        "radar.ver",
        "relatorios.ver",
        "notificacoes.ver",
        "agente.chat",
    },
}

LIMITES_PADRAO_POR_PAPEL: dict[str, dict[str, int]] = {
    "SUPERADMINISTRADOR": {"max_armazenamento_mb": 10240, "max_tarefas_dia": 1000},
    "ADMINISTRADOR": {"max_armazenamento_mb": 2048, "max_tarefas_dia": 200},
    "OPERADOR": {"max_armazenamento_mb": 512, "max_tarefas_dia": 60},
    "USUARIO": {"max_armazenamento_mb": 256, "max_tarefas_dia": 30},
    "CONSULTA": {"max_armazenamento_mb": 64, "max_tarefas_dia": 10},
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USER_RE = re.compile(r"^[a-zA-Z0-9._-]{3,32}$")
_SECRET_PATTERNS = [
    (re.compile(r"(AIza[0-9A-Za-z\-_]{20,})"), "[REDIGIDO_API_KEY]"),
    (re.compile(r"(sk-[0-9A-Za-z\-_]{16,})"), "[REDIGIDO_API_KEY]"),
    (re.compile(r"(gsk_[0-9A-Za-z\-_]{16,})"), "[REDIGIDO_API_KEY]"),
    (re.compile(r"(Bearer\s+[0-9A-Za-z\-_\.=]{12,})", re.IGNORECASE), "Bearer [REDIGIDO]"),
    (re.compile(r"(senha[\"']?\s*[:=]\s*[\"']?[^,\s}\"']+)", re.IGNORECASE), "senha=[REDIGIDO]"),
    (re.compile(r"(token[\"']?\s*[:=]\s*[\"']?[^,\s}\"']+)", re.IGNORECASE), "token=[REDIGIDO]"),
    (re.compile(r"(totp_secret[\"']?\s*[:=]\s*[\"']?[^,\s}\"']+)", re.IGNORECASE), "totp_secret=[REDIGIDO]"),
]


# ------------------------------------------------------------------
# Hash de Senhas (Argon2id / scrypt) e Tokens
# ------------------------------------------------------------------
def hash_senha(senha: str) -> str:
    """Gera hash seguro com Argon2id (ou scrypt se Argon2 não estiver instalado)."""
    if not senha or len(senha) < 6:
        raise ValueError("A senha deve ter pelo menos 6 caracteres.")
    if HAS_ARGON2 and _ARGON2 is not None:
        return _ARGON2.hash(senha)
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(senha.encode("utf-8"), salt=salt, n=32768, r=8, p=1, dklen=32)
    return f"scrypt$32768$8$1${salt.hex()}${dk.hex()}"


def verificar_senha(senha: str, senha_hash: str) -> bool:
    """Verifica senha contra hash Argon2id ou scrypt em tempo constante."""
    if not senha or not senha_hash:
        return False
    if senha_hash.startswith("$argon2"):
        if not HAS_ARGON2 or _ARGON2 is None:
            return False
        try:
            return bool(_ARGON2.verify(senha_hash, senha))
        except Exception:
            return False
    if senha_hash.startswith("scrypt$"):
        try:
            _, n_s, r_s, p_s, salt_hex, dk_hex = senha_hash.split("$")
            salt = bytes.fromhex(salt_hex)
            expected = bytes.fromhex(dk_hex)
            actual = hashlib.scrypt(
                senha.encode("utf-8"),
                salt=salt,
                n=int(n_s),
                r=int(r_s),
                p=int(p_s),
                dklen=len(expected),
            )
            return hmac.compare_digest(actual, expected)
        except Exception:
            return False
    return False


def algoritmo_hash_ativo() -> str:
    return "Argon2id (argon2-cffi)" if HAS_ARGON2 else "scrypt (OWASP memory-hard)"


def gerar_token_sessao() -> tuple[str, str]:
    """Retorna (token_cookie, token_hash_sha256). Apenas o hash vai para o banco."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def gerar_csrf_token() -> str:
    return secrets.token_urlsafe(24)


# ------------------------------------------------------------------
# Criptografia Autenticada em Repouso (Encrypt-then-MAC, chave local)
# ------------------------------------------------------------------
class SecretVault:
    """
    Criptografa segredos sensíveis armazenados no SQLite (ex.: API keys e segredos TOTP 2FA)
    usando chave mestre de 256 bits armazenada apenas no computador servidor (<data_dir>/.p3d_master.key).
    Usa Encrypt-then-MAC (HMAC-SHA256-CTR + HMAC-SHA256 Tag) com bibliotecas nativas do Python.
    """

    def __init__(self, key_path: Path) -> None:
        self.key_path = Path(key_path)
        self._lock = threading.Lock()
        self._master_key = self._carregar_ou_criar_chave()

    def _carregar_ou_criar_chave(self) -> bytes:
        with self._lock:
            self.key_path.parent.mkdir(parents=True, exist_ok=True)
            if self.key_path.is_file():
                raw = self.key_path.read_bytes().strip()
                try:
                    decoded = base64.urlsafe_b64decode(raw)
                    if len(decoded) >= 32:
                        return decoded[:32]
                except Exception:
                    if len(raw) >= 32:
                        return raw[:32]
            chave = secrets.token_bytes(32)
            self.key_path.write_bytes(base64.urlsafe_b64encode(chave))
            try:
                os.chmod(self.key_path, 0o600)
            except OSError:
                pass
            return chave

    def _derivar_subchaves(self, nonce: bytes) -> tuple[bytes, bytes]:
        k_enc = hmac.new(self._master_key, b"p3d-enc-v1|" + nonce, hashlib.sha256).digest()
        k_mac = hmac.new(self._master_key, b"p3d-mac-v1|" + nonce, hashlib.sha256).digest()
        return k_enc, k_mac

    @staticmethod
    def _keystream(k_enc: bytes, nonce: bytes, length: int) -> bytes:
        out = bytearray()
        counter = 0
        while len(out) < length:
            blk = hmac.new(k_enc, nonce + struct.pack(">I", counter), hashlib.sha256).digest()
            out.extend(blk)
            counter += 1
        return bytes(out[:length])

    def criptografar(self, texto: str) -> str:
        val = str(texto or "")
        if not val:
            return ""
        if val.startswith("enc1$"):
            return val
        pt = val.encode("utf-8")
        nonce = secrets.token_bytes(16)
        k_enc, k_mac = self._derivar_subchaves(nonce)
        ks = self._keystream(k_enc, nonce, len(pt))
        ct = bytes(a ^ b for a, b in zip(pt, ks))
        tag = hmac.new(k_mac, b"enc1|" + nonce + ct, hashlib.sha256).digest()
        return "enc1$" + "$".join(
            base64.urlsafe_b64encode(x).decode("ascii") for x in (nonce, ct, tag)
        )

    def descriptografar(self, valor: str) -> str:
        s = str(valor or "")
        if not s:
            return ""
        if not s.startswith("enc1$"):
            # Compatibilidade transparente com registros antigos pré-v3.6.0
            return s
        try:
            _, n_b64, ct_b64, tag_b64 = s.split("$", 3)
            nonce = base64.urlsafe_b64decode(n_b64)
            ct = base64.urlsafe_b64decode(ct_b64)
            tag = base64.urlsafe_b64decode(tag_b64)
            k_enc, k_mac = self._derivar_subchaves(nonce)
            expected_tag = hmac.new(k_mac, b"enc1|" + nonce + ct, hashlib.sha256).digest()
            if not hmac.compare_digest(tag, expected_tag):
                raise ValueError("Falha de integridade ao descriptografar segredo.")
            ks = self._keystream(k_enc, nonce, len(ct))
            pt = bytes(a ^ b for a, b in zip(ct, ks))
            return pt.decode("utf-8")
        except Exception:
            return ""


# ------------------------------------------------------------------
# Autenticação de Dois Fatores (2FA — TOTP RFC 6238 em Python puro)
# ------------------------------------------------------------------
def gerar_segredo_totp() -> str:
    """Gera segredo Base32 de 160 bits compatível com Google Authenticator / Authy / Bitwarden."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def gerar_codigo_totp(secret_b32: str, timestamp: float | None = None, step: int = 30, digits: int = 6) -> str:
    s = str(secret_b32 or "").strip().upper().replace(" ", "")
    pad = (-len(s)) % 8
    key = base64.b32decode(s + ("=" * pad), casefold=True)
    ts = int(time.time() if timestamp is None else timestamp)
    counter = ts // step
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code_int).zfill(digits)


def verificar_codigo_totp(secret_b32: str, codigo: str, *, window: int = 1, timestamp: float | None = None) -> bool:
    cod = re.sub(r"\D", "", str(codigo or ""))
    if len(cod) != 6 or not secret_b32:
        return False
    agora = float(time.time() if timestamp is None else timestamp)
    for delta in range(-window, window + 1):
        try:
            esperado = gerar_codigo_totp(secret_b32, timestamp=agora + delta * 30)
            if hmac.compare_digest(cod, esperado):
                return True
        except Exception:
            return False
    return False


def gerar_uri_totp(username: str, secret_b32: str, issuer: str = "Plataforma 3D") -> str:
    label = urllib.parse.quote(f"{issuer}:{username}")
    iss = urllib.parse.quote(issuer)
    return f"otpauth://totp/{label}?secret={secret_b32}&issuer={iss}&algorithm=SHA1&digits=6&period=30"


def gerar_codigos_recuperacao(qtd: int = 8) -> tuple[list[str], list[str]]:
    """Retorna (codigos_exibicao_uma_vez, hashes_sha256_para_banco)."""
    codigos: list[str] = []
    hashes: list[str] = []
    for _ in range(qtd):
        raw = secrets.token_hex(4).upper()
        cod = f"{raw[:4]}-{raw[4:]}"
        codigos.append(cod)
        hashes.append(hash_token(cod.replace("-", "")))
    return codigos, hashes


# ------------------------------------------------------------------
# RBAC Granular + Permissões Individuais por Usuário
# ------------------------------------------------------------------
def eh_superadmin(usuario_ou_papel: dict | str | None) -> bool:
    if isinstance(usuario_ou_papel, dict):
        return str(usuario_ou_papel.get("papel", "")).upper() == "SUPERADMINISTRADOR"
    return str(usuario_ou_papel or "").upper() == "SUPERADMINISTRADOR"


def tem_permissao(papel: str, permissao: str) -> bool:
    return permissao in PERMISSOES_POR_PAPEL.get(str(papel).upper(), set())


def obter_permissoes_usuario(usuario: dict[str, Any] | None) -> set[str]:
    """
    Calcula o conjunto efetivo de permissões de um usuário combinando:
    1) Permissões padrão do seu papel (SUPERADMINISTRADOR sempre tem todas).
    2) Overrides individuais salvos em usuario['permissoes'] (por módulo ou chave exata).
    """
    if not usuario:
        return set()
    papel = str(usuario.get("papel", "")).upper()
    if papel == "SUPERADMINISTRADOR":
        return set(PERMISSOES_TODAS)

    base = set(PERMISSOES_POR_PAPEL.get(papel, set()))
    overrides = usuario.get("permissoes")
    if isinstance(overrides, str):
        try:
            overrides = json.loads(overrides or "{}")
        except json.JSONDecodeError:
            overrides = {}
    if not isinstance(overrides, dict):
        return base

    # Mapeia chaves de módulo (ex.: estudio_3d: false) para suas permissões internas
    mod_map = {m["chave"]: m["perms"] for m in MODULOS_CONFIGURAVEIS}
    for k, val in overrides.items():
        if not isinstance(val, bool):
            continue
        if k in mod_map:
            for p in mod_map[k]:
                if val:
                    # CONSULTA não recebe permissões de edição via toggle genérico a menos que explícito
                    if papel == "CONSULTA" and p.endswith((".editar", ".registrar", ".executar", ".gerar")):
                        continue
                    base.add(p)
                else:
                    base.discard(p)
        elif k in PERMISSOES_TODAS and k != "superadmin.only":
            # Somente ADMINISTRADOR pode receber permissões administrativas delegáveis
            if k in PERMS_ADMIN_DELEGAVEIS and papel != "ADMINISTRADOR":
                continue
            if k in ("agente.configurar", "servidor.gerenciar") and papel != "ADMINISTRADOR":
                continue
            if val:
                base.add(k)
            else:
                base.discard(k)

    base.discard("superadmin.only")
    return base


def tem_permissao_usuario(usuario: dict[str, Any] | None, permissao: str) -> bool:
    if not usuario:
        return False
    return permissao in obter_permissoes_usuario(usuario)


def pode_inspecionar_todos(usuario: dict[str, Any] | None) -> bool:
    """Somente SUPERADMINISTRADOR ou ADMINISTRADOR expressamente autorizado em producao.monitorar."""
    if not usuario:
        return False
    if eh_superadmin(usuario):
        return True
    return tem_permissao_usuario(usuario, "producao.monitorar") and tem_permissao_usuario(usuario, "admin.central")


def obter_limites_usuario(usuario: dict[str, Any] | None) -> dict[str, int]:
    if not usuario:
        return {"max_armazenamento_mb": 64, "max_tarefas_dia": 10}
    papel = str(usuario.get("papel", "USUARIO")).upper()
    pad = dict(LIMITES_PADRAO_POR_PAPEL.get(papel, LIMITES_PADRAO_POR_PAPEL["USUARIO"]))
    lim = usuario.get("limites")
    if isinstance(lim, str):
        try:
            lim = json.loads(lim or "{}")
        except json.JSONDecodeError:
            lim = {}
    if isinstance(lim, dict):
        for k in ("max_armazenamento_mb", "max_tarefas_dia"):
            if k in lim and lim[k] is not None:
                try:
                    pad[k] = max(1, int(lim[k]))
                except (TypeError, ValueError):
                    pass
    return pad


# ------------------------------------------------------------------
# Validações e Sanitização
# ------------------------------------------------------------------
def validar_username(username: str) -> str:
    u = str(username or "").strip().lower()
    if not _USER_RE.match(u):
        raise ValueError("Nome de usuário deve ter 3 a 32 caracteres (letras, números, . _ -).")
    return u


def validar_email(email: str) -> str:
    e = str(email or "").strip().lower()
    if not _EMAIL_RE.match(e):
        raise ValueError("Informe um endereço de e-mail válido.")
    return e


def validar_papel(papel: str) -> str:
    p = str(papel or "").strip().upper()
    if p == "USUÁRIO":
        p = "USUARIO"
    if p not in PAPEIS_VALIDOS:
        raise ValueError(f"Papel inválido. Use: {', '.join(PAPEIS_VALIDOS)}.")
    return p


def validar_status_conta(status: str) -> str:
    s = str(status or "").strip().lower()
    if s not in STATUS_CONTA_VALIDOS:
        raise ValueError(f"Status inválido. Use: {', '.join(STATUS_CONTA_VALIDOS)}.")
    return s


def sanitizar_texto(valor: Any, max_len: int = 500) -> str:
    texto = str(valor if valor is not None else "").strip()
    return texto[:max_len]


def sanitizar_detalhes_auditoria(valor: Any, max_len: int = 400) -> str:
    """Remove acidentalmente qualquer senha, token ou API key antes de gravar nos logs."""
    txt = sanitizar_texto(valor, max_len=max_len)
    for rx, repl in _SECRET_PATTERNS:
        txt = rx.sub(repl, txt)
    return txt[:max_len]


class RateLimiter:
    """Limitador de requisições por janela deslizante (thread-safe)."""

    def __init__(self, max_requests: int = 120, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def permitir(self, chave: str) -> bool:
        agora = time.monotonic()
        limite = agora - self.window_seconds
        with self._lock:
            fila = self._hits[chave]
            while fila and fila[0] < limite:
                fila.popleft()
            if len(fila) >= self.max_requests:
                return False
            fila.append(agora)
            return True

    def restante(self, chave: str) -> int:
        agora = time.monotonic()
        limite = agora - self.window_seconds
        with self._lock:
            fila = self._hits[chave]
            while fila and fila[0] < limite:
                fila.popleft()
            return max(0, self.max_requests - len(fila))
