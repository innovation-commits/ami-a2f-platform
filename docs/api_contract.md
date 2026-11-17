# API contract (v1)

Interactive docs: `/api/docs`. Machine-readable schema: `/api/v1/openapi.json` (copy in `docs/openapi.json`).

## Authentication

- **Browser:** session cookie after login.
- **Integrations:** `Authorization: Bearer <api key>`.
  - An admin creates the key under Admin → Users & roles → API keys.
  - The key is shown once and stored only as a SHA-256 hash.
  - Allowed key roles: `external_viewer` (default for partners), `advisor`, `analyst`.

Every call is checked on the server against the role's permissions. Row-level security in Postgres applies on top.

## Endpoints

| Method & path | Roles | Purpose |
|---|---|---|
| GET `/api/v1/feed/approved-products?country=KE` | all except anonymous | **Recommendation-engine contract.** Published, verified, non-demo products with approved rules, documents and published calls |
| GET `/api/v1/products?…filters` | all | Search. External viewers always get published-only results |
| GET `/api/v1/products/{id}` | all (row-level security applies) | Product bundle: product, coverage, rules, calls, documents. External viewers see approved rules only |
| GET `/api/v1/institutions` | all (row-level security applies) | Institution list |
| POST `/api/v1/match` | advisor, admin | Stateless match. Nothing is stored; use the web workspace for consented, saved runs |
| GET `/api/v1/candidates?status=open` | admin, analyst, reviewer, publisher | Discovery queue |
| GET `/api/v1/me` | any | Current identity and role |
| GET `/exports/published.json` and `.csv` | all except anonymous | Flat approved-record export (`v_published_product`) |

## Feed semantics

- **IDs are stable** and never reused. Retired products drop out of the feed; consumers should treat a missing ID as "no longer recommended", not as deleted history.
- **`rules_fingerprint`** changes whenever any product version, rule approval or call state in the feed changes. Consumers can poll and refresh only when it changes.
- **`availability_status`** is the verified product state. Check `calls[].closes_at` and `application_status` for windows.
- **Only `approved` rules are included.** Draft and interpreted rules are internal.
- **No SME data, internal contacts or demo records** ever appear.
- **Refresh:** recommended every 6–24 hours. There is no push yet (P1 backlog: webhook on publication).

## Sample payload (structure only)

The values below are **fictional**. Today the live feed returns `count: 0` because no real record has been verified and published yet.

```json
{
  "schema_version": "a2f.approved_products.v1",
  "generated_at": "2026-11-17",
  "rules_fingerprint": "4f53cda18c2baa0c",
  "count": 1,
  "items": [
    {
      "product_id": "PRD-000123",
      "institution_id": "INS-000045",
      "institution_name": "Example Development Bank",
      "institution_type": "state_development_finance",
      "name": "Example SME Working Capital Loan",
      "instrument_class": "debt",
      "instrument_type": "working_capital_loan",
      "access_route": "direct",
      "countries": ["KE"],
      "purposes": ["working_capital"],
      "sectors": ["manufacturing_value_addition"],
      "stages": ["operating_small", "growth"],
      "target_groups": [],
      "ticket_min": 500000.0,
      "ticket_max": 5000000.0,
      "ticket_currency": "KES",
      "availability_status": "rolling",
      "application_url": "https://example.invalid/apply",
      "official_source_url": "https://example.invalid/sme-loan",
      "last_verified_at": "2026-11-10 09:00:00+00:00",
      "version": 3,
      "rules": [
        {"rule_id": "RUL-000501", "attribute": "years_operating", "operator": "gte", "value": 2, "currency": null,
         "applies_if": null, "rule_kind": "hard", "basis": "published",
         "criterion_text": "Operating for at least 2 years", "rule_version": 1}
      ],
      "documents": [
        {"document_code": "bank_statements_6m", "stage": "application", "requirement_basis": "published", "mandatory": true},
        {"document_code": "audited_financials_2y", "stage": "due_diligence", "requirement_basis": "common_due_diligence", "mandatory": false}
      ],
      "calls": []
    }
  ]
}
```

## Stateless match request

```json
POST /api/v1/match
{
  "profile": {"country": "KE", "years_operating": 3, "legal_form": "limited_company",
              "funding_amount": {"amount": 2000000, "currency": "KES"}, "instruments_acceptable": ["debt"]},
  "documents_held": ["bank_statements_6m", "id_government"],
  "scope": "published_only"
}
```

The response has the same structure as a saved match run: `engine_version`, `as_of`, `counts` by outcome, `rules_fingerprint`, and `results[]`, each with `outcome`, `checks[]` (criterion, expected, observed, result, authoritative, reason type, source URL, next action), `availability`, `documents_missing`, `documents_later`, `open_questions` and `score`.

## Versioning

- Breaking changes go to `/api/v2`.
- Additive fields may appear in v1 without notice, so consumers must ignore unknown fields.
- `schema_version` in the feed identifies the payload contract.
