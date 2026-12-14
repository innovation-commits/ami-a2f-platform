"""Provider connection-string handling (Neon and Supabase via the Vercel integrations)."""
from a2f.config import sqlalchemy_url, with_credentials


def test_supabase_pooler_urls():
    pooled = "postgres://postgres.abcdref:pw@aws-0-eu-west-1.pooler.supabase.com:6543/postgres?sslmode=require&supa=base-pooler.x"
    u = sqlalchemy_url(pooled)
    assert u == "postgresql+psycopg://postgres.abcdref:pw@aws-0-eu-west-1.pooler.supabase.com:6543/postgres?sslmode=require"
    app = with_credentials(u, "a2f_app", "S3cret")
    assert app == "postgresql+psycopg://a2f_app.abcdref:S3cret@aws-0-eu-west-1.pooler.supabase.com:6543/postgres?sslmode=require"


def test_neon_urls_unchanged_apart_from_driver():
    pooled = "postgresql://neondb_owner:pw@ep-x-pooler.us-east-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    u = sqlalchemy_url(pooled)
    assert u.startswith("postgresql+psycopg://neondb_owner:pw@ep-x-pooler") and u.endswith("sslmode=require&channel_binding=require")
    assert with_credentials(u, "a2f_app", "S3cret").startswith("postgresql+psycopg://a2f_app:S3cret@ep-x-pooler")
