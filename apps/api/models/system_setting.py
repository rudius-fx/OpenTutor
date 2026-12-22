"""系统级全局配置键值对表（仅管理员可写）。"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
from models.compat import CompatJSONB, CompatUUID


class SystemSetting(Base):
    """持久化全局管理配置（如 registration_mode）。"""

    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[Optional[dict]] = mapped_column(CompatJSONB, nullable=True)
    updated_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        CompatUUID, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
