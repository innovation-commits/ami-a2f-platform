# Source audit and field crosswalk

All facts below come from the two attached workbooks. Nothing here was checked against funder websites.

## 1. Inputs received

| File | Tabs | Notes |
|---|---|---|
| A2F Version 0 — Finance Provider+ Products Table Concept.xlsx | FI Database Structure; FI Database Field Description | No formulas. 8 dropdown validations. No as-of date. |
| Kenya_SME_Funder_Directory_2026.xlsm | Directory; Document Matrix; Landscape & Sources; SME Profile; Funder Pathway; Eligibility Rules; Form Extracts | 132 formulas. Saved as .xlsm but contains no VBA project. As-of 22 Sep 2026. |
| AMI_A2F_Interactive_Platform_PRD_v2.docx | n/a | Controlling requirements. |
| AMI_A2F_Claude_Interactive_Platform_Build_Prompt_v2 (.md/.docx) | n/a | Implementation brief. |

Not received (PRD §6 asks for these separately): Hatana (Rwanda), IWOW and BEEP (Uganda), Kenya finance linkage, Emerge (South Africa), Value for Her (Nigeria coverage to check), Siya's Kenya research, other country-lead material. Nothing has been imported for these. No Nigeria records exist in the supplied files.

## 2. Tab-by-tab audit

### V0: FI Database Structure
- 19 fields in the six V0 sections A–F. 6 data rows, all Ghana / "Capplus".
- Only row 10 (Opportunity International) has product detail: Group Loan, Working Capital, Manufacturing, 10,000–1,000,000 (no currency), Agent.
- Row 11 (Sinapi Aba) has Financing_Type "Term Loan" only. Rows 12–15 are institution names only.
- Rows 14 and 15 both read "Pan African Savings & Loans " (row 15 has blank FI_Type).
- Trailing spaces and a trailing " -" in names. Dropdowns cover rows 10–14 only (E and C to row 15).
- Programme dropdown: Capplus, KIP, Kataza, EWAU, Vitol. Countries: Kenya, Uganda, Tanzania, Ghana, South Africa.

### V0: FI Database Field Description
- Definitions and priority (Core / Highly Recommended / Nice-to-Have).
- Conflicts with PRD v2: `Program` is marked CORE (mandatory); PRD v2 says programmes must not be part of product identity. `Product_Name` is CORE in the priority table but missing from the structure sheet. "Rwanda BRD" is named in the description but not in the dropdown.

### Kenya: Directory
- 24 funder/programme rows (IDs 1–24), 21 columns, all "Last checked 2026-09-22".
- 4 summary formulas in row 6 (counts by status and evidence label).
- Status labels: Open now 2, Ongoing intake 11, Ongoing / selective 3, Periodic / closed 4, Verify current call 2, Partner intake varies 1, Cohort / call based 1.
- About 20 distinct institutions: AECF ×3 rows, Mastercard Foundation ×2, Youth Fund ×2.
- Rows that bundle several products: Hustler Fund (Personal / Group / Bridge), Vuka (start-up / expansion & asset), KCIC (incubation / accelerator), TLcom (TAPSI / main funds), KDC (many product lines).

### Kenya: Document Matrix
- 24 rows × 12 document groups coded R (published), C (common due diligence, confirm), I (if applicable / stage-triggered), N (not stated), plus a note column.
- No ID column; aligns to Directory by row order (checked by name in the importer).

### Kenya: Eligibility Rules
- 24 rows. Column C ("primary non-fit / exclusion") and column G ("later-stage / confirm") hold the same boilerplate text on every row, so they carry no product-specific content.

### Kenya: Form Extracts
- 32 requirement rows (rows 7–38) transcribed from 7 official forms / term sheets: Youth Fund Form 1A, Uwezo form, HEVA Ota Growth, KIE SME Loan, develoPPP Ventures, AECF REACT term sheet, WEF Tuinuke.

### Kenya: Landscape & Sources
- 7 landscape studies (context, not funders), 5 status-label definitions, 4 evidence-label definitions, 6-step application workflow, 1 rationale paragraph.

### Kenya: SME Profile
- 25 profile inputs and 33 Yes/No document items, 11 dropdowns, 4 readiness formulas (F6–F9).
- Contains sample input values (e.g. 10 years, KES 1,000,000 turnover). These are not imported: they are not catalogue data.

### Kenya: Funder Pathway
- Per funder: eligibility gate formula (C), document readiness score (D), recommendation (E), priority score (F), missing-documents text (J).
- About 70 hard-coded conditions across the 24 gate formulas.

**Legacy logic problems found (all fixed in the platform):**
- **Blank answers pass gates.** A blank cell compares as 0 (e.g. blank employees passes WIDU "≤ 20"). The platform treats unknown as unknown.
- **Approximations were coded as hard gates.** Root Capital "generally 3 years" and AECF Blue Economy "≥51% women ownership" (the 51% is not in the source text, which says "ownership/leadership").
- **Age bands don't match the sources.** The profile used an 18–34 band; Jiinue's source says 18–35.
- **The priority score leaned on unverified data.** It weighted documents 70, unverified availability 20 and eligibility 10.
- **URLs conflict between tabs.** WIDU (row 9), Hustler (row 21) and REACT (row 24) use different URLs in Pathway col M and Directory col R.

## 3. Canonical model and how V0's six sections map

| V0 section | Canonical home |
|---|---|
| A Context (Country, Program) | `product_coverage`, `institution_coverage` (relational, multi-country, optional sub-national tags); `programme` + `programme_product` (optional consumer link, never identity) |
| B Institution & Product | `institution` (one) → `finance_product` (many); typed taxonomies for institution type, instrument class/type, purpose, sector |
| C Matchability | ticket min/max + currency, coverage, channels, stages on `finance_product`; SME attributes in `sme_attribute` |
| D Eligibility | `eligibility_rule` (one row per criterion: attribute, operator, value, hard/soft, basis, review state, evidence) and `document_requirement` (stage + basis) |
| E Special targeting | `target_groups[]` on product; mandatory targeting as rules |
| F Notes | `screening_note`, `evidence` rows with excerpts, review history |

Other entities required by PRD v2 §7 and the brief: `opportunity_call`, `source`, `snapshot`, `evidence`, `discovery_candidate`, `review_event`, `published_version`, `sme_profile`, `match_run`, `shortlist_override`, `app_user`, `api_key`, `programme`, `job`, `crawl_run`, `notification`, `import_batch`, `import_ledger`, `decision_log`, `audit_log`. Stable prefixed IDs (INS-, PRD-, CAL-, RUL-, DOC-, SRC-, EVD-, CND-, SME-, MRN-…) carry no country or programme codes.

## 4. Field-level crosswalk

### V0 → canonical

| V0 field | Canonical field |
|---|---|
| Country | product_coverage.country_iso2 / institution_coverage |
| Program | programme_product (historical_use); not product identity |
| FI_Name | institution.display_name (+ aliases) |
| FI_Type | institution.institution_type ("Bank" → `bank_unspecified`, licence category to verify) |
| Financing_Type | finance_product.instrument_class + instrument_type |
| Purpose_of_Funds | finance_product.purposes[] |
| Sector_Focus | finance_product.sectors[] |
| Loan_Amount_Min / Max | ticket_min / ticket_max + ticket_currency (V0 has no currency → kept as text in ticket_note) |
| Geographic_Eligibility | product_coverage.location_tags + rule on location_tag |
| Delivery_Channel | application_channels[] |
| Registration_Requirement | rule on legal_form |
| Minimum_Time_in_Business | rule on years_operating (gte) |
| Collateral_Required | rule on collateral_available + security_note |
| Document_Requirement_Filter | document_requirement (stage, basis) |
| Banking_History_Required | rule on bank_account / credit_ok |
| Women_or_Youth_Focus | target_groups[] + rule where mandatory |
| Group_Lending | instrument_type group_loan + target group + rule on group_type |
| Notes | screening_note / evidence |

### Kenya Directory → canonical

| Column | Canonical field |
|---|---|
| A ID | lineage only (import_ledger.row_ref) |
| B Funder / programme | institution.display_name + finance_product.name (curated split in `a2f/importers/mappings/kenya_directory_2026.yaml`) |
| C Access | access_route |
| D Capital instrument | instrument_class / instrument_type |
| E Amount / terms | ticket_min/max/currency (curated) + ticket_note (verbatim) + pricing_note / tenor_note |
| F Best-fit stage | stages[] + summary |
| G Sector | sectors[] (+ sector_note) |
| H Geography | product_coverage (+ location_tags) |
| I Priority applicants | target_groups[] + summary |
| J Published eligibility | eligibility_rule rows (source_quote keeps the cell text) |
| K Published documents | document_requirement (via matrix + pathway formula decoding) |
| L Further DD documents | document_requirement stage due_diligence |
| M Application route | application_route |
| N Status class | availability_status = unknown; label kept verbatim in availability_note |
| O Window / timing | opportunity_call.window_note / dates where stated |
| P Contact email, Q Phone | institution.contact_public (marked "as listed in legacy workbook, verify") |
| R Official URL | official_source_url + source (inactive) |
| S Evidence strength | evidence_strength taxonomy |
| T Last checked | evidence.observed_at (never last_verified_at) |
| U Practical note | screening_note |

The SME Profile inputs map to SME attributes (rows 6–30), and its document rows map to document types (rows 35–67). Both lists are in the crosswalk YAML.

## 5. Migration results (local demo database)

| File | Sheet | Disposition | Rows |
|---|---|---|---|
| V0 | FI Database Structure | imported 5, merged 9 (1 duplicate + 8 dropdown lists) | 14 |
| V0 | FI Database Field Description | merged | 21 |
| Kenya | Directory | imported 20, split 4, excluded 4 (summary formulas) | 28 |
| Kenya | Document Matrix | imported 20, split 4 | 24 |
| Kenya | Funder Pathway | merged 21, needs review 3 (URL conflicts), excluded 4 (summary formulas) | 28 |
| Kenya | Eligibility Rules | merged 24 | 24 |
| Kenya | Form Extracts | imported 32 (as unreviewed evidence) | 32 |
| Kenya | Landscape & Sources | imported 7, merged 9, excluded 7 | 23 |
| Kenya | SME Profile | merged 58, excluded 4 (readiness formulas) | 62 |
| | | **Failed: 0** | **256** |

Records created: 25 real institutions (20 Kenya + 5 Ghana; the Pan African duplicate merged), 31 products (29 Kenya after splits + 2 Ghana), 8 calls, 77 draft rules (61 published basis, 13 interpreted, 3 assumed), 519 document requirements, 7 landscape sources and 27 official/form sources (all inactive), plus 9 research tasks in the discovery inbox (6 Jiinue delivery partners, 3 Ghana institutions with no product data).

None of these are verified, published or marked open. The full row-level ledger with original values is `docs/migration_ledger.csv`.

## 6. Duplicate and conflict decisions

| Item | Resolution |
|---|---|
| V0 rows 14/15 Pan African Savings & Loans | Merged: same name, country, programme; row 15 adds nothing |
| AECF ×3, Mastercard Foundation ×2, Youth Fund ×2 | One institution each, several products |
| Hustler, Vuka, KCIC, TLcom bundled rows | Split, logged as `split` with reason |
| KDC multi-product row | Kept as one record named "(multiple products, to be split)"; research task |
| Kakuma Kalobeyei Challenge Fund | Placed under AECF per workbook label; relationship flagged for review |
| develoPPP institution of record | "develoPPP Ventures (BMZ programme)"; implementing agency to confirm |
| URL conflicts (WIDU, Hustler, REACT) | Both URLs registered as sources; ledger rows `needs_review` |
| Jiinue age 18–35 vs profile band 18–34 | 18–35 encoded, basis interpreted |
| AECF Blue Economy 51% women ownership | Dropped; encoded as "women-owned or women-led" |
| V0 "Bank" for rural banks / S&Ls | `bank_unspecified` until licence category is verified |

All provisional decisions are in the in-app decision register (Admin → Decisions) and `a2f/reference/decisions.yaml`.

## 7. Uganda FSP field mapping (added 14 December 2026)

| File | Content | Result |
|---|---|---|
| UPDATED_Banks_product_features - 26-11-2025.xls (stored as `data/legacy/Uganda_FSP_1_Banks_product_features_2025-11-26.xls`) | Sheet "FSP Mapping": 20 providers in Mbale City, Butaleja and Bulambuli (rice value chain) × 14 attributes (product, amount, methodology, targets, interest, repayment, term, grace, fees, penalties, restructuring, insurance, gender inclusion, risk mitigation). AMI field data; file last saved 26 Nov 2025 | 20 institutions (country UG), 26 products (Equity ×5, Pride ×2, Ballona ×2 split where the file gives separate amounts). All needs verification |
| FSPs_Loan_Requirements.xls (stored as `…_2_Loan_requirements_2025-11-27.xls`) | Universal requirements + product-specific loan requirements for 19 providers (Sebei SACCO not included); saved 27 Nov 2025 | Stored as evidence on 25 products and in screening notes; not yet coded as document rules |
| Both files, sheet "Internal" | Staff-hours table from another project | Excluded with reason |
| Kenya_SME_Funder_Directory_2026_1.xlsm | Byte-identical to the Kenya file already imported (same SHA-256) | No change |

Crosswalk: `a2f/importers/mappings/uganda_fsp_2025.yaml`. Decisions:
- Canonical names fix spelling ("Centinary" → Centenary Bank); the original header is kept as an alias.
- Ugandan banks are separate institutions from their Kenyan namesakes.
- Local SACCOs and cooperatives are restricted to their districts; banks are not.
- Ambiguous amounts are left empty, with the text kept in the amount notes.
- Consumer products (salary and pension loans) are kept where they are the provider's main product and labelled as such.
- Records are not tagged to a programme; the source file is recorded on each one.
