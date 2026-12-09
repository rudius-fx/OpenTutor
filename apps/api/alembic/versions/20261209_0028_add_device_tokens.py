"""add device_pairing_codes and device_tokens tables

Revision ID: 20261209_0028
Revises: 20261204_0027

为外部客户端（Obsidian 插件、本地代码练习 CLI）提供一次性配对码与长期可单独吊销令牌。
"""

from alembic import op
import sqlalchemy as sa

revision = "20261209_0028"
down_revision = "20261204_0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "device_pairing_codes",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_device_pairing_user_expires",
        "device_pairing_codes",
        ["user_id", "expires_at"],
    )

    op.create_table(
        "device_tokens",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("token_prefix", sa.String(24), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("scopes", sa.JSON(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_device_tokens_user_revoked",
        "device_tokens",
        ["user_id", "revoked_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_device_tokens_user_revoked", table_name="device_tokens")
    op.drop_table("device_tokens")
    op.drop_index("ix_device_pairing_user_expires", table_name="device_pairing_codes")
    op.drop_table("device_pairing_codes")
