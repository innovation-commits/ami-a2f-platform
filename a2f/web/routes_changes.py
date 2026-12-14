"""Change log: one rolling record of every data change (PRD FR-04/FR-11; meeting request for a version-controlled tracking log).

Each row is one change: when, who, what record, what changed (before -> after) and why. The same query backs the page and
the downloads, so the downloaded sheet is always the full, current log rather than a new copy per edit.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from a2f.db import DB
from a2f.web.core import get_db, render, require

router = APIRouter()

ACTIONS = {
    "create": "Created", "edit": "Edited", "edit.material": "Edited key details (needs re-verification)",
    "verify": "Verified against official source", "publish": "Published", "suspended": "Suspended", "retired": "Retired",
    "superseded": "Superseded", "draft": "Returned to draft", "approve": "Approved", "reject": "Rejected",
    "new_version": "New rule version", "withdraw": "Withdrawn", "set": "Set", "mark_inactive": "Marked inactive",
    "mark_active": "Marked active", "triage": "Triaged", "request_verification": "Verification requested",
    "duplicate": "Marked duplicate", "rejected": "Rejected",
}
TYPES = {"institution": "Funder", "product": "Product", "call": "Call / window", "rule": "Eligibility rule",
         "document_requirement": "Document requirement", "candidate": "Discovery item", "source": "Source", "import": "Workbook import"}

SQL = """
WITH changes AS (
  SELECT e.created_at AS at, e.actor, e.actor_role, e.action, coalesce(e.entity_type, 'candidate') AS entity_type,
         coalesce(e.entity_id, e.candidate_id) AS entity_id, e.before_state, e.after_state, e.rationale
  FROM review_event e
  UNION ALL
  SELECT b.finished_at, b.imported_by, 'system', 'import.workbook', 'import', b.batch_id, NULL,
         jsonb_build_object('file', b.file_name, 'summary', b.summary), 'Workbook imported (read-only; every row in the migration ledger)'
  FROM import_batch b WHERE b.status = 'succeeded'
)
SELECT c.*, coalesce(u.display_name, c.actor) AS actor_name,
  CASE c.entity_type
    WHEN 'institution' THEN (SELECT display_name FROM institution WHERE institution_id = c.entity_id)
    WHEN 'product' THEN (SELECT p.name || ' — ' || i.display_name FROM finance_product p JOIN institution i USING (institution_id) WHERE p.product_id = c.entity_id)
    WHEN 'call' THEN (SELECT name FROM opportunity_call WHERE call_id = c.entity_id)
    WHEN 'rule' THEN (SELECT criterion_text FROM eligibility_rule WHERE rule_id = c.entity_id)
    WHEN 'document_requirement' THEN (SELECT document_code FROM document_requirement WHERE requirement_id = c.entity_id)
    WHEN 'candidate' THEN (SELECT coalesce(extracted->>'title', extracted->>'display_name') FROM discovery_candidate WHERE candidate_id = c.entity_id)
    WHEN 'import' THEN (SELECT file_name FROM import_batch WHERE batch_id = c.entity_id)
    ELSE NULL END AS entity_name
FROM changes c LEFT JOIN app_user u ON u.user_id = c.actor
WHERE (:etype = '' OR c.entity_type = :etype)
  AND (:q = '' OR c.entity_id ILIKE '%' || :q || '%' OR c.action ILIKE '%' || :q || '%' OR coalesce(c.rationale, '') ILIKE '%' || :q || '%'
       OR coalesce(u.display_name, c.actor) ILIKE '%' || :q || '%')
  AND (:d1 = '' OR c.at::date >= CAST(NULLIF(:d1, '') AS date))
  AND (:d2 = '' OR c.at::date <= CAST(NULLIF(:d2, '') AS date))
ORDER BY c.at DESC
"""


def label(action: str) -> str:
    tail = action.split(".", 1)[1] if "." in action else action
    if action == "import.workbook":
        return "Workbook imported"
    return ACTIONS.get(tail, tail.replace("_", " ").capitalize())


def describe_change(before, after) -> list[str]:
    before, after = before or {}, after or {}
    if isinstance(before, str):
        before = json.loads(before)
    if isinstance(after, str):
        after = json.loads(after)
    lines = []
    for k in sorted(set(before) | set(after)):
        if k in ("summary",) and isinstance(after.get(k), dict):
            continue
        b, a = before.get(k), after.get(k)
        if b == a:
            continue
        def fmt(v):
            if v in (None, "", []):
                return "—"
            if isinstance(v, list):
                return ", ".join(map(str, v))
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return f"{v:,.0f}" if float(v).is_integer() else f"{v:,}"
            return str(v)
        lines.append(f"{k.replace('_', ' ')}: {fmt(b)} → {fmt(a)}" if k in before else f"{k.replace('_', ' ')}: {fmt(a)}")
    return lines


def query(db: DB, request: Request, limit: int | None) -> tuple[list[dict], dict]:
    f = {k: (request.query_params.get(k) or "").strip() for k in ("etype", "q", "d1", "d2")}
    rows = db.all(SQL + (f" LIMIT {int(limit)}" if limit else ""), etype=f["etype"], q=f["q"], d1=f["d1"], d2=f["d2"])
    for r in rows:
        r["action_label"] = label(r["action"])
        r["type_label"] = TYPES.get(r["entity_type"], r["entity_type"])
        r["changes"] = describe_change(r["before_state"], r["after_state"])
    return rows, f


@router.get("/changes")
def changes(request: Request, user=Depends(require("catalogue.read_internal")), db: DB = Depends(get_db)):
    rows, f = query(db, request, 500)
    return render(request, "changes.html", {"rows": rows, "f": f, "types": TYPES, "qs": request.url.query})


COLUMNS = ["When (UTC)", "Who", "Role", "Action", "Record type", "Record ID", "Record", "What changed", "Reason"]


def _table(rows):
    for r in rows:
        yield [r["at"].strftime("%Y-%m-%d %H:%M") if r["at"] else "", r["actor_name"], r["actor_role"], r["action_label"], r["type_label"],
               r["entity_id"], r["entity_name"] or "", "\n".join(r["changes"]), r["rationale"] or ""]


@router.get("/changes.{fmt}")
def changes_download(fmt: str, request: Request, user=Depends(require("catalogue.read_internal")), db: DB = Depends(get_db)):
    rows, _ = query(db, request, None)
    db.audit("changes.download", detail={"format": fmt, "rows": len(rows)})
    name = f"A2F_change_log_{date.today().isoformat()}"
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(COLUMNS)
        w.writerows(_table(rows))
        return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                                 headers={"Content-Disposition": f"attachment; filename={name}.csv"})
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Change log"
    ws.append(COLUMNS)
    for row in _table(rows):
        ws.append(row)
    head = PatternFill("solid", fgColor="1F7776")
    for c in ws[1]:
        c.fill, c.font = head, Font(bold=True, color="FFFFFF", name="Poppins")
    band = PatternFill("solid", fgColor="F6F6F6")
    for i, row in enumerate(ws.iter_rows(min_row=2), start=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
            if i % 2 == 0:
                c.fill = band
    for col, width in zip("ABCDEFGHI", (17, 22, 12, 30, 18, 14, 40, 60, 50)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    info = wb.create_sheet("About")
    for line in ("AMI A2F platform change log", f"Generated {date.today().isoformat()} from the live database.",
                 "One row per change. The full history is re-exported each time, so this file replaces earlier copies.",
                 "Workbook-import rows summarise a whole file; row-by-row detail is in Admin → Imports & reconciliation."):
        info.append([line])
    buf = io.BytesIO()
    wb.save(buf)
    return StreamingResponse(iter([buf.getvalue()]), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f"attachment; filename={name}.xlsx"})
