"""Record editor screens (PRD FR-02)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from a2f.db import DB
from a2f.governance import editor
from a2f.web.core import check_csrf, flash, get_db, render, require

router = APIRouter(prefix="/edit")
LABEL = {"institution": "funder", "product": "product", "call": "call / funding window"}


def _options(db: DB, etype: str, rec: dict) -> dict:
    opts = {}
    for name, _l, kind, tax, _m in editor.FIELDS[etype]:
        if tax:
            opts[name] = db.all("SELECT code, label, parent_code FROM taxonomy_term WHERE taxonomy = :t AND active ORDER BY sort_order, label", t=tax)
        elif kind in ("country", "countries"):
            opts[name] = db.all("SELECT iso2 AS code, name AS label FROM country ORDER BY name")
        elif kind == "product":
            opts[name] = db.all("SELECT product_id AS code, name AS label FROM finance_product WHERE institution_id = :i ORDER BY name",
                                i=rec.get("institution_id"))
    return opts


@router.get("/{etype}/new")
def new_form(etype: str, request: Request, user=Depends(require("catalogue.edit")), db: DB = Depends(get_db)):
    if etype not in editor.FIELDS:
        return render(request, "error.html", {"code": 404, "message": "Unknown record type"}, 404)
    rec = {"institution_id": request.query_params.get("institution_id"), "product_id": request.query_params.get("product_id"),
           "countries": [], "location_tags": []}
    if rec["product_id"] and not rec["institution_id"]:
        rec["institution_id"] = db.scalar("SELECT institution_id FROM finance_product WHERE product_id = :p", p=rec["product_id"])
    if etype in ("product", "call") and not rec["institution_id"]:
        return render(request, "error.html", {"code": 400, "message": "Open the funder first, then use 'Add product' or 'Add call'."}, 400)
    if etype == "product":
        hq = db.scalar("SELECT hq_country FROM institution WHERE institution_id = :i", i=rec["institution_id"])
        rec["countries"] = [hq] if hq else []
        rec["instrument_class"], rec["access_route"] = "debt", "direct"
    parent = db.one("SELECT institution_id, display_name FROM institution WHERE institution_id = :i", i=rec["institution_id"]) if rec["institution_id"] else None
    return render(request, "edit_record.html", dict(etype=etype, label=LABEL[etype], rec=rec, eid=None, fields=editor.FIELDS[etype],
                                                    opts=_options(db, etype, rec), parent=parent))


@router.get("/{etype}/{eid}")
def edit_form(etype: str, eid: str, request: Request, user=Depends(require("catalogue.edit")), db: DB = Depends(get_db)):
    rec = editor._current(db, etype, eid)
    parent = db.one("SELECT institution_id, display_name FROM institution WHERE institution_id = :i", i=rec.get("institution_id")) \
        if etype != "institution" else None
    return render(request, "edit_record.html", dict(etype=etype, label=LABEL[etype], rec=rec, eid=eid, fields=editor.FIELDS[etype],
                                                    opts=_options(db, etype, rec), parent=parent))


def _dest(etype: str, eid: str, db: DB) -> str:
    if etype == "institution":
        return f"/institutions/{eid}"
    if etype == "product":
        return f"/products/{eid}"
    pid = db.scalar("SELECT product_id FROM opportunity_call WHERE call_id = :c", c=eid)
    return f"/products/{pid}#calls" if pid else f"/institutions/{db.scalar('SELECT institution_id FROM opportunity_call WHERE call_id = :c', c=eid)}"


@router.post("/{etype}/new", dependencies=[Depends(check_csrf)])
async def create(etype: str, request: Request, user=Depends(require("catalogue.edit")), db: DB = Depends(get_db)):
    form = await request.form()
    values = editor.parse_form(etype, form)
    eid = editor.save_record(db, etype, None, values, form.get("rationale", ""), parent={"institution_id": form.get("institution_id")})
    flash(request, f"{LABEL[etype].capitalize()} {eid} created as a draft. A reviewer must verify it against the official source before it can be published.")
    return RedirectResponse(_dest(etype, eid, db), 303)


@router.post("/{etype}/{eid}", dependencies=[Depends(check_csrf)])
async def update(etype: str, eid: str, request: Request, user=Depends(require("catalogue.edit")), db: DB = Depends(get_db)):
    form = await request.form()
    values = editor.parse_form(etype, form)
    editor.save_record(db, etype, eid, values, form.get("rationale", ""))
    status = db.one(f"SELECT verification_status, publication_state FROM {editor.TABLE[etype][0]} WHERE {editor.TABLE[etype][1]} = :i", i=eid)
    msg = "Saved."
    if status["verification_status"] == "needs_verification":
        msg += " Key details changed, so the record needs re-verification" + (" and has been taken out of published views until it is republished." if status["publication_state"] == "in_review" else ".")
    flash(request, msg)
    return RedirectResponse(_dest(etype, eid, db), 303)


@router.post("/product/{pid}/rules", dependencies=[Depends(check_csrf)])
async def rule_add(pid: str, request: Request, user=Depends(require("catalogue.edit")), db: DB = Depends(get_db)):
    form = await request.form()
    rid = editor.add_rule(db, pid, dict(form), form.get("rationale") or "Rule added in editor", supersedes=form.get("supersedes") or None)
    flash(request, f"Rule {rid} saved as a draft. It cannot exclude anyone until a publisher approves it.")
    return RedirectResponse(f"/products/{pid}#rules", 303)


@router.post("/rules/{rid}/withdraw", dependencies=[Depends(check_csrf)])
async def rule_withdraw(rid: str, request: Request, user=Depends(require("catalogue.edit")), db: DB = Depends(get_db)):
    form = await request.form()
    pid = editor.withdraw_rule(db, rid, form.get("rationale") or "")
    flash(request, f"Rule {rid} withdrawn (kept in history).")
    return RedirectResponse(f"/products/{pid}#rules", 303)


@router.post("/product/{pid}/documents", dependencies=[Depends(check_csrf)])
async def doc_add(pid: str, request: Request, user=Depends(require("catalogue.edit")), db: DB = Depends(get_db)):
    form = await request.form()
    editor.add_document(db, pid, form["document_code"], form["stage"], form["requirement_basis"], form.get("mandatory") == "yes",
                        form.get("note") or None, form.get("rationale") or "Document requirement set in editor")
    flash(request, "Document requirement saved.")
    return RedirectResponse(f"/products/{pid}#documents", 303)


@router.post("/documents/{rid}/remove", dependencies=[Depends(check_csrf)])
async def doc_remove(rid: str, request: Request, user=Depends(require("catalogue.edit")), db: DB = Depends(get_db)):
    form = await request.form()
    pid = editor.remove_document(db, rid, form.get("rationale") or "Removed in editor")
    flash(request, "Document requirement withdrawn (kept in history).")
    return RedirectResponse(f"/products/{pid}#documents", 303)


@router.post("/institution/{iid}/activity", dependencies=[Depends(check_csrf)])
async def activity(iid: str, request: Request, user=Depends(require("catalogue.publish")), db: DB = Depends(get_db)):
    form = await request.form()
    active = form.get("active") == "yes"
    editor.set_institution_activity(db, iid, active, form.get("rationale") or "")
    flash(request, "Funder marked active." if active else "Funder marked inactive: hidden from matching and default search, kept for history.")
    return RedirectResponse(f"/institutions/{iid}", 303)
