"""Taxonomy validation via triggers so pg_dump/pg_restore works.

Revision ID: 0003_taxonomy_triggers
"""
from pathlib import Path

from alembic import op

revision = "0003_taxonomy_triggers"
down_revision = "0002_institution_visibility"
branch_labels = None
depends_on = None

SQL = Path(__file__).resolve().parents[2] / "sql" / "0003_taxonomy_triggers.sql"


def upgrade():
    op.execute(SQL.read_text())


def downgrade():
    raise RuntimeError("Not supported; restore from backup.")
