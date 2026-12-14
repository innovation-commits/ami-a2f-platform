"""Admin and governance: users, roles, taxonomies, field dictionary, audit log, imports/reconciliation, decisions, API keys."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request, UploadFile
from fastapi.responses import RedirectResponse

from a2f.auth import PERMISSIONS, ROLES, can, hash_password, new_api_key
from a2f.db import DB, system_session
from a2f.web.core import check_csrf, flash, get_db, render, require

router = APIRouter(prefix="/admin")


@router.get("")
def admin_home(request: Request, user=Depends(require("admin.audit")), db: DB = Depends(get_db)):
    tab = request.query_params.get("tab", "users" if can(user["role"], "admin.users") else "audit")
    ctx: dict = {"tab": tab}
    if tab == "users" and can(user["role"], "admin.users"):
        ctx["users"] = db.all("SELECT user_id, email, display_name, role, active, is_demo, last_login_at FROM app_user ORDER BY role, email")
        ctx["keys"] = db.all("SELECT key_id, label, role, created_at, revoked_at FROM api_key ORDER BY created_at DESC")
        ctx["roles"] = ROLES
        ctx["matrix"] = PERMISSIONS
    elif tab == "taxonomies":
        ctx["taxes"] = db.all("SELECT * FROM taxonomy ORDER BY taxonomy")
        sel = request.query_params.get("t", "institution_type")
        ctx["sel"] = sel
        ctx["terms"] = db.all("SELECT * FROM taxonomy_term WHERE taxonomy = :t ORDER BY sort_order, code", t=sel)
    elif tab == "dictionary":
        ctx["attrs"] = db.all("SELECT * FROM sme_attribute ORDER BY v0_section, sort_order")
        ctx["columns"] = db.all("""SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns
                                   WHERE table_schema = 'public' AND table_name IN ('institution','finance_product','opportunity_call',
                                   'eligibility_rule','document_requirement','evidence','source','discovery_candidate','programme','sme_profile','match_run')
                                   ORDER BY table_name, ordinal_position""")
    elif tab == "audit":
        q = request.query_params.get("q", "")
        ctx["q"] = q
        ctx["audit"] = db.all("""SELECT * FROM audit_log WHERE (:q = '' OR action ILIKE '%' || :q || '%' OR entity_id = :q OR actor = :q)
                                 ORDER BY at DESC LIMIT 300""", q=q)
    elif tab == "imports":
        ctx["batches"] = db.all("SELECT * FROM import_batch ORDER BY started_at DESC")
        ctx["recon"] = db.all("""SELECT file_name, sheet_name, disposition, count(*) AS n FROM import_ledger GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""")
        disp = request.query_params.get("disposition", "needs_review")
        ctx["disposition"] = disp
        ctx["ledger"] = db.all("""SELECT * FROM import_ledger WHERE (:d = 'all' OR disposition = :d) ORDER BY file_name, sheet_name,
                                  CASE WHEN row_ref ~ '^[0-9]+$' THEN lpad(row_ref, 6, '0') ELSE row_ref END LIMIT 500""", d=disp)
    elif tab == "decisions":
        ctx["decisions"] = db.all("SELECT * FROM decision_log ORDER BY created_at")
    return render(request, "admin.html", ctx)


@router.post("/users", dependencies=[Depends(check_csrf)])
def user_create(request: Request, email: str = Form(...), name: str = Form(...), role: str = Form(...), password: str = Form(...),
                user=Depends(require("admin.users")), db: DB = Depends(get_db)):
    if role not in ROLES or len(password) < 12:
        flash(request, "Choose a valid role and a password of at least 12 characters.", "err")
        return RedirectResponse("/admin?tab=users", 303)
    uid = db.scalar("""INSERT INTO app_user(email, display_name, role, password_hash) VALUES (:e, :n, :r, :h)
                       ON CONFLICT (email) DO NOTHING RETURNING user_id""", e=email.lower().strip(), n=name, r=role, h=hash_password(password))
    if uid:
        db.audit("user.create", "app_user", uid, {"role": role})
        flash(request, f"User {email} created as {role}.")
    else:
        flash(request, "A user with that email already exists.", "err")
    return RedirectResponse("/admin?tab=users", 303)


@router.post("/users/{uid}/update", dependencies=[Depends(check_csrf)])
def user_update(uid: str, request: Request, role: str = Form(...), active: str = Form("on"),
                user=Depends(require("admin.users")), db: DB = Depends(get_db)):
    if uid == user["user_id"] and (role != "admin" or active != "on"):
        flash(request, "You cannot remove your own admin access.", "err")
        return RedirectResponse("/admin?tab=users", 303)
    db.exec("UPDATE app_user SET role = :r, active = :a WHERE user_id = :u", r=role, a=active == "on", u=uid)
    db.audit("user.update", "app_user", uid, {"role": role, "active": active == "on"})
    flash(request, "User updated.")
    return RedirectResponse("/admin?tab=users", 303)


@router.post("/api-keys", dependencies=[Depends(check_csrf)])
def api_key_create(request: Request, label: str = Form(...), role: str = Form("external_viewer"),
                   user=Depends(require("admin.users")), db: DB = Depends(get_db)):
    raw, h = new_api_key()
    kid = db.scalar("INSERT INTO api_key(label, role, key_hash, created_by) VALUES (:l, :r, :h, :u) RETURNING key_id", l=label, r=role, h=h, u=db.user_id)
    db.audit("api_key.create", "api_key", kid, {"role": role})
    flash(request, f"API key {kid} created. Copy it now; it will not be shown again: {raw}")
    return RedirectResponse("/admin?tab=users", 303)


@router.post("/api-keys/{kid}/revoke", dependencies=[Depends(check_csrf)])
def api_key_revoke(kid: str, request: Request, user=Depends(require("admin.users")), db: DB = Depends(get_db)):
    db.exec("UPDATE api_key SET revoked_at = now() WHERE key_id = :k", k=kid)
    db.audit("api_key.revoke", "api_key", kid)
    return RedirectResponse("/admin?tab=users", 303)


@router.post("/taxonomies/{tax}", dependencies=[Depends(check_csrf)])
def term_add(tax: str, request: Request, code: str = Form(...), label: str = Form(...), parent: str = Form(""),
             user=Depends(require("admin.taxonomy")), db: DB = Depends(get_db)):
    code = code.strip().lower().replace(" ", "_") if tax != "location_tag" else code.strip().upper()
    db.exec("""INSERT INTO taxonomy_term(taxonomy, code, label, parent_code, sort_order) VALUES (:t, :c, :l, :p, 900)
               ON CONFLICT (taxonomy, code) DO UPDATE SET label = EXCLUDED.label, active = true""", t=tax, c=code, l=label, p=parent or None)
    db.audit("taxonomy.term_upsert", "taxonomy", f"{tax}:{code}", {"label": label})
    flash(request, f"Term '{code}' saved in {tax}. No schema change needed.")
    return RedirectResponse(f"/admin?tab=taxonomies&t={tax}", 303)


@router.post("/countries", dependencies=[Depends(check_csrf)])
def country_add(request: Request, iso2: str = Form(...), name: str = Form(...), currency: str = Form(""), region: str = Form(""),
                user=Depends(require("admin.taxonomy")), db: DB = Depends(get_db)):
    db.exec("""INSERT INTO country(iso2, name, currency, region, in_scope) VALUES (:i, :n, :c, :r, true)
               ON CONFLICT (iso2) DO UPDATE SET name = EXCLUDED.name, in_scope = true""",
            i=iso2.upper()[:2], n=name, c=(currency or None) and currency.upper()[:3], r=region or None)
    db.audit("country.upsert", "country", iso2.upper())
    flash(request, f"Country {name} added to scope. No schema change needed.")
    return RedirectResponse("/admin?tab=taxonomies", 303)


@router.post("/import", dependencies=[Depends(check_csrf)])
async def import_upload(request: Request, file: UploadFile, user=Depends(require("admin.import"))):
    """Batch import of a recognised legacy workbook (read-only, idempotent). Runs with the owner role, audited."""
    from a2f.importers.workbooks import ImportError_, import_workbook
    suffix = Path(file.filename or "upload.xlsx").suffix
    if suffix.lower() not in (".xlsx", ".xlsm", ".xls"):
        flash(request, "Upload an .xlsx, .xlsm or .xls workbook.", "err")
        return RedirectResponse("/admin?tab=imports", 303)
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / Path(file.filename).name
        p.write_bytes(await file.read())
        try:
            with system_session(owner=True) as db:
                out = import_workbook(db, p, actor=user["user_id"])
                db.audit("import.workbook", "import_batch", out.get("batch_id"), {"file": p.name, "skipped": out.get("skipped")})
        except ImportError_ as e:
            flash(request, f"Import refused: {e}", "err")
            return RedirectResponse("/admin?tab=imports", 303)
    flash(request, "Already imported (identical file): nothing changed." if out.get("skipped") else f"Imported {p.name}: batch {out['batch_id']}.")
    return RedirectResponse("/admin?tab=imports&disposition=all", 303)
