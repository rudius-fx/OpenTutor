"""Add M1c concept-level FSRS day-cutoff scheduling columns on concept_mastery.

Revision ID: 20261217_0029
Revises: 20261215_0028
"""

from alembic import op
import sqlalchemy as sa


revision = "20261217_0029"
down_revision = "20261215_0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        return

    inspector = sa.inspect(bind)
    if "concept_mastery" not in inspector.get_table_names():
        return

    columns = {col["name"] for col in inspector.get_columns("concept_mastery")}
    additions = [
        ("due_date", sa.Column("due_date", sa.Date(), nullable=True)),
        ("learning_step", sa.Column("learning_step", sa.Integer(), nullable=False, server_default="0")),
        ("retry_at", sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True)),
        ("fsrs_difficulty", sa.Column("fsrs_difficulty", sa.Float(), nullable=False, server_default="5.0")),
        ("degraded_evidence_streak", sa.Column("degraded_evidence_streak", sa.Integer(), nullable=False, server_default="0")),
        ("needs_variant", sa.Column("needs_variant", sa.Boolean(), nullable=False, server_default=sa.text("false"))),
        ("review_suspended", sa.Column("review_suspended", sa.Boolean(), nullable=False, server_default=sa.text("false"))),
        ("suspended_at", sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True)),
    ]
    for name, column in additions:
        if name not in columns:
            op.add_column("concept_mastery", column)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        return

    inspector = sa.inspect(bind)
    if "concept_mastery" not in inspector.get_table_names():
        return

    columns = {col["name"] for col in inspector.get_columns("concept_mastery")}
    for name in (
        "suspended_at",
        "review_suspended",
        "needs_variant",
        "degraded_evidence_streak",
        "fsrs_difficulty",
        "retry_at",
        "learning_step",
        "due_date",
    ):
        if name in columns:
            op.drop_column("concept_mastery", name)
