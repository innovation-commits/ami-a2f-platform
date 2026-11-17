"""Core schema: catalogue, evidence, discovery, matching, governance, RLS.

Revision ID: 0001_core
"""
from pathlib import Path

from alembic import op

revision = "0001_core"
down_revision = None
branch_labels = None
depends_on = None

SQL = Path(__file__).resolve().parents[2] / "sql" / "0001_core.sql"


def upgrade():
    op.execute(SQL.read_text())


def downgrade():
    raise RuntimeError("Downgrade of the core schema is not supported; restore from backup instead.")
