"""个人 BYOK 凭据对称加密工具（严格 Fail-Closed，严禁明文降级落库）。

与保留旧 OAuth 兼容逻辑的 ``libs/encryption.py`` 隔离：
- 每次动态读取 ``settings.encryption_key``，不永久缓存失败状态（便于测试与密钥轮换）；
- 密钥缺失或格式非法时一律拒绝写入或解密，绝不返回明文。
"""

from __future__ import annotations

import logging

from cryptography.fernet import Fernet, InvalidToken

from config import settings
from libs.exceptions import ValidationError

logger = logging.getLogger(__name__)

# 固定脱敏掩码：绝不暴露密钥前缀或后缀片段
CONFIGURED_KEY_MASK = "********"


def _reject_control_chars(value: str, field: str = "secret") -> str:
    if any(ch in value for ch in ("\n", "\r", "\x00")):
        raise ValidationError(f"{field} must be a single line without control characters.")
    return value


def get_fernet() -> Fernet | None:
    """基于当前 ``settings.encryption_key`` 动态构造 Fernet 实例，未配置或非法返回 None。"""
    raw_key = str(getattr(settings, "encryption_key", "") or "").strip()
    if not raw_key:
        return None
    try:
        return Fernet(raw_key.encode("utf-8"))
    except (ValueError, TypeError):
        logger.warning("Invalid ENCRYPTION_KEY format; personal credential encryption unavailable.")
        return None


def is_encryption_configured() -> bool:
    """返回服务端是否已正确配置可用的 ENCRYPTION_KEY。"""
    return get_fernet() is not None


def encrypt_secret(plaintext: str, *, field: str = "api_key") -> str:
    """使用 Fernet 加密敏感凭据；未配置有效 ENCRYPTION_KEY 时严格 Fail-Closed。"""
    cleaned = _reject_control_chars(plaintext.strip(), field)
    if not cleaned:
        raise ValidationError(f"{field} cannot be empty.")
    fernet = get_fernet()
    if fernet is None:
        raise ValidationError(
            "Server ENCRYPTION_KEY is not configured; cannot securely store personal API keys."
        )
    return fernet.encrypt(cleaned.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str) -> str:
    """解密已落库的 Fernet 密文；密钥缺失或密文损坏时抛 ValidationError（不记录敏感内容）。"""
    if not ciphertext:
        raise ValidationError("Stored credential ciphertext is empty.")
    fernet = get_fernet()
    if fernet is None:
        raise ValidationError(
            "Server ENCRYPTION_KEY is not configured; cannot decrypt stored personal API keys."
        )
    try:
        return fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise ValidationError(
            "Stored personal credential could not be decrypted; ENCRYPTION_KEY may have changed."
        ) from exc


def mask_secret(configured: bool) -> str | None:
    """已配置时返回固定掩码，未配置时返回 None。"""
    return CONFIGURED_KEY_MASK if configured else None
