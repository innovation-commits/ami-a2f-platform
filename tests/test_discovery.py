"""Discovery, change detection, idempotency and source-health tests (PRD §15 scenarios 2-4, 9)."""
from datetime import datetime, timedelta, timezone

import pytest

from a2f.db import system_session
from a2f.discovery.fetcher import RateLimited
from a2f.discovery.pipeline import run_source
from a2f.governance import workflow as wf
from a2f.jobs import queue
from a2f.jobs.worker import run_pending
from tests.conftest import release_rate_limit


def _inst(as_role, name="Fixture Fund (TEST)"):
    with as_role("analyst") as db:
        return db.scalar("INSERT INTO institution(display_name, institution_type, hq_country) VALUES (:n, 'foundation_grantmaker', 'KE') RETURNING institution_id", n=name)


def _run(sid, force=False):
    release_rate_limit()
    with system_session() as db:
        return run_source(db, sid, force=force)


def _count(sql, **kw):
    with system_session(owner=True) as db:
        return db.scalar(sql, **kw)


def test_new_listing_creates_candidates_and_never_publishes(clean_db, site, make_source, as_role):
    sid = make_source(site.url("fixture-fund/opportunities_v1.html"), institution_id=_inst(as_role))
    res = _run(sid)
    assert res["status"] == "succeeded" and res["items"] == 2 and res["candidates_created"] == 2
    assert _count("SELECT count(*) FROM opportunity_call") == 0          # nothing applied to the catalogue
    c = _count("SELECT extracted FROM discovery_candidate WHERE extracted->>'title' = 'Green SME Grant 2027'")
    assert c["closes_at"] == "2027-01-15" and c["currency"] == "KES" and c["amount_max"] == 5_000_000
    assert c["status_hint"] == "open"
    assert _count("SELECT count(*) FROM notification WHERE kind = 'new_candidate'") == 2


def test_rerun_is_idempotent(clean_db, site, make_source, as_role):
    sid = make_source(site.url("fixture-fund/opportunities_v1.html"), institution_id=_inst(as_role))
    _run(sid)
    assert _run(sid)["status"] == "no_change"
    forced = _run(sid, force=True)                                        # re-parse identical content
    assert forced["candidates_created"] == 0
    assert _count("SELECT count(*) FROM discovery_candidate") == 2
    assert _count("SELECT count(*) FROM notification") == 2


def test_deadline_change_creates_diff_and_needs_approval(clean_db, site, make_source, as_role):
    iid = _inst(as_role)
    sid = make_source(site.url("fixture-fund/opportunities_v1.html"), institution_id=iid)
    _run(sid)
    cid = _count("SELECT candidate_id FROM discovery_candidate WHERE extracted->>'title' = 'Green SME Grant 2027'")
    with as_role("analyst") as db:
        wf.triage(db, cid, "relevant")
    with as_role("reviewer") as db:
        wf.verify(db, cid, site.url("fixture-fund/opportunities_v1.html"), "Deadline: 15 January 2027 (fixture page)")
    with as_role("publisher") as db:
        call_id = wf.approve(db, cid, "Verified against official page", institution_id=iid)
    assert _count("SELECT closes_at::text FROM opportunity_call WHERE call_id = :c", c=call_id) == "2027-01-15"

    site.put("fixture-fund/opportunities_v1.html", "fixture-fund/opportunities_v2.html")   # publisher edits the page
    res = _run(sid)
    assert res["changes"] == 1
    chg = _count("SELECT proposed_changes FROM discovery_candidate WHERE kind = 'change'")
    assert chg["closes_at"] == {"before": "2027-01-15", "after": "2027-01-31"}
    # published record unchanged until a reviewer and a publisher act
    assert _count("SELECT closes_at::text FROM opportunity_call WHERE call_id = :c", c=call_id) == "2027-01-15"
    chg_id = _count("SELECT candidate_id FROM discovery_candidate WHERE kind = 'change'")
    with as_role("reviewer") as db:
        wf.verify(db, chg_id, site.url("fixture-fund/opportunities_v1.html"), "Deadline: 31 January 2027 (fixture page)")
    with as_role("publisher") as db:
        wf.approve(db, chg_id, "Deadline extended per official page")
    assert _count("SELECT closes_at::text FROM opportunity_call WHERE call_id = :c", c=call_id) == "2027-01-31"
    assert _count("SELECT version FROM opportunity_call WHERE call_id = :c", c=call_id) == 2
    assert _count("SELECT count(*) FROM published_version WHERE entity_id = :c", c=call_id) == 2
    assert _count("SELECT count(*) FROM review_event WHERE candidate_id = :c", c=chg_id) == 2


def test_robots_disallow_is_respected(clean_db, site, make_source):
    sid = make_source(site.url("blocked-site/opportunities.html"))
    res = _run(sid)
    assert res["status"] == "blocked"
    assert _count("SELECT health FROM source WHERE source_id = :s", s=sid) == "blocked"
    assert _count("SELECT count(*) FROM discovery_candidate") == 0


def test_dead_link_is_exception_not_closure(clean_db, site, make_source, as_role):
    iid = _inst(as_role)
    with as_role("admin") as db:
        db.exec("""INSERT INTO opportunity_call(institution_id, name, application_status, verification_status, publication_state,
                   last_verified_at, verified_by, official_url)
                   VALUES (:i, 'Existing call', 'open', 'verified', 'published', now(), :u, 'x')""", i=iid, u=db.user_id)
    sid = make_source(site.url("fixture-fund/gone.html"), institution_id=iid)
    for _ in range(3):
        res = _run(sid)
    assert res["status"] == "failed" and res["consecutive_failures"] == 3
    assert _count("SELECT application_status FROM opportunity_call WHERE institution_id = :i", i=iid) == "open"
    assert _count("SELECT count(*) FROM discovery_candidate WHERE kind = 'source_issue'") == 1
    assert _count("SELECT count(*) FROM notification WHERE kind = 'source_failure'") >= 1


def test_parser_drift_detected(clean_db, site, make_source):
    sid = make_source(site.url("fixture-fund/opportunities_broken.html"))
    res = _run(sid)
    assert res["status"] == "parser_drift"
    assert _count("SELECT health FROM source WHERE source_id = :s", s=sid) == "parser_drift"
    assert _count("SELECT count(*) FROM notification WHERE kind = 'parser_drift'") == 1


def test_rss_connector_with_keyword_filter(clean_db, site, make_source):
    sid = make_source(site.url("fixture-fund/feed.xml"), connector="rss",
                      config={"include_keywords": ["grant", "call for proposals"], "min_items": 1})
    res = _run(sid)
    assert res["items"] == 1
    x = _count("SELECT extracted FROM discovery_candidate")
    assert x["closes_at"] == "2026-12-30" and x["amount_min"] == 200000 and x["currency"] == "KES"


def test_rate_limit_per_domain(clean_db, site, make_source):
    sid = make_source(site.url("fixture-fund/opportunities_v1.html"))
    _run(sid)
    with system_session() as db:
        db.exec("UPDATE domain_state SET next_allowed_at = now() + interval '1 hour'")
    with pytest.raises(RateLimited):
        with system_session() as db:
            run_source(db, sid, force=True)


def test_unapproved_source_never_fetched(clean_db, site, make_source):
    sid = make_source(site.url("fixture-fund/opportunities_v1.html"), approve=False)
    assert _run(sid)["status"] == "skipped"
    assert _count("SELECT count(*) FROM crawl_run") == 0


def test_scheduler_is_idempotent_and_worker_runs_jobs(clean_db, site, make_source, as_role):
    sid = make_source(site.url("fixture-fund/opportunities_v1.html"), institution_id=_inst(as_role))
    now = datetime.now(timezone.utc)
    with system_session() as db:
        first = queue.schedule_due(db, now)
        second = queue.schedule_due(db, now)
    assert first == 2 and second == 0                                     # one source_check + one sweeps job per slot
    release_rate_limit()
    done = run_pending("test-worker")
    assert {d["status"] for d in done} == {"succeeded"}
    assert _count("SELECT count(*) FROM discovery_candidate WHERE kind = 'new'") == 2


def test_transient_error_retries_with_backoff(clean_db, site, make_source):
    sid = make_source(site.url("error500"))
    with system_session() as db:
        queue.enqueue(db, "source_check", {"source_id": sid}, "t1")
    release_rate_limit()
    done = run_pending("w")
    assert done[0]["status"] == "retry"
    job = _count("SELECT row_to_json(j) FROM job j")
    assert job["status"] == "queued" and job["attempts"] == 1
    assert datetime.fromisoformat(job["run_after"]) > datetime.now(timezone.utc) + timedelta(seconds=30)
    assert _count("SELECT health FROM source WHERE source_id = :s", s=sid) == "degraded"
