"""通用可选 UUID 解析工具。"""

from __future__ import annotations

from typing import Any
import uuid


def parse_optional_uuid(raw: Any) -> uuid.UUID | None:
    """将任意输入安全解析为 UUID；空值或非法格式返回 None。"""
    if raw is None:
        return None
    if isinstance(raw, uuid.UUID):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    try:
        return uuid.UUID(text)
    except (ValueError, TypeError):
        return None
