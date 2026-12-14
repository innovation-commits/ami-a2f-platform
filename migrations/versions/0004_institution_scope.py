"""Institution geographic scope (country vs regional / pan-African grouping).

Revision ID: 0004_institution_scope
"""
from pathlib import Path

from alembic import op

revision = "0004_institution_scope"
down_revision = "0003_taxonomy_triggers"
branch_labels = None
depends_on = None

SQL = Path(__file__).resolve().parents[2] / "sql" / "0004_institution_scope.sql"


def upgrade():
    op.execute(SQL.read_text())


def downgrade():
    op.execute("ALTER TABLE institution DROP COLUMN geographic_scope")
