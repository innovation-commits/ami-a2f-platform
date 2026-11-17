"""External viewers can see institutions that offer a published product.

Revision ID: 0002_institution_visibility
"""
from pathlib import Path

from alembic import op

revision = "0002_institution_visibility"
down_revision = "0001_core"
branch_labels = None
depends_on = None

SQL = Path(__file__).resolve().parents[2] / "sql" / "0002_institution_visibility.sql"


def upgrade():
    op.execute(SQL.read_text())


def downgrade():
    op.execute("""DROP POLICY institution_external ON institution;
CREATE POLICY institution_external ON institution FOR SELECT USING (
  a2f_current_role() = 'external_viewer' AND publication_state = 'published' AND NOT is_demo);
DROP FUNCTION a2f_has_published_product(text);""")
