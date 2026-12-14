"""Importer for the Uganda FSP field-mapping workbooks (.xls, providers in columns).

Same principles as the other importers: read-only, every source cell group gets a ledger entry with its original
values and a disposition, nothing is verified or published, re-importing an identical file is a no-op.
"""
from __future__ import annotations

from pathlib import Path

import xlrd
import yaml

from a2f.db import DB
from a2f.importers.workbooks import (MAPPINGS, Ledger, add_evidence, find_institution, finish_batch, norm_name,
                                     start_batch)

MAP = yaml.safe_load((MAPPINGS / "uganda_fsp_2025.yaml").read_text())


def col_letter(c: int) -> str:
    return xlrd.formula.colname(c)


def clean(v) -> str:
    return " ".join(str(v).replace("\n", " / ").split()) if v not in (None, "") else ""


def detect(book: xlrd.Book) -> str | None:
    if "FSP Mapping" not in book.sheet_names():
        return None
    sh = book.sheet_by_name("FSP Mapping")
    if sh.nrows > 3 and str(sh.cell_value(2, 0)).strip().lower().startswith("products and features"):
        return "features"
    if sh.nrows > 3 and str(sh.cell_value(3, 0)).strip().lower().startswith("requirements"):
        return "requirements"
    return None


def _excluded_internal(book: xlrd.Book, ledger: Ledger) -> None:
    if "Internal" not in book.sheet_names():
        return
    sh = book.sheet_by_name("Internal")
    rows = {f"{r + 1}": [clean(sh.cell_value(r, c)) for c in range(sh.ncols)] for r in range(sh.nrows)
            if any(clean(sh.cell_value(r, c)) for c in range(sh.ncols))}
    ledger.add("Internal", f"1-{sh.nrows}", "unrelated_sheet", rows, "excluded",
               "Staff-hours table from another project; no finance-provider data")


class UgandaFeaturesImporter:
    def __init__(self, db: DB, path: Path, book: xlrd.Book, actor: str):
        self.db, self.path, self.book, self.actor = db, path, book, actor
        self.as_of = MAP["as_of_features"] + "T00:00:00+00:00"

    def run(self) -> dict:
        batch, skipped = start_batch(self.db, self.path, self.actor)
        if skipped:
            return skipped
        ledger = Ledger(self.db, batch, self.path.name)
        sh = self.book.sheet_by_name("FSP Mapping")
        rows = MAP["feature_rows"]
        for r in (0, 1):
            ledger.add("FSP Mapping", f"A{r + 1}", "title", {"text": clean(sh.cell_value(r, 0))}, "merged",
                       "Context recorded on every institution and product (location, provider types)")
        ledger.add("FSP Mapping", "A3:A17", "attribute_labels",
                   {f"A{r + 1}": clean(sh.cell_value(r, 0)) for r in range(2, sh.nrows)}, "merged",
                   "Attribute labels mapped to product fields (see uganda_fsp_2025.yaml feature_rows)")
        n_inst = n_prod = 0
        for p in MAP["providers"]:
            c = p["col"]
            header = clean(sh.cell_value(2, c))
            if norm_name(header).split(" ")[0][:4] != norm_name(p.get("alias") or p["name"]).split(" ")[0][:4] and \
               norm_name(header).split(" ")[0][:4] != norm_name(p["name"]).split(" ")[0][:4]:
                ledger.add("FSP Mapping", f"{col_letter(c)}3:{col_letter(c)}17", "provider_column", {"header": header}, "needs_review",
                           f"Column header does not match crosswalk entry {p['name']!r}")
                continue
            v = {k: clean(sh.cell_value(r, c)) for k, r in rows.items()}
            original = {"header": header, **v}
            iid, created = self._institution(p, header, c)
            n_inst += created
            pids = [self._product(p, prod, v, iid, c) for prod in p["products"]]
            n_prod += len(pids)
            disp = "split" if len(pids) > 1 else "imported"
            ledger.add("FSP Mapping", f"{col_letter(c)}3:{col_letter(c)}17", "provider_column", original, disp,
                       "; ".join(x for x in [p.get("split_reason"), f"institution {'created' if created else 'matched existing'}",
                                             "field data (branch conversation), needs verification"] if x), [iid] + pids)
        _excluded_internal(self.book, ledger)
        summary = {"file": self.path.name, "batch_id": batch, "by_sheet": ledger.counts, "institutions": n_inst, "products": n_prod}
        finish_batch(self.db, batch, summary)
        return summary

    def _institution(self, p: dict, header: str, c: int) -> tuple[str, int]:
        found = find_institution(self.db, p["name"])
        if found:
            return found["institution_id"], 0
        aliases = sorted({a for a in [p.get("alias"), header] if a and a != p["name"]})
        iid = self.db.scalar(
            """INSERT INTO institution(display_name, aliases, institution_type, hq_country, contact_public, notes,
                                       verification_status, publication_state)
               VALUES (:n, :a, :t, 'UG', :c, :notes, 'needs_verification', 'draft') RETURNING institution_id""",
            n=p["name"], a=aliases, t=p["type"], c=f"Branch visited: {p['branch']} (AMI field mapping, Nov 2025)",
            notes="From AMI's Uganda FSP field mapping (Mbale City, Butaleja and Bulambuli; rice value chain). "
                  "Canonical name chosen by AMI importer; original header kept as alias.")
        self.db.exec("INSERT INTO institution_coverage(institution_id, country_iso2, coverage_note) VALUES (:i, 'UG', :n) ON CONFLICT DO NOTHING",
                     i=iid, n=f"Branch: {p['branch']}")
        add_evidence(self.db, "institution", iid, f"{self.path.name}#FSP Mapping!{col_letter(c)}3", header, self.as_of,
                     source_type="direct_communication")
        return iid, 1

    def _product(self, p: dict, prod: dict, v: dict, iid: str, c: int) -> str:
        cur = prod.get("currency", "UGX")
        mn, mx = prod.get("min"), prod.get("max")
        parts = lambda *xs: "; ".join(x for x in xs if x)  # noqa: E731
        pid = self.db.scalar(
            """INSERT INTO finance_product(institution_id, name, instrument_class, instrument_type, access_route, purposes, sectors,
                   stages, target_groups, ticket_min, ticket_max, ticket_currency, ticket_note, tenor_note, pricing_note, security_note,
                   application_channels, application_route, summary, screening_note, availability_status, availability_note,
                   verification_status, publication_state, evidence_strength)
               VALUES (:i, :n, 'debt', :it, 'direct', :pur, :sec, '{}', :tg, :mn, :mx, :cur, :tn, :ten, :pr, :secn, :ch, :route, :sum, :scr,
                   'unknown', :an, 'needs_verification', 'draft', 'unknown') RETURNING product_id""",
            i=iid, n=prod["name"], it=prod["instrument_type"], pur=prod.get("purposes", []), sec=prod.get("sectors", []),
            tg=prod.get("target_groups", []), mn=mn, mx=mx, cur=cur if (mn is not None or mx is not None) else None,
            tn=parts(f"Field notes: {v['amount']}", prod.get("note")),
            ten=parts(f"Repayment: {v['repayment_frequency']}", f"Max term: {v['max_term']}", f"Grace: {v['grace']}"),
            pr=parts(f"Interest: {v['interest']}", f"Processing fees: {v['application_fees']}", f"Penalties: {v['penalties']}"),
            secn=f"Lending methodology: {v['methodology']}",
            ch=prod.get("channels", ["branch"]), route=f"Apply at the branch: {p['branch']}",
            sum=parts(f"Products listed by the branch: {v['product_name']}", f"Target groups: {v['target_groups']}"),
            scr=parts(f"Gender inclusion: {v['gender']}", f"Restructuring: {v['restructuring']}", f"Insurance: {v['insurance']}",
                      f"Risk mitigation: {v['risk_mitigation']}"),
            an="AMI field mapping as of November 2025 (branch conversations). Current availability not confirmed.")
        coverage_tags = p.get("local", [])
        self.db.exec("INSERT INTO product_coverage(product_id, country_iso2, location_tags, coverage_note) VALUES (:p, 'UG', :t, :n)",
                     p=pid, t=coverage_tags,
                     n=("Local member-based lender: " if coverage_tags else "Mapped at branch: ") + p["branch"])
        add_evidence(self.db, "product", pid, f"{self.path.name}#FSP Mapping!{col_letter(c)}3:{col_letter(c)}17",
                     f"Product: {v['product_name']} | Amount: {v['amount']} | Interest: {v['interest']} | Term: {v['max_term']}",
                     self.as_of, source_type="direct_communication")
        return pid


class UgandaRequirementsImporter:
    def __init__(self, db: DB, path: Path, book: xlrd.Book, actor: str):
        self.db, self.path, self.book, self.actor = db, path, book, actor
        self.as_of = MAP["as_of_requirements"] + "T00:00:00+00:00"

    def run(self) -> dict:
        batch, skipped = start_batch(self.db, self.path, self.actor)
        if skipped:
            return skipped
        ledger = Ledger(self.db, batch, self.path.name)
        sh = self.book.sheet_by_name("FSP Mapping")
        universal = clean(sh.cell_value(3, 0))
        ledger.add("FSP Mapping", "A1:A2", "title", {"A1": clean(sh.cell_value(0, 0)), "A2": clean(sh.cell_value(1, 0))}, "merged",
                   "Context recorded on evidence")
        ledger.add("FSP Mapping", "A4", "universal_requirements", {"text": universal}, "merged",
                   "Stored as evidence on every Uganda FSP product (applies to all providers)")
        by_col = {p["req_col"]: p for p in MAP["providers"] if p.get("req_col")}
        n = 0
        for c in range(1, sh.ncols):
            header, text = clean(sh.cell_value(2, c)), clean(sh.cell_value(3, c))
            if not header and not text:
                continue
            p = by_col.get(c)
            inst = find_institution(self.db, p["name"]) if p else None
            if not inst:
                ledger.add("FSP Mapping", f"{col_letter(c)}3:{col_letter(c)}4", "provider_requirements",
                           {"header": header, "requirements": text}, "needs_review",
                           "Provider not found: import the product-features workbook first, or add the provider")
                continue
            pids = [r["product_id"] for r in self.db.all("SELECT product_id FROM finance_product WHERE institution_id = :i", i=inst["institution_id"])]
            refs = []
            for pid in pids:
                refs.append(add_evidence(self.db, "product", pid, f"{self.path.name}#FSP Mapping!{col_letter(c)}4",
                                         f"Loan requirements (field notes): {text} || Universal requirements: {universal}",
                                         self.as_of, source_type="direct_communication", field="loan_requirements"))
                self.db.exec("""UPDATE finance_product SET screening_note = coalesce(screening_note || ' ', '') || :n
                                WHERE product_id = :p""", n=f"Loan requirements (field notes, Nov 2025): {text[:700]}", p=pid)
            n += 1
            ledger.add("FSP Mapping", f"{col_letter(c)}3:{col_letter(c)}4", "provider_requirements", {"header": header, "requirements": text},
                       "merged", f"Requirements stored as evidence on {len(pids)} product(s); not yet coded as document rules",
                       [inst["institution_id"]] + refs)
        _excluded_internal(self.book, ledger)
        summary = {"file": self.path.name, "batch_id": batch, "by_sheet": ledger.counts, "providers": n}
        finish_batch(self.db, batch, summary)
        return summary


def import_uganda_xls(db: DB, path: Path, actor: str) -> dict | None:
    book = xlrd.open_workbook(str(path))
    kind = detect(book)
    if kind == "features":
        return UgandaFeaturesImporter(db, path, book, actor).run()
    if kind == "requirements":
        return UgandaRequirementsImporter(db, path, book, actor).run()
    return None
