"""Apply institution enrichment (websites, aliases, type corrections, geographic scope) from web research.

Idempotent: only values that differ are written; each applied change gets a review_event (visible in the change log)
and a 'web_search_lead' evidence row. Existing websites are never overwritten.
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from a2f.db import DB

FILE = Path(__file__).parent / "institution_enrichment.yaml"
ACTOR = "research:web-search"


def apply_enrichment(db: DB) -> dict:
    data = yaml.safe_load(FILE.read_text())
    observed = data["observed_at"] + "T12:00:00+00:00"
    countries = {r["iso2"] for r in db.all("SELECT iso2 FROM country")}
    out = {"updated": 0, "unchanged": 0, "not_found": []}
    for e in data["entries"]:
        inst = db.one("SELECT * FROM institution WHERE display_name = :n AND merged_into IS NULL", n=e["match"])
        if not inst:
            out["not_found"].append(e["match"])
            continue
        before, after, notes = {}, {}, []
        if e.get("website"):
            if not inst["homepage_url"]:
                before["homepage_url"], after["homepage_url"] = None, e["website"]
            elif inst["homepage_url"].rstrip("/").replace("www.", "") != e["website"].rstrip("/").replace("www.", ""):
                notes.append(f"Web search (14 Dec 2026) found the website {e['website']}; the existing link was kept. Check which is current.")
        new_aliases = [a for a in e.get("aliases", []) if a not in (inst["aliases"] or [])]
        if new_aliases:
            before["aliases"], after["aliases"] = inst["aliases"], (inst["aliases"] or []) + new_aliases
        if e.get("type") and e["type"] != inst["institution_type"]:
            before["institution_type"], after["institution_type"] = inst["institution_type"], e["type"]
        if e.get("scope") and e["scope"] != inst["geographic_scope"]:
            before["geographic_scope"], after["geographic_scope"] = inst["geographic_scope"], e["scope"]
        if e.get("note"):
            notes.append(f"Web research (14 Dec 2026, {e.get('confidence', 'n/a')} confidence): {e['note']}")
        if e.get("countries_note"):
            notes.append(f"Operates in: {e['countries_note']} (source: {e.get('scope_source')})")
        new_notes = [n for n in notes if n not in (inst["notes"] or "")]
        if new_notes:
            before["notes"] = inst["notes"]
            after["notes"] = ((inst["notes"] + "\n") if inst["notes"] else "") + "\n".join(new_notes)
        added_cov = []
        for c in e.get("countries", []):
            if c in countries and db.exec("""INSERT INTO institution_coverage(institution_id, country_iso2, coverage_note)
                                             VALUES (:i, :c, :n) ON CONFLICT DO NOTHING""",
                                          i=inst["institution_id"], c=c, n=f"From web research: {e.get('scope_source') or e.get('evidence')}"):
                added_cov.append(c)
        if added_cov:
            after["coverage_added"] = added_cov
        if not after:
            out["unchanged"] += 1
            continue
        sets = [f"{k} = :{k}" for k in after if k != "coverage_added"]
        if sets:
            db.exec(f"UPDATE institution SET {', '.join(sets)}, version = version + 1 WHERE institution_id = :i",
                    i=inst["institution_id"], **{k: v for k, v in after.items() if k != "coverage_added"})
        for url in {e.get("evidence"), e.get("scope_source")} - {None}:
            if not db.scalar("SELECT 1 FROM evidence WHERE entity_id = :i AND url_or_file = :u", i=inst["institution_id"], u=url):
                db.exec("""INSERT INTO evidence(entity_type, entity_id, field_name, asserted_value, source_type, url_or_file, excerpt,
                                                observed_at, confidence, review_state, created_by)
                           VALUES ('institution', :i, :f, :v, 'web_search_lead', :u, :x, :o, 'unreviewed', 'unreviewed', :a)""",
                        i=inst["institution_id"], f="homepage_url" if url == e.get("evidence") else "geographic_scope",
                        v=e.get("website") if url == e.get("evidence") else e.get("scope"), u=url,
                        x=f"Web search result used as a lead ({e.get('confidence')} confidence). Not opened or verified.", o=observed, a=ACTOR)
        db.exec("""INSERT INTO review_event(entity_type, entity_id, actor, actor_role, action, rationale, before_state, after_state)
                   VALUES ('institution', :i, :a, 'system', 'institution.enrich', :r, CAST(:b AS jsonb), CAST(:af AS jsonb))""",
                i=inst["institution_id"], a=ACTOR, r="Web research 14 Dec 2026: official website, names and geographic scope (leads for a reviewer)",
                b=json.dumps(before, default=str), af=json.dumps(after, default=str))
        out["updated"] += 1
    return out
