# -*- coding: utf-8 -*-
"""
Módulo de Segurança, Autenticação, Sessões, CSRF, Rate-Limit e RBAC.
- Hash de senhas com Argon2id (argon2-cffi) e fallback transparente para scrypt (OWASP).
- Nunca armazena senhas ou tokens de sessão em texto puro.
- Proteção contra força bruta no login e limitação de requisições por IP.
"""

from __future__ import annotations

from collections import defaultdict, deque
import hashlib
import hmac
import re
import secrets
import threading
import time
from typing import Any

try:
    from argon2 import PasswordHasher as _Argon2Hasher
    from argon2.exceptions import VerifyMismatchError as _Argon2Mismatch
    _ARGON2 = _Argon2Hasher(time_cost=2, memory_cost=65536, parallelism=2)
    HAS_ARGON2 = True
except Exception:
    _ARGON2 = None
    _Argon2Mismatch = Exception
    HAS_ARGON2 = False

PAPEIS_VALIDOS = ("ADMINISTRADOR", "OPERADOR", "CONSULTA")

# Permissões granulares validadas no servidor
PERMISSOES_POR_PAPEL: dict[str, set[str]] = {
    "ADMINISTRADOR": {
        "dashboard.ver",
        "calculadora.usar",
        "estudio.ver",
        "estudio.editar",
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
        "agente.chat",
        "agente.ver",
        "agente.configurar",
        "agente.aprovar",
        "automacoes.gerenciar",
        "usuarios.gerenciar",
        "servidor.gerenciar",
        "backup.gerenciar",
        "auditoria.ver",
    },
    "OPERADOR": {
        "dashboard.ver",
        "calculadora.usar",
        "estudio.ver",
        "estudio.editar",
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
        "agente.chat",
        "agente.ver",
    },
    "CONSULTA": {
        "dashboard.ver",
        "calculadora.usar",
        "estudio.ver",
        "produtos.ver",
        "vendas.ver",
        "garimpo.ver",
        "radar.ver",
        "relatorios.ver",
        "notificacoes.ver",
        "agente.chat",
    },
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USER_RE = re.compile(r"^[a-zA-Z0-9._-]{3,32}$")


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


def tem_permissao(papel: str, permissao: str) -> bool:
    return permissao in PERMISSOES_POR_PAPEL.get(str(papel).upper(), set())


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
    if p not in PAPEIS_VALIDOS:
        raise ValueError(f"Papel inválido. Use: {', '.join(PAPEIS_VALIDOS)}.")
    return p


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


def sanitizar_texto(valor: Any, max_len: int = 500) -> str:
    texto = str(valor if valor is not None else "").strip()
    return texto[:max_len]
