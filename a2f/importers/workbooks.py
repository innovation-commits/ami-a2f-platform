"""Read-only importers for the legacy workbooks.

Principles (PRD §6):
  * The workbook is never modified. Every data row gets an import_ledger entry with its original values,
    sheet and row pointer, and a disposition: imported / merged / split / excluded / needs_review / failed.
  * Nothing imported is verified or published. Historical "open" labels are kept as text only.
  * Workbook formulas are not executed by the platform. Their logic is translated into atomic rules
    (see mappings/kenya_directory_2026.yaml) and the formula text is preserved in the ledger.
  * Re-running an import of the same file is a no-op (import_batch.file_sha256 is unique).
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import openpyxl
import yaml

from a2f.db import DB

MAPPINGS = Path(__file__).parent / "mappings"
KENYA_SHEETS = {"Directory", "Document Matrix", "Landscape & Sources", "SME Profile", "Funder Pathway",
                "Eligibility Rules", "Form Extracts"}
V0_SHEETS = {"FI Database Structure", "FI Database Field Description"}

MATRIX_CODE = {
    "R": ("application", "published", True),
    "C": ("due_diligence", "common_due_diligence", False),
    "I": ("stage_triggered", "if_applicable", False),
    "N": ("not_stated", "not_stated", False),
}


class ImportError_(Exception):
    pass


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def jsonable(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def row_dict(ws, row: int, header_row: int | None = None, max_col: int | None = None) -> dict:
    """Original values of a row keyed by header text (or column letter)."""
    out = {}
    max_col = max_col or ws.max_column
    for c in range(1, max_col + 1):
        v = ws.cell(row, c).value
        if v in (None, ""):
            continue
        key = ws.cell(header_row, c).value if header_row else None
        key = f"{openpyxl.utils.get_column_letter(c)}:{key}" if key else openpyxl.utils.get_column_letter(c)
        out[key] = jsonable(v)
    return out


def norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def domain_of(url: str | None) -> str | None:
    if not url:
        return None
    d = urlparse(url).netloc.lower()
    return d[4:] if d.startswith("www.") else d


class Ledger:
    def __init__(self, db: DB, batch_id: str, file_name: str):
        self.db, self.batch_id, self.file_name = db, batch_id, file_name
        self.counts: dict[str, dict[str, int]] = {}

    def add(self, sheet: str, row_ref: str, kind: str, original: dict, disposition: str,
            reason: str | None = None, refs: list[str] | None = None) -> None:
        self.db.exec(
            """INSERT INTO import_ledger(batch_id, file_name, sheet_name, row_ref, record_kind, original,
                                         disposition, reason, target_refs)
               VALUES (:b, :f, :s, :r, :k, CAST(:o AS jsonb), :d, :why, :refs)""",
            b=self.batch_id, f=self.file_name, s=sheet, r=str(row_ref), k=kind,
            o=json.dumps(original, default=str), d=disposition, why=reason, refs=refs or [])
        self.counts.setdefault(sheet, {}).setdefault(disposition, 0)
        self.counts[sheet][disposition] += 1


# ---------------------------------------------------------------- shared writers
def find_institution(db: DB, name: str) -> dict | None:
    n = norm_name(name)
    for r in db.all("SELECT institution_id, display_name, aliases FROM institution WHERE merged_into IS NULL"):
        if norm_name(r["display_name"]) == n or n in [norm_name(a) for a in r["aliases"]]:
            return r
    return None


def upsert_source(db: DB, url: str, name: str, source_class: str, institution_id: str | None = None,
                  publisher: str | None = None, country_tags: list[str] | None = None) -> str:
    existing = db.one("SELECT source_id FROM source WHERE url = :u", u=url)
    if existing:
        return existing["source_id"]
    return db.scalar(
        """INSERT INTO source(name, url, domain, publisher, institution_id, source_class, connector_type,
                              country_tags, active, terms_note)
           VALUES (:n, :u, :d, :p, :i, :c, 'none', :ct, false,
                   'Registered from legacy workbook. Not approved for monitoring until an admin reviews site terms and robots.txt.')
           RETURNING source_id""",
        n=name[:200], u=url, d=domain_of(url) or "unknown", p=publisher, i=institution_id, c=source_class,
        ct=country_tags or [])


def add_evidence(db: DB, entity_type: str, entity_id: str, url_or_file: str, excerpt: str | None,
                 observed_at: str, source_type: str = "legacy_workbook", field: str | None = None,
                 source_id: str | None = None, value: str | None = None) -> str:
    return db.scalar(
        """INSERT INTO evidence(entity_type, entity_id, field_name, asserted_value, source_type, source_id,
                                url_or_file, excerpt, observed_at, confidence, review_state, created_by)
           VALUES (:et, :eid, :f, :v, :st, :sid, :u, :x, :o, 'unreviewed', 'unreviewed', 'importer')
           RETURNING evidence_id""",
        et=entity_type, eid=entity_id, f=field, v=value, st=source_type, sid=source_id, u=url_or_file,
        x=(excerpt or "")[:4000], o=observed_at)


def start_batch(db: DB, path: Path, actor: str) -> tuple[str | None, dict | None]:
    digest = sha256(path)
    prior = db.one("SELECT batch_id, status, summary FROM import_batch WHERE file_sha256 = :h", h=digest)
    if prior and prior["status"] == "succeeded":
        return None, {"skipped": True, "reason": "identical file already imported", "batch_id": prior["batch_id"]}
    if prior:
        raise ImportError_(f"A previous import of this file ({prior['batch_id']}) did not finish. "
                           "Restore the database from backup or remove that batch before retrying.")
    bid = db.scalar("INSERT INTO import_batch(file_name, file_sha256, imported_by) VALUES (:f, :h, :a) RETURNING batch_id",
                    f=path.name, h=digest, a=actor)
    return bid, None


def finish_batch(db: DB, batch_id: str, summary: dict) -> None:
    db.exec("UPDATE import_batch SET status = 'succeeded', finished_at = now(), summary = CAST(:s AS jsonb) WHERE batch_id = :b",
            s=json.dumps(summary, default=str), b=batch_id)


def import_workbook(db: DB, path: str | Path, actor: str = "importer") -> dict:
    path = Path(path)
    if path.suffix.lower() == ".xls":
        from a2f.importers.uganda_fsp import import_uganda_xls
        out = import_uganda_xls(db, path, actor)
        if out is None:
            raise ImportError_("Unrecognised .xls layout (expected an FSP Mapping sheet)")
        return out
    wb = openpyxl.load_workbook(path, data_only=False)
    names = set(wb.sheetnames)
    if KENYA_SHEETS <= names:
        return KenyaImporter(db, path, wb, actor).run()
    if V0_SHEETS <= names:
        return V0Importer(db, path, wb, actor).run()
    raise ImportError_(f"Unrecognised workbook layout: sheets {sorted(names)}")


# ---------------------------------------------------------------- Kenya directory
class KenyaImporter:
    SHEET = "Directory"

    def __init__(self, db: DB, path: Path, wb, actor: str):
        self.db, self.path, self.wb, self.actor = db, path, wb, actor
        self.map = yaml.safe_load((MAPPINGS / "kenya_directory_2026.yaml").read_text())
        self.as_of = self.map["workbook_as_of"] + "T00:00:00+00:00"
        self.inst_ids: dict[str, str] = {}
        self.prod_ids: dict[str, str] = {}
        self.row_products: dict[int, list[str]] = {}

    def ref(self, cell: str) -> str:
        return f"{self.path.name}#{cell}"

    def cell_text(self, cell: str) -> str | None:
        sheet, addr = cell.split("!")
        try:
            v = self.wb[sheet][addr].value
        except Exception:
            return None
        return None if v is None else str(v)

    def run(self) -> dict:
        batch, skipped = start_batch(self.db, self.path, self.actor)
        if skipped:
            return skipped
        self.batch = batch
        self.ledger = Ledger(self.db, batch, self.path.name)
        self.directory()
        self.document_matrix()
        self.funder_pathway()
        self.eligibility_rules()
        self.form_extracts()
        self.landscape()
        self.sme_profile()
        self.research_leads()
        summary = {"file": self.path.name, "batch_id": batch, "by_sheet": self.ledger.counts,
                   "institutions": len(set(self.inst_ids.values())), "products": len(self.prod_ids)}
        finish_batch(self.db, batch, summary)
        return summary

    # ---------------- institutions
    def institution(self, key: str, row: int, ws) -> tuple[str, str]:
        if key in self.inst_ids:
            return self.inst_ids[key], "existing-in-batch"
        spec = self.map["institutions"][key]
        found = find_institution(self.db, spec["name"])
        if found:
            self.inst_ids[key] = found["institution_id"]
            return found["institution_id"], "matched-existing"
        contact = "; ".join(str(x) for x in [ws.cell(row, 16).value, ws.cell(row, 17).value] if x)
        iid = self.db.scalar(
            """INSERT INTO institution(display_name, institution_type, homepage_url, hq_country, contact_public,
                                       notes, verification_status, publication_state)
               VALUES (:n, :t, :h, :hq, :c, :notes, 'needs_verification', 'draft') RETURNING institution_id""",
            n=spec["name"], t=spec["type"], h=spec.get("homepage"), hq=spec.get("hq_country"),
            c=f"As listed in legacy workbook (verify): {contact}" if contact else None,
            notes=spec.get("review_note"))
        self.db.exec("INSERT INTO institution_coverage(institution_id, country_iso2, coverage_note) VALUES (:i, 'KE', :n) ON CONFLICT DO NOTHING",
                     i=iid, n="Listed in Kenya SME Funder Directory 2026")
        add_evidence(self.db, "institution", iid, self.ref(f"Directory!B{row}"), ws.cell(row, 2).value, self.as_of)
        self.inst_ids[key] = iid
        return iid, "created"

    # ---------------- Directory
    def directory(self) -> None:
        ws = self.wb["Directory"]
        hdr = 8
        for formula_cell in ("A6", "C6", "E6", "G6"):
            self.ledger.add("Directory", formula_cell, "summary_formula", {"formula": ws[formula_cell].value,
                            "label": ws[formula_cell.replace("6", "5")].value}, "excluded",
                            "Summary count over unverified legacy statuses; replaced by the live dashboard.")
        for row in range(9, ws.max_row + 1):
            legacy_id = ws.cell(row, 1).value
            if legacy_id in (None, ""):
                continue
            legacy_id = int(legacy_id)
            original = row_dict(ws, row, hdr, 21)
            spec = self.map["rows"].get(legacy_id)
            if not spec:
                self.ledger.add("Directory", row, "funder_row", original, "failed", "No crosswalk entry for this legacy ID")
                continue
            iid, inst_state = self.institution(spec["institution"], row, ws)
            refs = [iid]
            status_label = ws.cell(row, 14).value
            window = ws.cell(row, 15).value
            url = ws.cell(row, 18).value
            evidence_label = ws.cell(row, 19).value
            src_id = upsert_source(self.db, url, f"{ws.cell(row, 2).value} (official page cited by legacy workbook)",
                                   "official", iid, country_tags=["KE"]) if url else None
            if src_id:
                refs.append(src_id)
            pids = []
            for p in spec["products"]:
                pid = self.product(p, row, ws, iid, status_label, window, url, evidence_label)
                pids.append(pid)
                refs.append(pid)
            self.row_products[legacy_id] = pids
            for c in spec.get("calls", []):
                cid = self.call(c, iid, url, row)
                refs.append(cid)
            if len(spec["products"]) > 1:
                disp, reason = "split", spec.get("split_reason")
            else:
                disp = "imported"
                reason = spec.get("split_reason")
            notes = [f"institution {inst_state}"]
            if inst_state == "existing-in-batch":
                notes.append("institution shared with an earlier row (one institution, several products)")
            notes.append(f"legacy status '{status_label}' stored as text only; availability=unknown")
            self.ledger.add("Directory", row, "funder_row", original, disp,
                            "; ".join([r for r in [reason] if r] + notes), refs)

    def product(self, p: dict, row: int, ws, iid: str, status_label, window, url, evidence_label) -> str:
        t = p.get("ticket") or {}
        ev_map = self.map["legacy_evidence_map"]
        ev_code = ev_map.get(evidence_label)
        if not ev_code and evidence_label:
            ev_code = ("eligibility_published_dd_typical" if "published" in evidence_label.lower() else "unknown")
        screening = ws.cell(row, 21).value
        pid = self.db.scalar(
            """INSERT INTO finance_product(institution_id, name, instrument_class, instrument_type, access_route,
                 intermediary_note, purposes, sectors, sector_note, stages, target_groups, ticket_min, ticket_max,
                 ticket_currency, ticket_note, tenor_note, pricing_note, security_note, application_channels,
                 application_route, application_url, official_source_url, summary, screening_note,
                 availability_status, availability_note, verification_status, publication_state, evidence_strength)
               VALUES (:iid, :name, :ic, :it, :ar, :inote, :pur, :sec, :snote, :stg, :tg, :tmin, :tmax, :tcur, :tnote,
                 :tenor, :pricing, :security, :ch, :route, :url, :url, :summary, :screen, 'unknown', :anote,
                 'needs_verification', 'draft', :ev)
               RETURNING product_id""",
            iid=iid, name=p["name"], ic=p["instrument_class"], it=p["instrument_type"], ar=p["access_route"],
            inote=p.get("intermediary_note"), pur=p.get("purposes", []), sec=p.get("sectors", []),
            snote=p.get("sector_note"), stg=p.get("stages", []), tg=p.get("target_groups", []),
            tmin=t.get("min"), tmax=t.get("max"), tcur=t.get("currency") if (t.get("min") or t.get("max")) else None,
            tnote=f"{ws.cell(row, 5).value} [source: {t.get('basis')}]",
            tenor=p.get("tenor"), pricing=p.get("pricing"),
            security=p.get("security"),
            ch=p.get("channels", []), route=ws.cell(row, 13).value, url=url,
            summary=f"Priority applicants: {ws.cell(row, 9).value}. Best-fit stage: {ws.cell(row, 6).value}.",
            screen=screening,
            anote=f"Legacy workbook status '{status_label}' as of {self.map['workbook_as_of']}; "
                  f"window note: {window}. NOT VERIFIED: recheck the official source before treating as available.",
            ev=ev_code)
        self.db.exec("INSERT INTO product_coverage(product_id, country_iso2, location_tags, coverage_note) VALUES (:p, 'KE', :lt, :n)",
                     p=pid, lt=p.get("location_tags", []), n=f"Directory!H{row}: {ws.cell(row, 8).value}")
        for cc in p.get("coverage_extra", []):
            self.db.exec("INSERT INTO product_coverage(product_id, country_iso2, coverage_note) VALUES (:p, :c, :n) ON CONFLICT DO NOTHING",
                         p=pid, c=cc, n=p.get("coverage_note"))
        evd = add_evidence(self.db, "product", pid, self.ref(f"Directory!A{row}:U{row}"),
                           f"Eligibility (J{row}): {ws.cell(row, 10).value}", self.as_of)
        for r in p.get("rules", []):
            self.rule(pid, r, evd)
        self.prod_ids[p["key"]] = pid
        return pid

    def rule(self, pid: str, r: dict, evd: str) -> str:
        quote = self.cell_text(r["cell"])
        return self.db.scalar(
            """INSERT INTO eligibility_rule(product_id, attribute, operator, value, currency, applies_if, rule_kind,
                   basis, review_state, criterion_text, source_quote, evidence_id)
               VALUES (:p, :a, :o, CAST(:v AS jsonb), :cur, CAST(:ai AS jsonb), :k, :b, 'draft', :t, :q, :e)
               RETURNING rule_id""",
            p=pid, a=r["attribute"], o=r["operator"], v=json.dumps(r.get("value")), cur=r.get("currency"),
            ai=json.dumps(r["applies_if"]) if r.get("applies_if") else None, k=r["kind"], b=r["basis"],
            t=r["text"], q=f"[{r['cell']}] {quote}" if quote else f"[{r['cell']}]", e=evd)

    def call(self, c: dict, iid: str, url: str | None, row: int) -> str:
        return self.db.scalar(
            """INSERT INTO opportunity_call(product_id, institution_id, name, window_note, opens_at, closes_at,
                   official_url, application_status, verification_status, publication_state)
               VALUES (:p, :i, :n, :w, :o, :c, :u, :s, 'needs_verification', 'draft') RETURNING call_id""",
            p=self.prod_ids.get(c["product"]), i=iid, n=c["name"], w=c.get("window_note"),
            o=c.get("opens_at"), c=c.get("closes_at"), u=url, s=c["status"])

    # ---------------- Document Matrix
    def document_matrix(self) -> None:
        ws = self.wb["Document Matrix"]
        dws = self.wb["Directory"]
        cols = self.map["document_matrix_columns"]
        for row in range(9, ws.max_row + 1):
            name = ws.cell(row, 1).value
            if not name:
                continue
            legacy_id = row - 8
            original = row_dict(ws, row, 8, 14)
            pids = self.row_products.get(legacy_id, [])
            dir_name = dws.cell(legacy_id + 8, 2).value
            if not pids or norm_name(dir_name)[:20] != norm_name(name)[:20]:
                self.ledger.add("Document Matrix", row, "document_matrix_row", original, "needs_review",
                                f"Row alignment with Directory not confirmed (Directory: {dir_name!r})")
                continue
            refs = []
            for col, code in cols.items():
                v = (ws[f"{col}{row}"].value or "").strip()
                if v not in MATRIX_CODE:
                    continue
                stage, basis, mandatory = MATRIX_CODE[v]
                for pid in pids:
                    rid = self.db.scalar(
                        """INSERT INTO document_requirement(product_id, document_code, stage, requirement_basis, mandatory, note, review_state)
                           VALUES (:p, :c, :s, :b, :m, :n, 'draft')
                           ON CONFLICT ON CONSTRAINT doc_unique DO NOTHING RETURNING requirement_id""",
                        p=pid, c=code, s=stage, b=basis, m=mandatory,
                        n=f"Legacy matrix code '{v}' ({self.path.name}#Document Matrix!{col}{row})")
                    if rid:
                        refs.append(rid)
            note = ws.cell(row, 14).value
            for pid in pids:
                if note:
                    self.db.exec("UPDATE finance_product SET screening_note = coalesce(screening_note || ' ', '') || :n WHERE product_id = :p",
                                 n=f"Document note: {note}", p=pid)
            disp = "split" if len(pids) > 1 else "imported"
            self.ledger.add("Document Matrix", row, "document_matrix_row", original, disp,
                            f"{len(refs)} document requirements created (R=application/published, C=due diligence, "
                            f"I=stage-triggered, N=not stated kept explicitly)" + ("; copied to each split product" if len(pids) > 1 else ""),
                            refs)

    # ---------------- Funder Pathway
    def funder_pathway(self) -> None:
        ws = self.wb["Funder Pathway"]
        doc_rows = {int(k): v for k, v in self.map["sme_profile_document_rows"].items()}
        for cell in ("A6", "C6", "E6", "G6"):
            self.ledger.add("Funder Pathway", cell, "summary_formula", {"formula": ws[cell].value}, "excluded",
                            "Summary count formula; replaced by match-run summary.")
        for row in range(9, ws.max_row + 1):
            if ws.cell(row, 1).value in (None, ""):
                continue
            legacy_id = int(float(ws.cell(row, 1).value))
            original = row_dict(ws, row, 8, 14)
            pids = self.row_products.get(legacy_id, [])
            refs: list[str] = []
            doc_formula = ws.cell(row, 4).value or ""
            for r in sorted(set(int(x) for x in re.findall(r"\$B\$(\d+)", doc_formula))):
                code = doc_rows.get(r)
                if not code:
                    continue
                for pid in pids:
                    rid = self.db.scalar(
                        """INSERT INTO document_requirement(product_id, document_code, stage, requirement_basis, mandatory, note, review_state)
                           VALUES (:p, :c, 'application', 'published', true, :n, 'draft')
                           ON CONFLICT ON CONSTRAINT doc_unique DO NOTHING RETURNING requirement_id""",
                        p=pid, c=code, n=f"Critical document in legacy readiness formula ({self.path.name}#Funder Pathway!D{row})")
                    if rid:
                        refs.append(rid)
            form_url = ws.cell(row, 13).value
            dir_url = self.wb["Directory"].cell(legacy_id + 8, 18).value
            reasons = ["Eligibility formula (col C) translated to atomic draft rules (see crosswalk YAML)",
                       "Recommendation (E) and priority score (F) formulas superseded by matching engine: legacy score "
                       "weighted documents 70 / unverified availability 20 / eligibility 10",
                       f"{len(refs)} critical document requirements decoded from readiness formula (col D)"]
            disposition = "merged"
            security = ws.cell(row, 11).value
            for pid in pids:
                if security:
                    self.db.exec("UPDATE finance_product SET security_note = coalesce(security_note, :s) WHERE product_id = :p",
                                 s=f"{security} [Funder Pathway!K{row}]", p=pid)
            if form_url and dir_url and form_url.rstrip("/") != dir_url.rstrip("/"):
                sid = upsert_source(self.db, form_url, f"{ws.cell(row, 2).value} (form/source cited in Funder Pathway)", "official",
                                    self.inst_ids.get(self.map["rows"][legacy_id]["institution"]), country_tags=["KE"])
                refs.append(sid)
                reasons.append(f"URL conflict: Pathway M{row} {form_url} vs Directory R{legacy_id + 8} {dir_url}; both registered as sources")
                disposition = "needs_review"
            self.ledger.add("Funder Pathway", row, "pathway_row", original, disposition, "; ".join(reasons), refs + pids)

    # ---------------- Eligibility Rules
    def eligibility_rules(self) -> None:
        ws = self.wb["Eligibility Rules"]
        boiler_c = {ws.cell(r, 3).value for r in range(7, ws.max_row + 1) if ws.cell(r, 1).value}
        boiler_g = {ws.cell(r, 7).value for r in range(7, ws.max_row + 1) if ws.cell(r, 1).value}
        for row in range(7, ws.max_row + 1):
            if not ws.cell(row, 1).value:
                continue
            legacy_id = row - 6
            pids = self.row_products.get(legacy_id, [])
            original = row_dict(ws, row, 6, 10)
            notes = ["Hard criteria (B) used as source quotes for draft rules"]
            if len(boiler_c) == 1:
                notes.append("Exclusion text (C) excluded: identical boilerplate on every row")
            if len(boiler_g) == 1:
                notes.append("Later-stage text (G) excluded: identical boilerplate on every row")
            fin = ws.cell(row, 4).value
            for pid in pids:
                if fin:
                    self.db.exec("UPDATE finance_product SET screening_note = coalesce(screening_note || ' ', '') || :n WHERE product_id = :p",
                                 n=f"Financial evidence (legacy): {fin}.", p=pid)
            self.ledger.add("Eligibility Rules", row, "eligibility_text_row", original, "merged" if pids else "needs_review",
                            "; ".join(notes), pids)

    # ---------------- Form Extracts
    FORM_TO_PRODUCTS = {
        "Youth Fund Form 1A": ["yedf_vuka_startup", "yedf_vuka_expansion", "yedf_go_green"],
        "Uwezo application form": ["uwezo_wezesha"],
        "HEVA Ota Growth": ["heva_ota_growth"],
        "KIE SME Loan": ["kie_sme_loan"],
        "develoPPP Ventures": ["developpp_ventures"],
        "AECF REACT term sheet": ["aecf_react"],
        "Women Enterprise Fund Tuinuke": ["wef_tuinuke"],
    }

    def form_extracts(self) -> None:
        ws = self.wb["Form Extracts"]
        for row in range(7, ws.max_row + 1):
            form = ws.cell(row, 1).value
            if not form:
                continue
            original = row_dict(ws, row, 6, 7)
            keys = self.FORM_TO_PRODUCTS.get(form)
            if not keys:
                self.ledger.add("Form Extracts", row, "form_extract", original, "needs_review", "Form not mapped to a product")
                continue
            url = ws.cell(row, 7).value
            stype = "term_sheet" if "term sheet" in form.lower() else ("application_form" if "form" in form.lower() else "official_page")
            sid = upsert_source(self.db, url, f"{form} (cited in legacy Form Extracts)", "official", country_tags=["KE"]) if url else None
            refs = []
            for k in keys:
                pid = self.prod_ids[k]
                refs.append(add_evidence(
                    self.db, "product", pid, url or self.ref(f"Form Extracts!A{row}"),
                    f"[{ws.cell(row, 2).value} / {ws.cell(row, 3).value} / stage: {ws.cell(row, 5).value}] "
                    f"{ws.cell(row, 4).value} Routing: {ws.cell(row, 6).value} "
                    f"(transcribed in {self.path.name}#Form Extracts!D{row}; not re-read by AMI)",
                    self.as_of, source_type=stype, field=ws.cell(row, 3).value, source_id=sid))
            self.ledger.add("Form Extracts", row, "form_extract", original, "imported",
                            f"Stored as unreviewed evidence on {len(keys)} product(s)", refs)

    # ---------------- Landscape & Sources
    def landscape(self) -> None:
        ws = self.wb["Landscape & Sources"]
        for row in range(9, 16):
            if not ws.cell(row, 1).value:
                continue
            original = row_dict(ws, row, 8, 5)
            sid = upsert_source(self.db, ws.cell(row, 5).value, f"{ws.cell(row, 2).value}", "landscape_study",
                                publisher=ws.cell(row, 1).value, country_tags=["KE"])
            self.ledger.add("Landscape & Sources", row, "landscape_study", original, "imported",
                            "Registered as landscape_study source (context only; not evidence for any product)", [sid])
        for row in range(20, 25):
            if ws.cell(row, 1).value:
                self.ledger.add("Landscape & Sources", f"A{row}:C{row}", "status_definition", row_dict(ws, row, 19, 3), "merged",
                                "Legacy status label mapped to availability 'unknown' pending verification (crosswalk legacy_status_map)")
            if ws.cell(row, 5).value:
                self.ledger.add("Landscape & Sources", f"E{row}:F{row}", "evidence_label",
                                {"label": ws.cell(row, 5).value, "meaning": ws.cell(row, 6).value}, "merged",
                                "Mapped to evidence_strength taxonomy")
        for row in range(28, 34):
            if ws.cell(row, 2).value:
                self.ledger.add("Landscape & Sources", row, "workflow_step", row_dict(ws, row), "excluded",
                                "Guidance text; carried into the user guide, not catalogue data")
        self.ledger.add("Landscape & Sources", "A5", "rationale_text", {"A5": ws["A5"].value}, "excluded",
                        "Narrative text; carried into source audit")

    # ---------------- SME Profile (crosswalk only; no SME data imported)
    def sme_profile(self) -> None:
        ws = self.wb["SME Profile"]
        inputs = {int(k): v for k, v in self.map["sme_profile_input_rows"].items()}
        docs = {int(k): v for k, v in self.map["sme_profile_document_rows"].items()}
        for row, code in inputs.items():
            original = {"field": ws.cell(row, 1).value, "why": ws.cell(row, 3).value,
                        "sample_value_present": ws.cell(row, 2).value not in (None, "")}
            self.ledger.add("SME Profile", row, "profile_input", original, "merged",
                            f"Mapped to SME attribute '{code}'. Sample input values are not imported (not catalogue data).")
        for row, code in docs.items():
            original = {"document": ws.cell(row, 1).value, "use": ws.cell(row, 3).value}
            self.ledger.add("SME Profile", row, "profile_document", original, "merged", f"Mapped to document type '{code}'")
        for cell in ("F6", "F7", "F8", "F9"):
            self.ledger.add("SME Profile", cell, "readiness_formula", {"formula": ws[cell].value, "label": ws[cell.replace('F', 'E')].value},
                            "excluded", "Readiness tier formula superseded by per-product document readiness in matching engine")

    def research_leads(self) -> None:
        for lead in self.map.get("research_leads", []):
            key = f"lead:{norm_name(lead['name'])}"
            self.db.exec(
                """INSERT INTO discovery_candidate(origin, kind, entity_type, extracted, dedupe_key, content_hash, status,
                                                    extraction_confidence, reviewer_note)
                   VALUES ('import', 'new', 'institution', CAST(:x AS jsonb), :k, :h, 'discovered', 'low', :n)
                   ON CONFLICT DO NOTHING""",
                x=json.dumps({"display_name": lead["name"], "country": "KE",
                              "context": "Named as a Jiinue Growth Program delivery partner"}),
                k=key, h=hashlib.sha256(key.encode()).hexdigest()[:16],
                n=f"Research lead from {self.path.name}#{lead['from']}. Find the official product page before approving.")


# ---------------------------------------------------------------- V0 concept workbook
class V0Importer:
    TYPE_MAP = {"Bank": "bank_unspecified", "MFI": "mfi_non_deposit", "SACCO": "sacco", "Fintech": "digital_lender"}
    FIN_MAP = {"Group Loan": ("debt", "group_loan"), "Term Loan": ("debt", "term_loan"),
               "Asset Finance": ("debt", "asset_finance"), "Overdraft": ("debt", "overdraft")}
    PURPOSE_MAP = {"Working Capital": "working_capital", "Asset Purchase": "asset_purchase", "Inputs": "agricultural_inputs"}
    SECTOR_MAP = {"Manufacturing": "manufacturing_value_addition", "Agriculture/Agribusiness": "agriculture_agribusiness",
                  "Education": "education", "Energy": "climate_energy_water_waste", "Services": "services"}
    CHANNEL_MAP = {"Agent": "agent", "Branch": "branch", "Mobile": "mobile_ussd"}
    COUNTRY_MAP = {"Ghana": "GH", "Kenya": "KE", "Uganda": "UG", "Tanzania": "TZ", "South Africa": "ZA"}

    def __init__(self, db: DB, path: Path, wb, actor: str):
        self.db, self.path, self.wb, self.actor = db, path, wb, actor
        # V0 rows carry no as-of date and the file has no reliable document timestamp, so evidence is stamped
        # with the import time and the excerpt says the source is undated.
        self.observed = datetime.now(timezone.utc).isoformat()

    def run(self) -> dict:
        batch, skipped = start_batch(self.db, self.path, self.actor)
        if skipped:
            return skipped
        self.ledger = Ledger(self.db, batch, self.path.name)
        ws = self.wb["FI Database Structure"]
        headers = {c: ws.cell(9, c).value for c in range(3, 22)}
        programmes = self.programmes(ws)
        seen: dict[str, str] = {}
        counts = {"institutions": 0, "products": 0}
        for row in range(10, ws.max_row + 1):
            vals = {headers[c]: ws.cell(row, c).value for c in range(3, 22) if ws.cell(row, c).value not in (None, "")}
            if not vals:
                continue
            original = {k: jsonable(v) for k, v in vals.items()}
            raw_name = vals.get("FI_Name", "")
            name = re.sub(r"[\s\-–]+$", "", raw_name).strip()
            country = self.COUNTRY_MAP.get((vals.get("Country") or "").strip())
            key = norm_name(name)
            if key in seen:
                iid, first = seen[key]
                same = [f for f in ("Country", "Program") if (vals.get(f) or "").strip() == (first.get(f) or "").strip()]
                extra = {k: v for k, v in vals.items() if k not in ("Country", "Program", "FI_Name") and first.get(k) != v}
                disp = "merged" if len(same) == 2 and not extra else "needs_review"
                self.ledger.add("FI Database Structure", row, "fi_row", original, disp,
                                f"Same normalised institution name as an earlier row; matching fields: {same}; "
                                f"fields that differ or are new: {extra or 'none'}. "
                                + (f"Merged into {iid}." if disp == "merged" else "Not merged automatically."), [iid])
                continue
            existing = find_institution(self.db, name)
            if existing:
                iid = existing["institution_id"]
            else:
                ftype = vals.get("FI_Type")
                itype = self.TYPE_MAP.get(ftype, "other")
                iid = self.db.scalar(
                    """INSERT INTO institution(display_name, institution_type, hq_country, notes, verification_status, publication_state)
                       VALUES (:n, :t, :c, :notes, 'needs_verification', 'draft') RETURNING institution_id""",
                    n=name, t=itype, c=country,
                    notes=(f"V0 FI_Type '{ftype}'" if ftype else "V0 FI_Type blank") +
                          "; licence category to verify. Original name text: " + repr(raw_name))
                counts["institutions"] += 1
                if country:
                    self.db.exec("INSERT INTO institution_coverage(institution_id, country_iso2) VALUES (:i, :c) ON CONFLICT DO NOTHING", i=iid, c=country)
                add_evidence(self.db, "institution", iid, f"{self.path.name}#FI Database Structure!E{row}", f"{raw_name} (V0 workbook, undated)",
                             self.observed)
            seen[key] = (iid, vals)
            refs = [iid]
            fin = vals.get("Financing_Type")
            if fin:
                ic, it = self.FIN_MAP.get(fin, ("debt", "term_loan"))
                tmin, tmax = vals.get("Loan_Amount_Min"), vals.get("Loan_Amount_Max")
                pid = self.db.scalar(
                    """INSERT INTO finance_product(institution_id, name, instrument_class, instrument_type, purposes, sectors,
                           application_channels, ticket_note, summary, availability_status, verification_status, publication_state,
                           availability_note)
                       VALUES (:i, :n, :ic, :it, :pur, :sec, :ch, :tn, :s, 'unknown', 'needs_verification', 'draft', :an)
                       RETURNING product_id""",
                    i=iid, n=f"{fin} (V0 record)", ic=ic, it=it,
                    pur=[self.PURPOSE_MAP[vals["Purpose_of_Funds"]]] if vals.get("Purpose_of_Funds") in self.PURPOSE_MAP else [],
                    sec=[self.SECTOR_MAP[vals["Sector_Focus"]]] if vals.get("Sector_Focus") in self.SECTOR_MAP else [],
                    ch=[self.CHANNEL_MAP[vals["Delivery_Channel"]]] if vals.get("Delivery_Channel") in self.CHANNEL_MAP else [],
                    tn=(f"{tmin:,.0f}–{tmax:,.0f}; currency not stated in V0 (not stored as a numeric range until currency is confirmed)"
                        if tmin or tmax else None),
                    s="Minimal record from the V0 concept workbook (CapPlus, Ghana). Product name, currency, terms and source URL not captured.",
                    an="No availability information in V0.")
                if country:
                    self.db.exec("INSERT INTO product_coverage(product_id, country_iso2) VALUES (:p, :c)", p=pid, c=country)
                add_evidence(self.db, "product", pid, f"{self.path.name}#FI Database Structure!C{row}:U{row}",
                             "V0 workbook, undated: " + json.dumps(original), self.observed)
                pgm = programmes.get((vals.get("Program") or "").strip().lower())
                if pgm:
                    self.db.exec("INSERT INTO programme_product(programme_id, product_id, relation, note) VALUES (:g, :p, 'historical_use', :n) ON CONFLICT DO NOTHING",
                                 g=pgm, p=pid, n=f"V0 row {row}")
                refs.append(pid)
                counts["products"] += 1
                reason = "Institution and minimal product imported; programme recorded as historical_use mapping, not product identity"
            else:
                k = f"v0-product-research:{key}"
                self.db.exec(
                    """INSERT INTO discovery_candidate(origin, kind, entity_type, matched_entity_id, extracted, dedupe_key,
                                                        content_hash, status, reviewer_note)
                       VALUES ('import', 'new', 'product', :i, CAST(:x AS jsonb), :k, :h, 'discovered', :n) ON CONFLICT DO NOTHING""",
                    i=iid, x=json.dumps({"institution_id": iid, "institution": name, "country": country,
                                         "context": "V0 lists the institution but no product"}),
                    k=k, h=hashlib.sha256(k.encode()).hexdigest()[:16],
                    n="Needs product research: V0 row has no financing type or terms.")
                reason = "Institution imported; no product data in V0, research task queued in discovery inbox"
            self.ledger.add("FI Database Structure", row, "fi_row", original, "imported", reason, refs)
        # dropdown lists
        for dv in ws.data_validations.dataValidation:
            self.ledger.add("FI Database Structure", f"validation {dv.sqref}", "dropdown_list", {"list": dv.formula1}, "merged",
                            "Values mapped to platform taxonomies / programme table")
        self.field_descriptions()
        summary = {"file": self.path.name, "batch_id": batch, "by_sheet": self.ledger.counts, **counts}
        finish_batch(self.db, batch, summary)
        return summary

    def programmes(self, ws) -> dict[str, str]:
        out = {}
        names = []
        for dv in ws.data_validations.dataValidation:
            if str(dv.sqref).startswith("D"):
                names = [n.strip() for n in dv.formula1.strip('"').split(",")]
        names.append("Rwanda BRD")
        for n in names:
            pid = self.db.scalar(
                """INSERT INTO programme(name, description, is_historical, active) VALUES (:n, :d, true, false)
                   ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING programme_id""",
                n=n, d="Historical AMI programme named in the V0 concept workbook. Used as provenance tag only; no programme data supplied.")
            out[n.lower()] = pid
        return out

    CROSSWALK = {
        "Country": "product_coverage.country_iso2 / institution_coverage (relational, multi-country)",
        "Program": "programme_product (optional consumer mapping; NOT part of product identity, overrides V0 'CORE')",
        "FI_Name": "institution.display_name (+ aliases)",
        "FI_Type": "institution.institution_type (taxonomy)",
        "Financing_Type": "finance_product.instrument_class + instrument_type",
        "Purpose_of_Funds": "finance_product.purposes[]",
        "Sector_Focus": "finance_product.sectors[]",
        "Loan_Amount_Min": "finance_product.ticket_min + ticket_currency",
        "Loan_Amount_Max": "finance_product.ticket_max + ticket_currency",
        "Geographic_Eligibility": "product_coverage.location_tags + eligibility_rule(location_tag)",
        "Delivery_Channel": "finance_product.application_channels[]",
        "Registration_Requirement": "eligibility_rule(attribute=legal_form)",
        "Minimum_Time_in_Business": "eligibility_rule(attribute=years_operating, gte)",
        "Collateral_Required": "eligibility_rule(attribute=collateral_available) + finance_product.security_note",
        "Document_Requirement_Filter": "document_requirement (stage, basis)",
        "Banking_History_Required": "eligibility_rule(attribute=bank_account / credit_ok)",
        "Women_or_Youth_Focus": "finance_product.target_groups[] + eligibility_rule where mandatory",
        "Group_Lending": "instrument_type=group_loan + target_groups[groups] + rule(group_type)",
        "Notes": "finance_product.screening_note / evidence",
        "Product_Name": "finance_product.name (listed CORE in V0 priority table but missing from V0 structure sheet)",
    }

    def field_descriptions(self) -> None:
        ws = self.wb["FI Database Field Description"]
        for row in range(1, ws.max_row + 1):
            field = ws.cell(row, 3).value
            if field in self.CROSSWALK and ws.cell(row, 4).value:
                original = {"field": field, "description": ws.cell(row, 4).value, "priority": ws.cell(row, 5).value}
                self.ledger.add("FI Database Field Description", row, "field_definition", original, "merged",
                                f"Canonical mapping: {self.CROSSWALK[field]}")
        for row in (11, 12, 13):
            if ws.cell(row, 7).value:
                self.ledger.add("FI Database Field Description", f"G{row}:I{row}", "priority_definition",
                                {"level": ws.cell(row, 7).value, "meaning": ws.cell(row, 8).value, "fields": ws.cell(row, 9).value},
                                "merged", "Priority levels kept as data-dictionary guidance; 'Program' CORE overridden by PRD v2")
