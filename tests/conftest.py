"""Shared test fixtures: isolated test database, demo users, and a local HTTP server standing in for funder sites."""
import os
import shutil
import subprocess
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

os.environ["A2F_DATABASE_URL"] = "postgresql+psycopg://a2f_app:devapp@127.0.0.1:5432/a2f_test"
os.environ["A2F_DATABASE_OWNER_URL"] = "postgresql+psycopg://a2f_owner:devowner@127.0.0.1:5432/a2f_test"
os.environ["A2F_DEMO_PASSWORD"] = "test-demo-password-123"
os.environ["A2F_SECRET_KEY"] = "test-secret"

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sites"
LEGACY = ROOT / "data" / "legacy"

DATA_TABLES = ["audit_log", "review_event", "published_version", "shortlist_override", "match_run", "sme_profile",
               "notification", "job", "discovery_candidate", "crawl_run", "evidence", "snapshot", "domain_state",
               "document_requirement", "eligibility_rule", "programme_product", "programme", "opportunity_call",
               "product_coverage", "finance_product", "institution_coverage", "source", "institution",
               "import_ledger", "import_batch", "api_key", "app_user", "decision_log"]


@pytest.fixture(scope="session", autouse=True)
def test_database():
    subprocess.run([str(ROOT / "scripts" / "reset_dev_db.sh"), "a2f_test"], check=True, cwd=ROOT,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    from a2f.config import get_settings
    get_settings.cache_clear()
    from a2f.db import system_session
    from a2f.reference.seed import load_reference
    with system_session(owner=True) as db:
        load_reference(db)
    yield


@pytest.fixture()
def clean_db(test_database):
    from a2f.db import system_session
    from a2f.cli import cmd_seed_demo_users
    with system_session(owner=True) as db:
        db.exec("TRUNCATE " + ", ".join(DATA_TABLES) + " CASCADE")
    cmd_seed_demo_users(None)
    yield


@pytest.fixture()
def users(clean_db):
    from a2f.db import system_session
    with system_session(owner=True) as db:
        return {r["role"]: r["user_id"] for r in db.all("SELECT role, user_id FROM app_user")}


@pytest.fixture()
def as_role(users):
    """Context manager factory: as_role('reviewer') -> DB session acting as the demo user for that role."""
    from a2f.db import session

    def _f(role, user_id=None):
        return session(role, user_id or users[role])
    return _f


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, *a):  # silence
        pass

    def do_GET(self):
        if self.path.startswith("/error500"):
            self.send_response(500); self.end_headers(); return
        return super().do_GET()


@pytest.fixture()
def site(tmp_path):
    """A local website (fictional). Returns helper with .url(path), .put(name, src) to change pages between runs."""
    root = tmp_path / "www"
    shutil.copytree(FIXTURES, root)
    # All fixture "sites" share one host, so robots.txt lives at the server root (as on a real host).
    (root / "robots.txt").write_text("User-agent: *\nDisallow: /blocked-site/\nDisallow: /fixture-fund/private/\n")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler, directory=str(root)))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    class Site:
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def url(self, p):
            return f"{self.base}/{p.lstrip('/')}"

        def put(self, dest, src):
            shutil.copy(root / src, root / dest)

    yield Site()
    srv.shutdown()


@pytest.fixture()
def make_source(as_role):
    """Create and approve a source as admin; politeness interval 1s. Returns source_id."""
    def _f(url, connector="html_listing", config=None, institution_id=None, active=True, approve=True):
        import json
        from urllib.parse import urlparse
        cfg = config if config is not None else LISTING_CONFIG
        with as_role("admin") as db:
            sid = db.scalar("""INSERT INTO source(name, url, domain, source_class, connector_type, parser_config, institution_id,
                                   cadence_minutes, min_interval_seconds, active, approved_by, approved_at)
                               VALUES ('Fixture source', :u, :d, 'official', :c, CAST(:p AS jsonb), :i, 60, 1, :a,
                                       CASE WHEN :ap THEN :uid END, CASE WHEN :ap THEN now() END) RETURNING source_id""",
                            u=url, d=urlparse(url).netloc, c=connector, p=json.dumps(cfg), i=institution_id,
                            a=active and approve, ap=approve, uid=db.user_id)
        return sid
    return _f


def release_rate_limit():
    from a2f.db import system_session
    with system_session() as db:
        db.exec("UPDATE domain_state SET next_allowed_at = now() - interval '1 second'")


LISTING_CONFIG = {"item_selector": ".opportunity", "min_items": 1,
                  "fields": {"title": "h3", "url": "h3 a@href", "closes_at_text": ".deadline", "amount_text": ".amount",
                             "status_text": ".status", "eligibility_text": ".eligibility"}}
