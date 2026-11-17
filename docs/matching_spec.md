# Matching rule specification

Engine: `a2f/matching/engine.py` (version `match-engine/1.0.0`). Pure functions with no database access, so every rule can be tested directly. Tests: `tests/test_matching_uat.py` (25 cases) and `tests/test_import_and_matching_db.py`.

## Purpose and limits

The engine says how well a product **fits** an SME against recorded rules. It does not predict or promise that a funder will approve financing. Every result links to the official application route.

## Inputs

- **SME profile.** Consented attributes keyed by the SME attribute dictionary (Admin → Field dictionary), plus the documents the SME holds now.
- **Catalogue scope:**
  - `published_only` (default, required for advice): verified and published records only.
  - `include_unverified` (research view): adds draft and legacy records, which can only ever return "verification required".
- **Country filter.** Products are pre-filtered to the SME's country before evaluation.

## Outcomes

| Code | Label | When |
|---|---|---|
| `ineligible` | Not eligible | At least one **authoritative** check fails |
| `not_currently_open` | Not currently open | No authoritative failure, but every known window has ended or the product is closed |
| `pending_verification` | Likely eligible, verification required | No authoritative failure, but something is unknown, unverified or not yet approved |
| `eligible_docs_missing` | Eligible, documents missing | Everything passes and is verified; one or more application-stage mandatory documents are missing |
| `eligible_ready` | Eligible and ready to apply | Everything passes, is verified and available, and application-stage documents are held |

If a product is both ineligible and closed, the outcome is `ineligible`, with the note "Also not currently open".

## Gate 1: eligibility

Each check returns `pass`, `fail`, `unknown` or `not_applicable`.

**Structural checks** come from product facts:
- **Country:** the SME's country is in the product's coverage.
- **Location:** if the coverage has location tags, the SME's location tag must be one of them.
- **Instrument:** the product's instrument class is in the SME's acceptable instruments.
  - Non-financial products always pass.
  - Hybrid products pass if the SME accepts any instrument.
- **Amount:**
  - The requested amount must be within the ticket range when the currencies match.
  - When the currencies differ, the check returns `unknown`. No exchange rate is applied.

**Rules** (`eligibility_rule`) support these operators: `eq`, `neq`, `in`, `not_in`, `gte`, `lte`, `between` (inclusive), `is_true`, `is_false`, `contains_any`. An optional `applies_if` condition makes a rule `not_applicable` when the condition is false. If the condition's attribute is unknown, the rule is `unknown`.

**Authoritative** means:
- **Rules:** `rule_kind = hard`, `basis = published` and `review_state = approved` (approved by a publisher after the product was verified).
- **Structural checks:** the product's `verification_status = verified`.

**Non-authoritative failures** become open questions, never exclusions. These cover:
- draft rules
- interpreted or assumed rules
- soft rules
- facts on unverified products

**Unknowns** carry a reason type:
- `profile_gap`: the SME didn't answer
- `currency_mismatch`
- `rule_unverified`
- `product_unverified`

Profile gaps are listed separately from lender-rule gaps (PRD §9 Gate 2).

**Insufficient evidence.** A product with no hard rules returns `pending_verification` with `insufficient_evidence = true`.

## Gate 1b: availability

Calls are combined with the product's own availability status.

**A call counts as live only if all three hold:**
- its status is open, rolling or upcoming
- it has a `last_verified_at` date
- its closing date has not passed

The database also refuses open, upcoming or rolling statuses that have no verification date.

**Call outcomes:**
- **Ended:** the call is closed or presumed expired, or its closing date has passed.
- **Unverified:** anything else.

**Product state:**
- **Available:**
  - a live call exists, or
  - the product itself is verified as open or rolling and has no unknown calls.
- **Closed:** the product is closed, or every known call has ended and product availability is unknown.
- **Unverified:** otherwise. This adds the open question "availability not verified".

## Gate 2: document readiness

Only for products that pass Gate 1 with no open questions.

- **Application stage + mandatory, not held:** the document goes in `documents_missing`, and the outcome is `eligible_docs_missing`.
- **Due diligence, stage-triggered or optional:** the document is listed under "prepare later" and never blocks.
- **Not stated:** ignored (absent never means not required).
- **Group-level requirements:** satisfied by any held document in that group, e.g. "Bank statements" is satisfied by "6 months certified statements".
- **Completing the funder's own form:** an application step, not a held document.

## Gate 3: ranking

The score runs from 0 to 100 and is computed only for outcomes other than `ineligible`. It orders results within an outcome group and **cannot change an outcome**.

| Component | Points |
|---|---|
| Purpose fit | 25 (8 if the SME gave no purpose) |
| Amount fit | 20 if within range; 8 if unknown |
| Stage fit | 15 (5 if unknown) |
| Target-group fit | 10 |
| Access route | 10 direct/digital, 5 otherwise |
| Evidence freshness | 20 if verified ≤ 30 days ago, 12 if ≤ 90, 4 if older, 0 if never |

Weights are provisional (decision register: "Matching policy").

Sort order: outcome group (ready → docs missing → pending → not open → ineligible), then score descending, then name.

## Run record and staleness

Each saved run stores:
- the engine version
- the catalogue scope
- a **rules fingerprint**: a hash of every product version, rule ID, version and review state, and call state used
- the profile snapshot
- the full results

When any of these happen, earlier runs that included the product are flagged **stale**, with a reason:
- a product is verified, published, suspended or retired
- a rule is approved
- a call changes through review

Advisors see the stale banner and can re-run.

## Advisor overrides

An advisor can pin or hide a product on a shortlist with a logged rationale of at least 10 characters. Overrides never change the outcome or the published rule set.

## Legacy formula mapping

The 24 Funder Pathway gate formulas were translated into 77 atomic draft rules in `a2f/importers/mappings/kenya_directory_2026.yaml`. Each rule records the source cell and its basis:
- **published (61):** the workbook quotes it as an official criterion
- **interpreted (13):** the encoding narrows or approximates the text
- **assumed (3):** a legacy proxy with no published basis

The formulas themselves are not executed by the platform. Because every imported rule is a draft, no imported rule can exclude an SME until a reviewer verifies the product and a publisher approves the rule.

## UAT cases (automated)

| # | Case | Expected |
|---|---|---|
| 1 | All rules pass, documents held, verified, rolling | eligible_ready |
| 2 | Missing application-stage document | eligible_docs_missing |
| 3 | Missing audited accounts required only at due diligence | eligible_ready, listed under "prepare later" |
| 4 | Kenya SME vs product covering Uganda only | ineligible, gate.country |
| 5 | Mandatory collateral, SME has none | ineligible, reason shown |
| 6 | SME did not answer years operating | pending_verification, profile_gap |
| 7 | Draft rule fails | pending_verification (not excluded) |
| 8 | Approved but interpreted rule fails | pending_verification |
| 9 | Only call is closed | not_currently_open |
| 10 | Country mismatch + product closed | ineligible + note |
| 11 | Unverified legacy product, everything passes | pending_verification |
| 12 | No rules recorded | pending_verification, insufficient evidence |
| 13 | Amount in USD vs KES ticket | unknown → pending_verification |
| 14 | Conditional rule (working capital only) | applies / not_applicable correctly |
| 15 | Amount above verified ticket max | ineligible |
| 16 | SME accepts grants only, product is debt | ineligible |
| 17 | Call says open but has no verification date | pending_verification |
| 18 | Call marked open but deadline passed | not_currently_open |
| 19 | High score cannot lift an ineligible product; ordering by outcome | as stated |
| 20 | Soft rule fails | pending_verification |
| 21 | Group document satisfied by child document | eligible_ready |
| 22 | Age between 18–35 at 17 / 18 / 35 / 36 | ineligible / ready / ready / ineligible |
| DB | Full run against DEMO catalogue + imported legacy records | ready, docs missing, ineligible (collateral), closed; legacy records never ineligible |
