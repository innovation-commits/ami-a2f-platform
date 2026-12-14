"""SME matching workspace, discovery inbox, source management, notifications, login."""
from __future__ import annotations

import json
from datetime import date, timedelta
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from a2f.auth import verify_password
from a2f.db import DB, system_session
from a2f.governance import workflow as wf
from a2f.jobs import queue
from a2f.matching.engine import OUTCOME_LABEL, OUTCOME_ORDER
from a2f.matching.service import match_profile
from a2f.web.core import check_csrf, flash, get_db, render, require, require_user

router = APIRouter()
CONSENT_VERSION = "consent-v1-2026-11"
CONSENT_TEXT = ("The business owner agreed that AMI may record the business information on this form to look for suitable finance "
                "options, that the information is used only for this purpose by the advisor and AMI administrators, and that it is "
                "deleted on the retention date. Matching results are guidance, not a funding decision.")


# ---------------------------------------------------------------- auth
@router.get("/login")
def login_form(request: Request):
    return render(request, "login.html", {"next": request.query_params.get("next", "/")})


@router.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...), next: str = Form("/")):
    with system_session() as db:
        u = db.one("SELECT * FROM app_user WHERE email = :e AND active", e=email.strip().lower())
        ok = bool(u) and verify_password(u["password_hash"], password)
        db.exec("INSERT INTO audit_log(actor, actor_role, action, detail, ip) VALUES (:a, :r, :act, CAST(:d AS jsonb), :ip)",
                a=u["user_id"] if u else email[:80], r=u["role"] if u else "anonymous", act="auth.login" if ok else "auth.login_failed",
                d=json.dumps({}), ip=request.client.host if request.client else None)
        if ok:
            db.exec("UPDATE app_user SET last_login_at = now() WHERE user_id = :u", u=u["user_id"])
    if not ok:
        flash(request, "Email or password not recognised.", "err")
        return RedirectResponse("/login", 303)
    request.session.clear()
    request.session["uid"] = u["user_id"]
    dest = next if next.startswith("/") and not next.startswith("//") else "/"
    return RedirectResponse(dest, 303)


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


# ---------------------------------------------------------------- matching
ATTR_ORDER = ["country", "location_tag", "legal_form", "years_operating", "annual_turnover", "turnover_meets_usd_100k", "employees",
              "stage", "sector", "purpose", "funding_amount", "instruments_acceptable", "local_ownership_pct", "women_ownership_pct",
              "women_owned_or_led", "founder_age", "founder_african", "group_type", "group_members", "group_composition_met",
              "group_registered_months", "marginalised_staff_pct", "has_prototype", "proof_of_concept_revenue", "diaspora_donor",
              "matching_funds", "impact_case", "offtaker", "bank_account", "credit_ok", "collateral_available", "venture_scale"]


def _form_meta(db: DB) -> dict:
    attrs = {a["code"]: a for a in db.all("SELECT * FROM sme_attribute")}
    opts = {}
    for a in attrs.values():
        if a["taxonomy"]:
            opts[a["code"]] = db.all("SELECT code, label FROM taxonomy_term WHERE taxonomy = :t ORDER BY sort_order", t=a["taxonomy"])
    docs = db.all("""SELECT t.code, t.label, p.label AS grp FROM taxonomy_term t LEFT JOIN taxonomy_term p ON p.taxonomy = 'document_type' AND p.code = t.parent_code
                     WHERE t.taxonomy = 'document_type' AND t.parent_code IS NOT NULL ORDER BY p.sort_order, t.sort_order""")
    return {"attrs": [attrs[c] for c in ATTR_ORDER if c in attrs], "opts": opts, "docs": docs,
            "countries": db.all("SELECT iso2, name, currency FROM country ORDER BY name")}


def _parse_profile(form, meta) -> dict:
    out = {}
    for a in meta["attrs"]:
        c, t = a["code"], a["data_type"]
        if t == "money":
            amt, cur = form.get(f"{c}__amount"), form.get(f"{c}__currency")
            if amt not in (None, ""):
                out[c] = {"amount": float(amt), "currency": cur or None}
        elif t == "multi_enum":
            v = form.getlist(c)
            if v:
                out[c] = v
        elif t == "boolean":
            v = form.get(c)
            if v in ("yes", "no"):
                out[c] = v == "yes"
        elif t in ("number", "percent"):
            v = form.get(c)
            if v not in (None, ""):
                out[c] = float(v)
        else:
            v = form.get(c)
            if v not in (None, ""):
                out[c] = v
    return out


@router.get("/match")
def match_home(request: Request, user=Depends(require("match.use")), db: DB = Depends(get_db)):
    profiles = db.all("""SELECT s.*, (SELECT max(run_at) FROM match_run m WHERE m.sme_profile_id = s.sme_profile_id) AS last_run,
                            (SELECT bool_or(stale) FROM match_run m WHERE m.sme_profile_id = s.sme_profile_id) AS any_stale
                         FROM sme_profile s ORDER BY s.created_at DESC""")
    return render(request, "match_home.html", {"profiles": profiles, **_form_meta(db), "consent_text": CONSENT_TEXT, "edit": None})


@router.post("/match/profiles", dependencies=[Depends(check_csrf)])
async def match_create(request: Request, user=Depends(require("match.use")), db: DB = Depends(get_db)):
    form = await request.form()
    if form.get("consent") != "yes":
        flash(request, "Record the SME's consent before saving a profile.", "err")
        return RedirectResponse("/match", 303)
    meta = _form_meta(db)
    attrs = _parse_profile(form, meta)
    sid = db.scalar("""INSERT INTO sme_profile(label, created_by, consent_obtained, consent_recorded_at, consent_text_version, attributes,
                           documents_held, retention_until)
                       VALUES (:l, :u, true, now(), :v, CAST(:a AS jsonb), :d, :r) RETURNING sme_profile_id""",
                    l=(form.get("label") or "Unnamed SME")[:80], u=db.user_id, v=CONSENT_VERSION, a=json.dumps(attrs),
                    d=form.getlist("documents_held"), r=date.today() + timedelta(days=int(form.get("retention_days") or 365)))
    db.audit("sme_profile.create", "sme_profile", sid, {"fields": sorted(attrs)})
    out = match_profile(db, sid, scope=form.get("scope") or "published_only")
    return RedirectResponse(f"/match/runs/{out['match_run_id']}", 303)


@router.post("/match/profiles/{sid}/run", dependencies=[Depends(check_csrf)])
def match_rerun(sid: str, request: Request, scope: str = Form("published_only"), user=Depends(require("match.use")), db: DB = Depends(get_db)):
    out = match_profile(db, sid, scope=scope)
    return RedirectResponse(f"/match/runs/{out['match_run_id']}", 303)


@router.get("/match/runs/{rid}")
def match_run_view(rid: str, request: Request, user=Depends(require("match.use")), db: DB = Depends(get_db)):
    run = db.one("SELECT m.*, s.label, s.attributes, s.documents_held, s.consent_text_version, s.retention_until FROM match_run m JOIN sme_profile s USING (sme_profile_id) WHERE match_run_id = :r", r=rid)
    if not run:
        return render(request, "error.html", {"code": 404, "message": "Match run not found or not yours."}, 404)
    overrides = {o["product_id"]: o for o in db.all("SELECT * FROM shortlist_override WHERE match_run_id = :r", r=rid)}
    res = run["results"]
    groups = {o: [r for r in res["results"] if r["outcome"] == o] for o in OUTCOME_ORDER}
    labels = {a["code"]: a["label"] for a in db.all("SELECT code, label FROM sme_attribute")}
    return render(request, "match_run.html", dict(run=run, res=res, groups=groups, OUTCOME_LABEL=OUTCOME_LABEL, overrides=overrides, labels=labels))


@router.post("/match/runs/{rid}/override", dependencies=[Depends(check_csrf)])
def match_override(rid: str, request: Request, product_id: str = Form(...), action: str = Form(...), rationale: str = Form(...),
                   user=Depends(require("match.use")), db: DB = Depends(get_db)):
    if len(rationale.strip()) < 10:
        flash(request, "Give a rationale of at least 10 characters.", "err")
        return RedirectResponse(f"/match/runs/{rid}", 303)
    db.exec("""INSERT INTO shortlist_override(match_run_id, product_id, action, rationale, created_by) VALUES (:r, :p, :a, :w, :u)
               ON CONFLICT (match_run_id, product_id) DO UPDATE SET action = EXCLUDED.action, rationale = EXCLUDED.rationale""",
            r=rid, p=product_id, a=action, w=rationale, u=db.user_id)
    db.audit("match.override", "match_run", rid, {"product_id": product_id, "action": action, "rationale": rationale})
    flash(request, "Shortlist note recorded. The eligibility outcome itself is unchanged.")
    return RedirectResponse(f"/match/runs/{rid}", 303)


# ---------------------------------------------------------------- discovery inbox
@router.get("/discovery")
def inbox(request: Request, user=Depends(require("discovery.read")), db: DB = Depends(get_db)):
    status = request.query_params.get("status", "open")
    kind = request.query_params.get("kind", "")
    where = "status IN ('discovered','triaged','needs_verification','verified')" if status == "open" else "status = :s"
    rows = db.all(f"""SELECT c.*, s.name AS source_name FROM discovery_candidate c LEFT JOIN source s USING (source_id)
                      WHERE {where} AND (:k = '' OR kind = :k) ORDER BY
                      CASE status WHEN 'verified' THEN 0 WHEN 'needs_verification' THEN 1 WHEN 'triaged' THEN 2 ELSE 3 END, created_at DESC LIMIT 300""",
                  s=status, k=kind)
    counts = {r["status"]: r["n"] for r in db.all("SELECT status, count(*) AS n FROM discovery_candidate GROUP BY 1")}
    return render(request, "inbox.html", dict(rows=rows, status=status, kind=kind, counts=counts))


@router.get("/discovery/{cid}")
def candidate(cid: str, request: Request, user=Depends(require("discovery.read")), db: DB = Depends(get_db)):
    c = db.one("SELECT c.*, s.name AS source_name, s.url AS source_url FROM discovery_candidate c LEFT JOIN source s USING (source_id) WHERE candidate_id = :c", c=cid)
    if not c:
        return render(request, "error.html", {"code": 404, "message": "Candidate not found."}, 404)
    matched = None
    if c["matched_entity_id"] and c["entity_type"] == "call":
        matched = db.one("SELECT * FROM opportunity_call WHERE call_id = :i", i=c["matched_entity_id"])
    elif c["matched_entity_id"] and c["entity_type"] in ("institution", "product"):
        matched = db.one("SELECT institution_id, display_name FROM institution WHERE institution_id = :i", i=c["matched_entity_id"])
    title = c["extracted"].get("title") or c["extracted"].get("display_name") or ""
    dupes = db.all("""SELECT call_id AS id, name, 'call' AS t, similarity(name, :n) AS s FROM opportunity_call WHERE similarity(name, :n) > 0.3
                      UNION ALL SELECT institution_id, display_name, 'institution', similarity(display_name, :n) FROM institution WHERE similarity(display_name, :n) > 0.3
                      ORDER BY s DESC LIMIT 5""", n=title) if title else []
    snap = db.one("SELECT snapshot_id, url, fetched_at, checksum, length(content) AS size FROM snapshot WHERE snapshot_id = :s", s=c["snapshot_id"]) if c["snapshot_id"] else None
    events = db.all("SELECT * FROM review_event WHERE candidate_id = :c ORDER BY created_at", c=cid)
    institutions = db.all("SELECT institution_id, display_name FROM institution WHERE NOT is_demo AND merged_into IS NULL ORDER BY display_name")
    return render(request, "candidate.html", dict(c=c, matched=matched, dupes=dupes, snap=snap, events=events, institutions=institutions))


@router.get("/snapshots/{sid}")
def snapshot_view(sid: str, request: Request, user=Depends(require("discovery.read")), db: DB = Depends(get_db)):
    s = db.one("SELECT * FROM snapshot WHERE snapshot_id = :s", s=sid)
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(f"Snapshot {sid} of {s['url']} fetched {s['fetched_at']} (sha256 {s['checksum']})\n"
                             f"Stored as text for evidence; not rendered.\n\n{s['content'] or ''}")


@router.post("/discovery/{cid}/{action}", dependencies=[Depends(check_csrf)])
async def candidate_action(cid: str, action: str, request: Request, user=Depends(require_user), db: DB = Depends(get_db)):
    form = await request.form()
    note = form.get("note") or None
    if action == "triage":
        wf.triage(db, cid, note)
    elif action == "request_verification":
        wf.request_verification(db, cid, note)
    elif action == "edit":
        fields = {k[2:]: v for k, v in form.items() if k.startswith("f_")}
        wf.edit(db, cid, fields, note)
    elif action == "verify":
        wf.verify(db, cid, form.get("evidence_url", ""), form.get("excerpt", ""), form.get("source_type", "official_page"), note)
    elif action == "approve":
        wf.approve(db, cid, form.get("rationale", ""), form.get("institution_id") or None, form.get("product_id") or None)
    elif action == "reject":
        wf.reject(db, cid, form.get("reason", ""), form.get("duplicate_of") or None)
    else:
        raise wf.WorkflowError("unknown action")
    flash(request, f"Candidate {cid}: {action.replace('_', ' ')} recorded.")
    return RedirectResponse(f"/discovery/{cid}", 303)


# ---------------------------------------------------------------- sources
@router.get("/sources")
def sources(request: Request, user=Depends(require("sources.read")), db: DB = Depends(get_db)):
    rows = db.all("""SELECT s.*, i.display_name AS institution,
                       (SELECT count(*) FROM crawl_run r WHERE r.source_id = s.source_id) AS runs
                     FROM source s LEFT JOIN institution i USING (institution_id)
                     ORDER BY s.active DESC, CASE s.health WHEN 'failing' THEN 0 WHEN 'blocked' THEN 1 WHEN 'parser_drift' THEN 2 WHEN 'degraded' THEN 3 ELSE 4 END,
                     s.source_class, s.name""")
    jobs = db.all("SELECT * FROM job ORDER BY created_at DESC LIMIT 15")
    institutions = db.all("SELECT institution_id, display_name FROM institution WHERE merged_into IS NULL ORDER BY display_name")
    return render(request, "sources.html", dict(rows=rows, jobs=jobs, institutions=institutions))


@router.get("/sources/{sid}")
def source_detail(sid: str, request: Request, user=Depends(require("sources.read")), db: DB = Depends(get_db)):
    s = db.one("SELECT s.*, i.display_name AS institution FROM source s LEFT JOIN institution i USING (institution_id) WHERE source_id = :s", s=sid)
    runs = db.all("SELECT * FROM crawl_run WHERE source_id = :s ORDER BY started_at DESC LIMIT 30", s=sid)
    dom = db.one("SELECT * FROM domain_state WHERE domain = :d", d=urlparse(s["url"]).netloc.lower())
    return render(request, "source.html", dict(s=s, runs=runs, dom=dom, config=json.dumps(s["parser_config"], indent=2)))


@router.post("/sources", dependencies=[Depends(check_csrf)])
async def source_add(request: Request, user=Depends(require("sources.manage")), db: DB = Depends(get_db)):
    form = await request.form()
    url = form["url"].strip()
    if not url.startswith(("http://", "https://")):
        flash(request, "Enter a full http(s) URL.", "err")
        return RedirectResponse("/sources", 303)
    try:
        cfg = json.loads(form.get("parser_config") or "{}")
    except json.JSONDecodeError:
        flash(request, "Parser configuration must be valid JSON.", "err")
        return RedirectResponse("/sources", 303)
    sid = db.scalar("""INSERT INTO source(name, url, domain, institution_id, source_class, connector_type, parser_config, cadence_minutes,
                           min_interval_seconds, country_tags, owner_user_id, terms_note)
                       VALUES (:n, :u, :d, :i, :sc, :ct, CAST(:p AS jsonb), :cad, :mi, :tags, :o, :tn)
                       ON CONFLICT (url) DO NOTHING RETURNING source_id""",
                    n=form["name"], u=url, d=urlparse(url).netloc.lower(), i=form.get("institution_id") or None,
                    sc=form.get("source_class", "official"), ct=form.get("connector_type", "html_listing"), p=json.dumps(cfg),
                    cad=int(form.get("cadence_minutes") or 1440), mi=int(form.get("min_interval_seconds") or 10),
                    tags=[c for c in (form.get("country_tags") or "").replace(" ", "").split(",") if c], o=db.user_id, tn=form.get("terms_note"))
    if not sid:
        flash(request, "That URL is already registered.", "err")
        return RedirectResponse("/sources", 303)
    db.audit("source.create", "source", sid, {"url": url})
    flash(request, "Source added as inactive. An admin must review site terms and robots.txt, then approve it before any fetch.")
    return RedirectResponse(f"/sources/{sid}", 303)


@router.post("/sources/{sid}/{action}", dependencies=[Depends(check_csrf)])
async def source_action(sid: str, action: str, request: Request, user=Depends(require_user), db: DB = Depends(get_db)):
    form = await request.form()
    from a2f.auth import can
    if action == "approve":
        if not can(user["role"], "sources.approve"):
            raise wf.Forbidden("only admins approve sources")
        db.exec("UPDATE source SET approved_by = :u, approved_at = now(), active = true, terms_note = coalesce(:t, terms_note) WHERE source_id = :s",
                u=db.user_id, s=sid, t=form.get("terms_note") or None)
        db.audit("source.approve", "source", sid, {"terms_note": form.get("terms_note")})
        flash(request, "Source approved and activated. The worker will fetch it on its cadence.")
    elif action == "deactivate":
        if not can(user["role"], "sources.manage"):
            raise wf.Forbidden("not allowed")
        db.exec("UPDATE source SET active = false WHERE source_id = :s", s=sid)
        db.audit("source.deactivate", "source", sid)
        flash(request, "Source deactivated (kept for history).")
    elif action == "run":
        if not can(user["role"], "sources.run"):
            raise wf.Forbidden("not allowed")
        if not db.scalar("SELECT approved_at FROM source WHERE source_id = :s", s=sid):
            raise wf.WorkflowError("approve the source before running it")
        jid = queue.enqueue(db, "source_check", {"source_id": sid}, f"manual:{sid}:{date.today()}:{db.scalar('SELECT count(*) FROM crawl_run WHERE source_id = :s', s=sid)}")
        db.audit("source.run_requested", "source", sid, {"job_id": jid})
        flash(request, f"Check queued as {jid}. The background worker runs it within its next tick.")
    elif action == "config":
        if not can(user["role"], "sources.manage"):
            raise wf.Forbidden("not allowed")
        cfg = json.loads(form.get("parser_config") or "{}")
        db.exec("UPDATE source SET parser_config = CAST(:p AS jsonb), connector_type = :c, cadence_minutes = :cad WHERE source_id = :s",
                p=json.dumps(cfg), c=form.get("connector_type"), cad=int(form.get("cadence_minutes") or 1440), s=sid)
        db.audit("source.configure", "source", sid, cfg)
        flash(request, "Configuration saved.")
    return RedirectResponse(f"/sources/{sid}", 303)


# ---------------------------------------------------------------- notifications
@router.get("/notifications")
def notifications(request: Request, user=Depends(require_user), db: DB = Depends(get_db)):
    rows = db.all("""SELECT * FROM notification WHERE recipient_role IN (:r, 'all') OR :r = 'admin'
                     ORDER BY (read_at IS NULL) DESC, created_at DESC LIMIT 200""", r=user["role"])
    return render(request, "notifications.html", {"rows": rows})


@router.post("/notifications/read", dependencies=[Depends(check_csrf)])
def notifications_read(request: Request, user=Depends(require_user), db: DB = Depends(get_db)):
    db.exec("UPDATE notification SET read_at = now() WHERE read_at IS NULL AND (recipient_role IN (:r, 'all') OR :r = 'admin')", r=user["role"])
    return RedirectResponse("/notifications", 303)


# ---------------------------------------------------------------- own account
@router.get("/account")
def account(request: Request, user=Depends(require_user)):
    return render(request, "account.html", {})


@router.post("/account/password", dependencies=[Depends(check_csrf)])
def change_password(request: Request, current: str = Form(...), new: str = Form(...), confirm: str = Form(...),
                    user=Depends(require_user)):
    from a2f.auth import hash_password
    if user.get("api"):
        raise wf.Forbidden("API keys have no password")
    if new != confirm or len(new) < 12:
        flash(request, "The new passwords must match and be at least 12 characters.", "err")
        return RedirectResponse("/account", 303)
    with system_session() as db:
        row = db.one("SELECT password_hash FROM app_user WHERE user_id = :u", u=user["user_id"])
        if not row or not verify_password(row["password_hash"], current):
            flash(request, "Your current password is not correct.", "err")
            return RedirectResponse("/account", 303)
        db.exec("UPDATE app_user SET password_hash = :h WHERE user_id = :u", h=hash_password(new), u=user["user_id"])
        db.exec("INSERT INTO audit_log(actor, actor_role, action, entity_type, entity_id) VALUES (:u, :r, 'user.password_change', 'app_user', :u)",
                u=user["user_id"], r=user["role"])
    flash(request, "Password changed.")
    return RedirectResponse("/account", 303)
