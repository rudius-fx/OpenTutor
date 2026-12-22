"""用户个人加密 BYOK（LLM 与 MinerU）凭据模型。"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
from models.compat import CompatJSONB, CompatUUID


class UserAICredential(Base):
    """按用户唯一存储个人云端 LLM API Key（Fernet 密文）与个人 MinerU Token（Fernet 密文）。"""

    __tablename__ = "user_ai_credentials"

    id: Mapped[uuid.UUID] = mapped_column(CompatUUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        CompatUUID,
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )

    # 个人 LLM 路由偏好（仅允许云端/公网自定义供应商；None 表示跟随站点共享 AI 或未配置）
    llm_provider: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    llm_model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    llm_base_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    # 各供应商加密密钥映射：{provider: "<fernet ciphertext>"}，严禁落明文
    encrypted_provider_keys: Mapped[Optional[dict]] = mapped_column(CompatJSONB, nullable=True)

    # 个人 MinerU Token（Fernet 密文）与解析引擎版本（vlm / pipeline）
    encrypted_mineru_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    mineru_model_version: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
