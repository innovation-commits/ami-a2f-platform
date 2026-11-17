"""Idempotent loader for taxonomies, countries and the SME attribute dictionary."""
from __future__ import annotations

from pathlib import Path

import yaml

from a2f.db import DB

REF = Path(__file__).parent / "taxonomies.yaml"


def load_reference(db: DB) -> dict:
    data = yaml.safe_load(REF.read_text())
    n_terms = 0
    for tax, spec in data["taxonomies"].items():
        db.exec("""INSERT INTO taxonomy(taxonomy, label, multi_valued) VALUES (:t, :l, :m)
                   ON CONFLICT (taxonomy) DO UPDATE SET label = EXCLUDED.label, multi_valued = EXCLUDED.multi_valued""",
                t=tax, l=spec["label"], m=bool(spec.get("multi_valued")))
        for i, (code, val) in enumerate(spec["terms"].items()):
            if isinstance(val, dict):
                label, parent = val["label"], val.get("parent")
            else:
                label, parent = val, None
            db.exec("""INSERT INTO taxonomy_term(taxonomy, code, label, parent_code, sort_order)
                       VALUES (:t, :c, :l, :p, :s)
                       ON CONFLICT (taxonomy, code) DO UPDATE
                       SET label = EXCLUDED.label, parent_code = EXCLUDED.parent_code, sort_order = EXCLUDED.sort_order""",
                    t=tax, c=code, l=label, p=parent, s=i * 10)
            n_terms += 1
    for c in data["countries"]:
        db.exec("""INSERT INTO country(iso2, name, region, currency, in_scope) VALUES (:i, :n, :r, :c, :s)
                   ON CONFLICT (iso2) DO UPDATE SET name = EXCLUDED.name, region = EXCLUDED.region,
                   currency = EXCLUDED.currency""",
                i=c["iso2"], n=c["name"], r=c["region"], c=c["currency"], s=c["in_scope"])
    for i, a in enumerate(data["sme_attributes"]):
        db.exec("""INSERT INTO sme_attribute(code, label, data_type, taxonomy, unit, sensitivity, v0_section, sort_order)
                   VALUES (:c, :l, :d, :t, :u, :s, :v, :o)
                   ON CONFLICT (code) DO UPDATE SET label = EXCLUDED.label, data_type = EXCLUDED.data_type,
                   taxonomy = EXCLUDED.taxonomy, unit = EXCLUDED.unit, sensitivity = EXCLUDED.sensitivity,
                   v0_section = EXCLUDED.v0_section, sort_order = EXCLUDED.sort_order""",
                c=a["code"], l=a["label"], d=a["data_type"], t=a.get("taxonomy"), u=a.get("unit"),
                s=a.get("sensitivity", "business"), v=a.get("v0_section"), o=i * 10)
    return {"terms": n_terms, "countries": len(data["countries"]), "attributes": len(data["sme_attributes"])}
