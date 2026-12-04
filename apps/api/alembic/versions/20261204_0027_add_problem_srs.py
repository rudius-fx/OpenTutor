"""add problem_srs table for per-problem FSRS scheduling

Revision ID: 20261204_0027
Revises: 20261028_0026

Upstream schedules FSRS only at content-node granularity (learning_progress).
This table adds a (user_id, problem_id) keyed memory state so each practice
question gets its own stability/difficulty/due, instead of sharing one row per
knowledge point (and collapsing to a single row when content_node_id is NULL).

Note: local/SQLite runs auto-create tables via APP_AUTO_CREATE_TABLES, so this
migration only matters for deployments that disable auto-create.
"""

from alembic import op
import sqlalchemy as sa

revision = "20261204_0027"
down_revision = "20261028_0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "problem_srs",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "problem_id",
            sa.String(36),
            sa.ForeignKey("practice_problems.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "course_id",
            sa.String(36),
            sa.ForeignKey("courses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("fsrs_difficulty", sa.Float(), nullable=False, server_default="5.0"),
        sa.Column("fsrs_stability", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("fsrs_reps", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("fsrs_lapses", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("fsrs_state", sa.String(20), nullable=False, server_default="new"),
        sa.Column("next_review_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_rating", sa.Integer(), nullable=True),
        sa.Column("total_reviews", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_correct", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("user_id", "problem_id", name="uq_problem_srs_user_problem"),
    )
    op.create_index(
        "ix_problem_srs_user_course_due",
        "problem_srs",
        ["user_id", "course_id", "next_review_at"],
    )
    op.create_index(
        "ix_problem_srs_user_due",
        "problem_srs",
        ["user_id", "next_review_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_problem_srs_user_due", table_name="problem_srs")
    op.drop_index("ix_problem_srs_user_course_due", table_name="problem_srs")
    op.drop_table("problem_srs")
