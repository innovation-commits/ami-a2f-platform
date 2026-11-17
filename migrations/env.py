"""Alembic environment. Migrations run with the owner role (A2F_DATABASE_OWNER_URL)."""
from alembic import context
from sqlalchemy import create_engine

from a2f.config import get_settings

url = context.get_x_argument(as_dictionary=True).get("url") or get_settings().database_owner_url
connectable = create_engine(url)
with connectable.connect() as connection:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()
