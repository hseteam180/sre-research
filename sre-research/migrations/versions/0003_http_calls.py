"""HTTP telemetry, independent of research data."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.create_table(
        "http_calls",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("method", sa.String, nullable=False),
        sa.Column("route", sa.String, nullable=False),
        sa.Column("status", sa.Integer, nullable=False),
        sa.Column("elapsed_ms", sa.Float, nullable=False),
    )


def downgrade():
    op.drop_table("http_calls")
