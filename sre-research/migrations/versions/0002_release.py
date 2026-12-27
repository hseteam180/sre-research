"""Immutable settings, per-run snapshots and verified native archives."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.create_table(
        "profiles",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("created", sa.String, nullable=False),
        sa.Column("payload", sa.JSON, nullable=False),
    )
    op.create_table(
        "archives",
        sa.Column("key", sa.String, primary_key=True),
        sa.Column("experiment", sa.Integer, sa.ForeignKey("experiments.id"), unique=True),
        sa.Column("content", sa.JSON, nullable=False),
    )
    for table in ("jobs", "experiments", "predictions"):
        op.add_column(table, sa.Column("configuration", sa.JSON, nullable=True))
    op.add_column("worker_status", sa.Column("info", sa.JSON, nullable=True))


def downgrade():
    op.drop_column("worker_status", "info")
    for table in ("jobs", "experiments", "predictions"):
        op.drop_column(table, "configuration")
    op.drop_table("archives")
    op.drop_table("profiles")
