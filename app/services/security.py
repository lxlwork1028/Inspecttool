"""Cryptographic helpers: bcrypt password hashing + Fernet symmetric secret encryption."""

from __future__ import annotations

import base64
import hashlib
import os
import threading

import bcrypt
from cryptography.fernet import Fernet, InvalidToken

from app import config
from app.logging_setup import get_logger

_LOG = get_logger("security")
_KEY_LOCK = threading.RLock()
_CACHED_FERNET: Fernet | None = None
_CACHED_KEY_SOURCE: str = ""

ENC_PREFIX = "enc:v1:"
MASTER_KEY_ENV = "INSPECTTOOL_MASTER_KEY"


def hash_password(plain: str) -> str:
    """One-way salted slow hash (bcrypt) for platform user login passwords."""
    if not plain:
        raise ValueError("密码不能为空")
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(plain.encode("utf-8"), salt).decode("ascii")


def verify_password(plain: str, hashed: str) -> bool:
    """Constant-time verification against stored bcrypt hash."""
    if not plain or not hashed:
        return False
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("ascii"))
    except (ValueError, TypeError):
        return False


def reset_key_cache() -> None:
    """Reset cached Fernet instance (used when MASTER_KEY_FILE changes in tests)."""
    global _CACHED_FERNET, _CACHED_KEY_SOURCE
    with _KEY_LOCK:
        _CACHED_FERNET = None
        _CACHED_KEY_SOURCE = ""


def _normalize_fernet_key(raw: str) -> bytes:
    """Accept a valid 32-byte urlsafe-base64 Fernet key or derive one via SHA-256."""
    candidate = raw.strip().encode("utf-8")
    try:
        Fernet(candidate)
        return candidate
    except (ValueError, TypeError):
        digest = hashlib.sha256(candidate).digest()
        return base64.urlsafe_b64encode(digest)


def _get_fernet() -> Fernet:
    global _CACHED_FERNET, _CACHED_KEY_SOURCE
    env_val = os.environ.get(MASTER_KEY_ENV, "").strip()
    key_path = config.MASTER_KEY_FILE
    current_source = f"env:{hashlib.sha256(env_val.encode('utf-8')).hexdigest()[:12]}" if env_val else f"file:{key_path}"

    with _KEY_LOCK:
        if _CACHED_FERNET is not None and _CACHED_KEY_SOURCE == current_source:
            return _CACHED_FERNET

        if env_val:
            key = _normalize_fernet_key(env_val)
        else:
            key_path.parent.mkdir(parents=True, exist_ok=True)
            if key_path.exists():
                raw = key_path.read_text(encoding="ascii").strip()
                key = _normalize_fernet_key(raw)
            else:
                key = Fernet.generate_key()
                key_path.write_text(key.decode("ascii"), encoding="ascii")
                try:
                    os.chmod(key_path, 0o600)
                except OSError:
                    pass
                _LOG.info("Generated local master key at %s", key_path)

        _CACHED_FERNET = Fernet(key)
        _CACHED_KEY_SOURCE = current_source
        return _CACHED_FERNET


def encrypt_secret(value: str) -> str:
    """Encrypt reversible secret (device password / AI API key) with enc:v1: prefix."""
    text = str(value or "")
    if not text or text.startswith(ENC_PREFIX):
        return text
    token = _get_fernet().encrypt(text.encode("utf-8")).decode("ascii")
    return ENC_PREFIX + token


def decrypt_secret(value: str) -> str:
    """Decrypt enc:v1: secret; return legacy plaintext untouched for smooth migration."""
    text = str(value or "")
    if not text or not text.startswith(ENC_PREFIX):
        return text
    token = text[len(ENC_PREFIX):].encode("ascii")
    try:
        return _get_fernet().decrypt(token).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        _LOG.error("Failed to decrypt stored secret (master key mismatch or corrupted token)")
        return ""


def is_encrypted(value: str) -> bool:
    return str(value or "").startswith(ENC_PREFIX)


def key_source_info() -> dict[str, str]:
    """Expose safe metadata about active encryption key source (never exposes the key itself)."""
    if os.environ.get(MASTER_KEY_ENV, "").strip():
        return {"mode": "env", "label": f"环境变量 {MASTER_KEY_ENV}"}
    return {"mode": "file", "label": "本地密钥文件 data/_system/.master.key"}
