-- AMI A2F Platform: core schema (migration 0001)
-- Runs as the owner role. The runtime role (a2f_app) is granted least privilege at the end.
-- Design rules enforced here, not only in application code:
--   * Programme is never part of product identity (programmes are a separate consumer table).
--   * A record cannot be published unless it is verified.
--   * Availability cannot be 'open', 'upcoming' or 'rolling' without a last_verified_at date.
--   * SME profiles and match runs are protected by row-level security.
--   * The audit log is append-only for the runtime role.
--   * The runtime role has no DELETE on catalogue tables: records are archived, never deleted.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ---------------------------------------------------------------- helpers
CREATE OR REPLACE FUNCTION a2f_next_id(prefix text, seq regclass) RETURNS text
LANGUAGE sql AS $$ SELECT prefix || '-' || lpad(nextval(seq)::text, 6, '0') $$;

CREATE OR REPLACE FUNCTION a2f_touch_updated() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN NEW.updated_at := now(); RETURN NEW; END $$;

CREATE OR REPLACE FUNCTION a2f_current_role() RETURNS text LANGUAGE sql STABLE AS
$$ SELECT coalesce(nullif(current_setting('app.role', true), ''), 'anonymous') $$;

CREATE OR REPLACE FUNCTION a2f_current_user() RETURNS text LANGUAGE sql STABLE AS
$$ SELECT coalesce(nullif(current_setting('app.user_id', true), ''), 'anonymous') $$;

CREATE SEQUENCE seq_ins; CREATE SEQUENCE seq_prd; CREATE SEQUENCE seq_cal; CREATE SEQUENCE seq_rul;
CREATE SEQUENCE seq_doc; CREATE SEQUENCE seq_src; CREATE SEQUENCE seq_evd; CREATE SEQUENCE seq_snp;
CREATE SEQUENCE seq_cnd; CREATE SEQUENCE seq_rev; CREATE SEQUENCE seq_pub; CREATE SEQUENCE seq_sme;
CREATE SEQUENCE seq_mrn; CREATE SEQUENCE seq_usr; CREATE SEQUENCE seq_pgm; CREATE SEQUENCE seq_job;
CREATE SEQUENCE seq_run; CREATE SEQUENCE seq_ntf; CREATE SEQUENCE seq_imp; CREATE SEQUENCE seq_led;
CREATE SEQUENCE seq_aud; CREATE SEQUENCE seq_key; CREATE SEQUENCE seq_dec;

-- ---------------------------------------------------------------- reference data
CREATE TABLE taxonomy (
  taxonomy     text PRIMARY KEY,
  label        text NOT NULL,
  description  text,
  multi_valued boolean NOT NULL DEFAULT false
);

CREATE TABLE taxonomy_term (
  taxonomy    text NOT NULL REFERENCES taxonomy(taxonomy),
  code        text NOT NULL,
  label       text NOT NULL,
  parent_code text,
  description text,
  sort_order  int NOT NULL DEFAULT 100,
  active      boolean NOT NULL DEFAULT true,
  PRIMARY KEY (taxonomy, code)
);

CREATE OR REPLACE FUNCTION a2f_terms_valid(tax text, codes text[]) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT codes IS NULL OR NOT EXISTS (
    SELECT 1 FROM unnest(codes) c
    WHERE NOT EXISTS (SELECT 1 FROM taxonomy_term t WHERE t.taxonomy = tax AND t.code = c))
$$;

CREATE TABLE country (
  iso2       char(2) PRIMARY KEY,
  name       text NOT NULL,
  region     text,
  currency   char(3),
  in_scope   boolean NOT NULL DEFAULT false,   -- AMI research scope flag, configuration not schema
  notes      text
);

-- Dictionary of SME attributes the matching engine and rules can reference.
CREATE TABLE sme_attribute (
  code         text PRIMARY KEY,
  label        text NOT NULL,
  data_type    text NOT NULL CHECK (data_type IN ('boolean','number','money','percent','enum','multi_enum','text')),
  taxonomy     text REFERENCES taxonomy(taxonomy),
  unit         text,
  help_text    text,
  sensitivity  text NOT NULL DEFAULT 'business' CHECK (sensitivity IN ('business','personal','special')),
  v0_section   text,      -- V0 conceptual section A-F this attribute maps to
  sort_order   int NOT NULL DEFAULT 100
);

-- ---------------------------------------------------------------- users and access
CREATE TABLE app_user (
  user_id       text PRIMARY KEY DEFAULT a2f_next_id('USR', 'seq_usr'),
  email         text NOT NULL UNIQUE,
  display_name  text NOT NULL,
  role          text NOT NULL CHECK (role IN ('admin','analyst','reviewer','publisher','advisor','external_viewer')),
  password_hash text NOT NULL,
  active        boolean NOT NULL DEFAULT true,
  is_demo       boolean NOT NULL DEFAULT false,
  created_at    timestamptz NOT NULL DEFAULT now(),
  last_login_at timestamptz
);

CREATE TABLE api_key (
  key_id      text PRIMARY KEY DEFAULT a2f_next_id('KEY', 'seq_key'),
  label       text NOT NULL,
  role        text NOT NULL CHECK (role IN ('external_viewer','advisor','analyst')),
  key_hash    text NOT NULL UNIQUE,
  created_by  text REFERENCES app_user(user_id),
  created_at  timestamptz NOT NULL DEFAULT now(),
  revoked_at  timestamptz
);

-- ---------------------------------------------------------------- shared state vocabularies
-- verification_status: discovered | needs_verification | verified
-- availability_status: open | upcoming | rolling | closed | presumed_expired | source_unavailable | unknown
-- publication_state:   draft | in_review | published | suspended | retired | superseded

-- ---------------------------------------------------------------- institutions
CREATE TABLE institution (
  institution_id      text PRIMARY KEY DEFAULT a2f_next_id('INS', 'seq_ins'),
  display_name        text NOT NULL,
  legal_name          text,
  aliases             text[] NOT NULL DEFAULT '{}',
  institution_type    text NOT NULL,
  homepage_url        text,
  hq_country          char(2) REFERENCES country(iso2),
  operating_status    text NOT NULL DEFAULT 'active' CHECK (operating_status IN ('active','inactive','merged','unknown')),
  verification_status text NOT NULL DEFAULT 'needs_verification' CHECK (verification_status IN ('discovered','needs_verification','verified')),
  publication_state   text NOT NULL DEFAULT 'draft' CHECK (publication_state IN ('draft','in_review','published','suspended','retired','superseded')),
  contact_public      text,          -- only publicly published generic contact routes
  contact_internal    text,          -- commercially sensitive: hidden from external roles by view
  description         text,
  notes               text,
  last_checked_at     timestamptz,
  last_verified_at    timestamptz,
  verified_by         text REFERENCES app_user(user_id),
  is_demo             boolean NOT NULL DEFAULT false,
  merged_into         text REFERENCES institution(institution_id),
  version             int NOT NULL DEFAULT 1,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ins_publish_requires_verified CHECK (publication_state <> 'published' OR verification_status = 'verified'),
  CONSTRAINT ins_type_valid CHECK (a2f_terms_valid('institution_type', ARRAY[institution_type]))
);
CREATE INDEX institution_name_trgm ON institution USING gin (display_name gin_trgm_ops);
CREATE TRIGGER institution_touch BEFORE UPDATE ON institution FOR EACH ROW EXECUTE FUNCTION a2f_touch_updated();

CREATE TABLE institution_coverage (
  institution_id text NOT NULL REFERENCES institution(institution_id),
  country_iso2   char(2) NOT NULL REFERENCES country(iso2),
  coverage_note  text,
  PRIMARY KEY (institution_id, country_iso2)
);

-- ---------------------------------------------------------------- products
CREATE TABLE finance_product (
  product_id          text PRIMARY KEY DEFAULT a2f_next_id('PRD', 'seq_prd'),
  institution_id      text NOT NULL REFERENCES institution(institution_id),
  name                text NOT NULL,
  instrument_class    text NOT NULL,                    -- debt / equity / grant / guarantee / hybrid / non_financial
  instrument_type     text NOT NULL,                    -- term_loan, matching_grant, venture_equity ...
  access_route        text NOT NULL DEFAULT 'direct',   -- direct / intermediary / partner_network / digital
  intermediary_note   text,
  purposes            text[] NOT NULL DEFAULT '{}',
  sectors             text[] NOT NULL DEFAULT '{}',
  sector_note         text,
  stages              text[] NOT NULL DEFAULT '{}',
  target_groups       text[] NOT NULL DEFAULT '{}',
  ticket_min          numeric(18,2),
  ticket_max          numeric(18,2),
  ticket_currency     char(3),
  ticket_note         text,
  tenor_note          text,
  pricing_note        text,
  security_note       text,
  application_channels text[] NOT NULL DEFAULT '{}',
  application_route   text,
  application_url     text,
  official_source_url text,
  summary             text,
  screening_note      text,
  availability_status text NOT NULL DEFAULT 'unknown' CHECK (availability_status IN ('open','upcoming','rolling','closed','presumed_expired','source_unavailable','unknown')),
  availability_note   text,
  verification_status text NOT NULL DEFAULT 'needs_verification' CHECK (verification_status IN ('discovered','needs_verification','verified')),
  publication_state   text NOT NULL DEFAULT 'draft' CHECK (publication_state IN ('draft','in_review','published','suspended','retired','superseded')),
  evidence_strength   text,                             -- taxonomy evidence_strength
  last_checked_at     timestamptz,
  last_verified_at    timestamptz,
  verified_by         text REFERENCES app_user(user_id),
  is_demo             boolean NOT NULL DEFAULT false,
  superseded_by       text REFERENCES finance_product(product_id),
  version             int NOT NULL DEFAULT 1,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT prd_ticket_order CHECK (ticket_min IS NULL OR ticket_max IS NULL OR ticket_min <= ticket_max),
  CONSTRAINT prd_ticket_currency CHECK ((ticket_min IS NULL AND ticket_max IS NULL) OR ticket_currency IS NOT NULL),
  CONSTRAINT prd_publish_requires_verified CHECK (publication_state <> 'published' OR verification_status = 'verified'),
  CONSTRAINT prd_live_requires_verification_date CHECK (availability_status NOT IN ('open','upcoming','rolling') OR last_verified_at IS NOT NULL),
  CONSTRAINT prd_terms_valid CHECK (
        a2f_terms_valid('instrument_class', ARRAY[instrument_class])
    AND a2f_terms_valid('instrument_type', ARRAY[instrument_type])
    AND a2f_terms_valid('access_route', ARRAY[access_route])
    AND a2f_terms_valid('purpose', purposes)
    AND a2f_terms_valid('sector', sectors)
    AND a2f_terms_valid('stage', stages)
    AND a2f_terms_valid('target_group', target_groups)
    AND a2f_terms_valid('application_channel', application_channels))
);
CREATE INDEX product_institution ON finance_product(institution_id);
CREATE INDEX product_name_trgm ON finance_product USING gin (name gin_trgm_ops);
CREATE TRIGGER product_touch BEFORE UPDATE ON finance_product FOR EACH ROW EXECUTE FUNCTION a2f_touch_updated();

-- Product-level geography (relational multi-country; subnational restriction optional)
CREATE TABLE product_coverage (
  product_id     text NOT NULL REFERENCES finance_product(product_id),
  country_iso2   char(2) NOT NULL REFERENCES country(iso2),
  location_tags  text[] NOT NULL DEFAULT '{}',   -- empty = whole country; otherwise restricted to these locations
  coverage_note  text,
  PRIMARY KEY (product_id, country_iso2),
  CONSTRAINT cov_location_valid CHECK (a2f_terms_valid('location_tag', location_tags))
);

-- ---------------------------------------------------------------- calls / opportunities
CREATE TABLE opportunity_call (
  call_id             text PRIMARY KEY DEFAULT a2f_next_id('CAL', 'seq_cal'),
  product_id          text REFERENCES finance_product(product_id),      -- optional: a call can exist without a product
  institution_id      text NOT NULL REFERENCES institution(institution_id),
  name                text NOT NULL,
  window_note         text,
  opens_at            date,
  closes_at           date,
  official_url        text,
  application_status  text NOT NULL DEFAULT 'unknown' CHECK (application_status IN ('open','upcoming','rolling','closed','presumed_expired','source_unavailable','unknown')),
  verification_status text NOT NULL DEFAULT 'needs_verification' CHECK (verification_status IN ('discovered','needs_verification','verified')),
  publication_state   text NOT NULL DEFAULT 'draft' CHECK (publication_state IN ('draft','in_review','published','suspended','retired','superseded')),
  restrictions_note   text,
  last_checked_at     timestamptz,
  last_verified_at    timestamptz,
  verified_by         text REFERENCES app_user(user_id),
  is_demo             boolean NOT NULL DEFAULT false,
  version             int NOT NULL DEFAULT 1,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT cal_dates CHECK (opens_at IS NULL OR closes_at IS NULL OR opens_at <= closes_at),
  CONSTRAINT cal_publish_requires_verified CHECK (publication_state <> 'published' OR verification_status = 'verified'),
  CONSTRAINT cal_live_requires_verification_date CHECK (application_status NOT IN ('open','upcoming','rolling') OR last_verified_at IS NOT NULL)
);
CREATE INDEX call_product ON opportunity_call(product_id);
CREATE INDEX call_closes ON opportunity_call(closes_at);
CREATE TRIGGER call_touch BEFORE UPDATE ON opportunity_call FOR EACH ROW EXECUTE FUNCTION a2f_touch_updated();

-- ---------------------------------------------------------------- sources, snapshots, evidence
CREATE TABLE source (
  source_id            text PRIMARY KEY DEFAULT a2f_next_id('SRC', 'seq_src'),
  name                 text NOT NULL,
  url                  text NOT NULL,
  domain               text NOT NULL,
  publisher            text,
  institution_id       text REFERENCES institution(institution_id),
  source_class         text NOT NULL CHECK (source_class IN ('official','aggregator','landscape_study','legacy_workbook','news','manual')),
  connector_type       text NOT NULL CHECK (connector_type IN ('html_listing','html_page','rss','api','file','none')),
  parser_config        jsonb NOT NULL DEFAULT '{}',
  country_tags         text[] NOT NULL DEFAULT '{}',
  sector_tags          text[] NOT NULL DEFAULT '{}',
  cadence_minutes      int CHECK (cadence_minutes IS NULL OR cadence_minutes >= 15),
  min_interval_seconds int NOT NULL DEFAULT 10 CHECK (min_interval_seconds >= 1),
  active               boolean NOT NULL DEFAULT false,
  approved_by          text REFERENCES app_user(user_id),
  approved_at          timestamptz,
  owner_user_id        text REFERENCES app_user(user_id),
  terms_note           text,
  -- health
  health               text NOT NULL DEFAULT 'never_run' CHECK (health IN ('never_run','healthy','degraded','failing','blocked','parser_drift')),
  last_run_at          timestamptz,
  last_success_at      timestamptz,
  consecutive_failures int NOT NULL DEFAULT 0,
  last_error           text,
  last_checksum        text,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT src_active_requires_approval CHECK (NOT active OR approved_at IS NOT NULL),
  CONSTRAINT src_url_unique UNIQUE (url)
);
CREATE TRIGGER source_touch BEFORE UPDATE ON source FOR EACH ROW EXECUTE FUNCTION a2f_touch_updated();

CREATE TABLE domain_state (
  domain            text PRIMARY KEY,
  next_allowed_at   timestamptz NOT NULL DEFAULT now(),
  robots_txt        text,
  robots_fetched_at timestamptz,
  robots_status     text
);

CREATE TABLE snapshot (
  snapshot_id   text PRIMARY KEY DEFAULT a2f_next_id('SNP', 'seq_snp'),
  source_id     text REFERENCES source(source_id),
  url           text NOT NULL,
  fetched_at    timestamptz NOT NULL DEFAULT now(),
  http_status   int,
  content_type  text,
  checksum      text NOT NULL,
  content       text,         -- stored only where permitted; may be truncated
  UNIQUE (url, checksum)
);

CREATE TABLE evidence (
  evidence_id      text PRIMARY KEY DEFAULT a2f_next_id('EVD', 'seq_evd'),
  entity_type      text NOT NULL CHECK (entity_type IN ('institution','product','call','rule','document_requirement')),
  entity_id        text NOT NULL,
  field_name       text,                 -- null = whole record
  asserted_value   text,
  source_type      text NOT NULL CHECK (source_type IN ('official_page','official_document','term_sheet','application_form','aggregator','landscape_study','legacy_workbook','direct_communication','web_search_lead')),
  source_id        text REFERENCES source(source_id),
  url_or_file      text NOT NULL,
  snapshot_id      text REFERENCES snapshot(snapshot_id),
  excerpt          text,
  observed_at      timestamptz NOT NULL,   -- when the source was read
  effective_from   date,                   -- when the fact applies, if stated
  effective_to     date,
  confidence       text NOT NULL DEFAULT 'unreviewed' CHECK (confidence IN ('unreviewed','low','medium','high')),
  review_state     text NOT NULL DEFAULT 'unreviewed' CHECK (review_state IN ('unreviewed','accepted','rejected','superseded')),
  verified_by      text REFERENCES app_user(user_id),
  verified_at      timestamptz,
  created_by       text,
  created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX evidence_entity ON evidence(entity_type, entity_id);

-- ---------------------------------------------------------------- eligibility rules and documents
CREATE TABLE eligibility_rule (
  rule_id         text PRIMARY KEY DEFAULT a2f_next_id('RUL', 'seq_rul'),
  product_id      text REFERENCES finance_product(product_id),
  call_id         text REFERENCES opportunity_call(call_id),
  attribute       text NOT NULL REFERENCES sme_attribute(code),
  operator        text NOT NULL CHECK (operator IN ('eq','neq','in','not_in','gte','lte','between','is_true','is_false','contains_any')),
  value           jsonb,
  currency        char(3),
  applies_if      jsonb,                 -- optional condition {attribute, operator, value}; rule is N/A if condition false
  rule_kind       text NOT NULL CHECK (rule_kind IN ('hard','soft')),
  basis           text NOT NULL CHECK (basis IN ('published','interpreted','assumed')),
  review_state    text NOT NULL DEFAULT 'draft' CHECK (review_state IN ('draft','approved','rejected','superseded')),
  criterion_text  text NOT NULL,         -- plain-language statement shown to advisors
  source_quote    text,
  evidence_id     text REFERENCES evidence(evidence_id),
  effective_from  date,
  effective_to    date,
  rule_version    int NOT NULL DEFAULT 1,
  supersedes      text REFERENCES eligibility_rule(rule_id),
  approved_by     text REFERENCES app_user(user_id),
  approved_at     timestamptz,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT rule_scope CHECK (num_nonnulls(product_id, call_id) = 1),
  CONSTRAINT rule_approved_has_approver CHECK (review_state <> 'approved' OR approved_at IS NOT NULL)
);
CREATE INDEX rule_product ON eligibility_rule(product_id);
CREATE TRIGGER rule_touch BEFORE UPDATE ON eligibility_rule FOR EACH ROW EXECUTE FUNCTION a2f_touch_updated();

CREATE TABLE document_requirement (
  requirement_id   text PRIMARY KEY DEFAULT a2f_next_id('DOC', 'seq_doc'),
  product_id       text REFERENCES finance_product(product_id),
  call_id          text REFERENCES opportunity_call(call_id),
  document_code    text NOT NULL,
  stage            text NOT NULL CHECK (stage IN ('application','due_diligence','stage_triggered','not_stated')),
  requirement_basis text NOT NULL CHECK (requirement_basis IN ('published','common_due_diligence','if_applicable','not_stated')),
  mandatory        boolean NOT NULL DEFAULT false,
  note             text,
  evidence_id      text REFERENCES evidence(evidence_id),
  review_state     text NOT NULL DEFAULT 'draft' CHECK (review_state IN ('draft','approved','rejected','superseded')),
  created_at       timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT doc_scope CHECK (num_nonnulls(product_id, call_id) = 1),
  CONSTRAINT doc_code_valid CHECK (a2f_terms_valid('document_type', ARRAY[document_code])),
  CONSTRAINT doc_unique UNIQUE NULLS NOT DISTINCT (product_id, call_id, document_code, stage)
);

-- ---------------------------------------------------------------- programmes (consumers, never identity)
CREATE TABLE programme (
  programme_id   text PRIMARY KEY DEFAULT a2f_next_id('PGM', 'seq_pgm'),
  name           text NOT NULL UNIQUE,
  description    text,
  filter_spec    jsonb NOT NULL DEFAULT '{}',   -- saved audience: countries, sectors, target_groups, instrument_classes
  active         boolean NOT NULL DEFAULT true,
  is_historical  boolean NOT NULL DEFAULT false,
  created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE programme_product (
  programme_id text NOT NULL REFERENCES programme(programme_id),
  product_id   text NOT NULL REFERENCES finance_product(product_id),
  relation     text NOT NULL DEFAULT 'curated' CHECK (relation IN ('curated','historical_use','excluded')),
  note         text,
  PRIMARY KEY (programme_id, product_id)
);

-- ---------------------------------------------------------------- discovery and review
CREATE TABLE crawl_run (
  run_id             text PRIMARY KEY DEFAULT a2f_next_id('RUN', 'seq_run'),
  source_id          text NOT NULL REFERENCES source(source_id),
  job_id             text,
  started_at         timestamptz NOT NULL DEFAULT now(),
  finished_at        timestamptz,
  status             text NOT NULL DEFAULT 'running' CHECK (status IN ('running','succeeded','no_change','failed','blocked','parser_drift')),
  http_status        int,
  items_found        int NOT NULL DEFAULT 0,
  candidates_created int NOT NULL DEFAULT 0,
  changes_detected   int NOT NULL DEFAULT 0,
  snapshot_id        text REFERENCES snapshot(snapshot_id),
  error              text
);

CREATE TABLE discovery_candidate (
  candidate_id      text PRIMARY KEY DEFAULT a2f_next_id('CND', 'seq_cnd'),
  source_id         text REFERENCES source(source_id),
  run_id            text REFERENCES crawl_run(run_id),
  snapshot_id       text REFERENCES snapshot(snapshot_id),
  origin            text NOT NULL CHECK (origin IN ('crawler','manual','research','import')),
  kind              text NOT NULL CHECK (kind IN ('new','change','expiry','source_issue')),
  entity_type       text NOT NULL CHECK (entity_type IN ('institution','product','call')),
  matched_entity_id text,
  match_score       numeric(4,3),
  candidate_url     text,
  extracted         jsonb NOT NULL,
  proposed_changes  jsonb NOT NULL DEFAULT '{}',    -- {field: {before, after}}
  extraction_confidence text NOT NULL DEFAULT 'low' CHECK (extraction_confidence IN ('low','medium','high')),
  dedupe_key        text NOT NULL,
  content_hash      text NOT NULL,
  status            text NOT NULL DEFAULT 'discovered' CHECK (status IN ('discovered','triaged','needs_verification','verified','approved','rejected','duplicate')),
  assigned_to       text REFERENCES app_user(user_id),
  reviewer_note     text,
  applied_entity_id text,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT cnd_idempotent UNIQUE (dedupe_key, content_hash)
);
CREATE INDEX candidate_status ON discovery_candidate(status);
CREATE TRIGGER candidate_touch BEFORE UPDATE ON discovery_candidate FOR EACH ROW EXECUTE FUNCTION a2f_touch_updated();

CREATE TABLE review_event (
  review_id     text PRIMARY KEY DEFAULT a2f_next_id('REV', 'seq_rev'),
  candidate_id  text REFERENCES discovery_candidate(candidate_id),
  entity_type   text,
  entity_id     text,
  actor         text NOT NULL,
  actor_role    text NOT NULL,
  action        text NOT NULL,
  rationale     text,
  before_state  jsonb,
  after_state   jsonb,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE published_version (
  publication_id text PRIMARY KEY DEFAULT a2f_next_id('PUB', 'seq_pub'),
  entity_type    text NOT NULL,
  entity_id      text NOT NULL,
  version        int NOT NULL,
  payload        jsonb NOT NULL,
  published_by   text NOT NULL,
  published_at   timestamptz NOT NULL DEFAULT now(),
  rationale      text,
  UNIQUE (entity_type, entity_id, version)
);

-- ---------------------------------------------------------------- SME profiles and matching (private)
CREATE TABLE sme_profile (
  sme_profile_id     text PRIMARY KEY DEFAULT a2f_next_id('SME', 'seq_sme'),
  label              text NOT NULL,          -- pseudonymous label, not the business legal name
  created_by         text NOT NULL REFERENCES app_user(user_id),
  programme_id       text REFERENCES programme(programme_id),
  consent_obtained   boolean NOT NULL,
  consent_recorded_at timestamptz NOT NULL,
  consent_text_version text NOT NULL,
  attributes         jsonb NOT NULL DEFAULT '{}',
  documents_held     text[] NOT NULL DEFAULT '{}',
  retention_until    date NOT NULL,
  is_demo            boolean NOT NULL DEFAULT false,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT sme_consent_required CHECK (consent_obtained)
);
CREATE TRIGGER sme_touch BEFORE UPDATE ON sme_profile FOR EACH ROW EXECUTE FUNCTION a2f_touch_updated();

CREATE TABLE match_run (
  match_run_id     text PRIMARY KEY DEFAULT a2f_next_id('MRN', 'seq_mrn'),
  sme_profile_id   text NOT NULL REFERENCES sme_profile(sme_profile_id),
  created_by       text NOT NULL,
  run_at           timestamptz NOT NULL DEFAULT now(),
  engine_version   text NOT NULL,
  catalogue_scope  text NOT NULL CHECK (catalogue_scope IN ('published_only','include_unverified')),
  rules_fingerprint text NOT NULL,
  profile_snapshot jsonb NOT NULL,
  results          jsonb NOT NULL,
  stale            boolean NOT NULL DEFAULT false,
  stale_reason     text
);

CREATE TABLE shortlist_override (
  match_run_id  text NOT NULL REFERENCES match_run(match_run_id),
  product_id    text NOT NULL REFERENCES finance_product(product_id),
  action        text NOT NULL CHECK (action IN ('pin','hide')),
  rationale     text NOT NULL CHECK (length(rationale) >= 10),
  created_by    text NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (match_run_id, product_id)
);

-- ---------------------------------------------------------------- jobs and notifications
CREATE TABLE job (
  job_id          text PRIMARY KEY DEFAULT a2f_next_id('JOB', 'seq_job'),
  job_type        text NOT NULL,
  payload         jsonb NOT NULL DEFAULT '{}',
  idempotency_key text NOT NULL UNIQUE,
  status          text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','succeeded','failed','dead')),
  attempts        int NOT NULL DEFAULT 0,
  max_attempts    int NOT NULL DEFAULT 4,
  run_after       timestamptz NOT NULL DEFAULT now(),
  locked_at       timestamptz,
  locked_by       text,
  last_error      text,
  result          jsonb,
  created_at      timestamptz NOT NULL DEFAULT now(),
  finished_at     timestamptz
);
CREATE INDEX job_ready ON job(status, run_after);

CREATE TABLE notification (
  notification_id text PRIMARY KEY DEFAULT a2f_next_id('NTF', 'seq_ntf'),
  kind            text NOT NULL CHECK (kind IN ('closing_soon','presumed_expired','stale_record','source_failure','parser_drift','new_candidate','change_detected','review_due','published')),
  severity        text NOT NULL DEFAULT 'info' CHECK (severity IN ('info','warning','critical')),
  title           text NOT NULL,
  body            text,
  entity_type     text,
  entity_id       text,
  recipient_role  text NOT NULL,
  dedupe_key      text NOT NULL UNIQUE,
  channel         text NOT NULL DEFAULT 'inbox' CHECK (channel IN ('inbox','email','slack')),
  delivered       boolean NOT NULL DEFAULT true,   -- inbox is delivered on insert; email/slack stay false until configured
  read_at         timestamptz,
  created_at      timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- import lineage
CREATE TABLE import_batch (
  batch_id     text PRIMARY KEY DEFAULT a2f_next_id('IMP', 'seq_imp'),
  file_name    text NOT NULL,
  file_sha256  text NOT NULL,
  imported_by  text NOT NULL,
  started_at   timestamptz NOT NULL DEFAULT now(),
  finished_at  timestamptz,
  status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running','succeeded','failed')),
  summary      jsonb,
  UNIQUE (file_sha256)
);

CREATE TABLE import_ledger (
  ledger_id      text PRIMARY KEY DEFAULT a2f_next_id('LED', 'seq_led'),
  batch_id       text NOT NULL REFERENCES import_batch(batch_id),
  file_name      text NOT NULL,
  sheet_name     text NOT NULL,
  row_ref        text NOT NULL,             -- row number or cell reference
  record_kind    text NOT NULL,             -- what the source row represents
  original       jsonb NOT NULL,            -- original values, untouched
  disposition    text NOT NULL CHECK (disposition IN ('imported','merged','split','excluded','needs_review','failed')),
  reason         text,
  target_refs    text[] NOT NULL DEFAULT '{}',
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (batch_id, sheet_name, row_ref)
);

CREATE TABLE decision_log (
  decision_id  text PRIMARY KEY DEFAULT a2f_next_id('DEC', 'seq_dec'),
  topic        text NOT NULL,
  decision     text NOT NULL,
  status       text NOT NULL CHECK (status IN ('provisional','approved','rejected')),
  rationale    text,
  owner_role   text,
  created_at   timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- audit
CREATE TABLE audit_log (
  audit_id     text PRIMARY KEY DEFAULT a2f_next_id('AUD', 'seq_aud'),
  at           timestamptz NOT NULL DEFAULT now(),
  actor        text NOT NULL,
  actor_role   text NOT NULL,
  action       text NOT NULL,
  entity_type  text,
  entity_id    text,
  detail       jsonb,
  ip           text
);
CREATE INDEX audit_entity ON audit_log(entity_type, entity_id);

-- ---------------------------------------------------------------- views
-- Approved-record view used by exports, external roles and the recommendation-engine feed.
CREATE VIEW v_published_product AS
SELECT p.product_id, p.institution_id, i.display_name AS institution_name, i.institution_type,
       p.name, p.instrument_class, p.instrument_type, p.access_route, p.purposes, p.sectors, p.stages,
       p.target_groups, p.ticket_min, p.ticket_max, p.ticket_currency, p.tenor_note, p.pricing_note,
       p.security_note, p.application_channels, p.application_route, p.application_url,
       p.official_source_url, p.availability_status, p.last_checked_at, p.last_verified_at, p.version,
       (SELECT coalesce(array_agg(pc.country_iso2 ORDER BY pc.country_iso2), '{}') FROM product_coverage pc WHERE pc.product_id = p.product_id) AS countries
FROM finance_product p JOIN institution i ON i.institution_id = p.institution_id
WHERE p.publication_state = 'published' AND p.verification_status = 'verified' AND NOT p.is_demo;

-- ---------------------------------------------------------------- row-level security
ALTER TABLE sme_profile ENABLE ROW LEVEL SECURITY;
ALTER TABLE match_run ENABLE ROW LEVEL SECURITY;
ALTER TABLE shortlist_override ENABLE ROW LEVEL SECURITY;
ALTER TABLE finance_product ENABLE ROW LEVEL SECURITY;
ALTER TABLE institution ENABLE ROW LEVEL SECURITY;
ALTER TABLE opportunity_call ENABLE ROW LEVEL SECURITY;
ALTER TABLE discovery_candidate ENABLE ROW LEVEL SECURITY;

-- SME data: admins see all; advisors see only profiles they created. Nobody else.
CREATE POLICY sme_select ON sme_profile FOR SELECT USING (
  a2f_current_role() IN ('admin','system') OR (a2f_current_role() = 'advisor' AND created_by = a2f_current_user()));
CREATE POLICY sme_write ON sme_profile FOR INSERT WITH CHECK (
  a2f_current_role() IN ('admin','advisor') AND created_by = a2f_current_user());
CREATE POLICY sme_update ON sme_profile FOR UPDATE USING (
  a2f_current_role() = 'admin' OR (a2f_current_role() = 'advisor' AND created_by = a2f_current_user()));
CREATE POLICY match_select ON match_run FOR SELECT USING (
  EXISTS (SELECT 1 FROM sme_profile s WHERE s.sme_profile_id = match_run.sme_profile_id));
CREATE POLICY match_insert ON match_run FOR INSERT WITH CHECK (
  EXISTS (SELECT 1 FROM sme_profile s WHERE s.sme_profile_id = match_run.sme_profile_id));
CREATE POLICY match_update ON match_run FOR UPDATE USING (a2f_current_role() IN ('admin','advisor','system'));
CREATE POLICY override_all ON shortlist_override FOR ALL USING (
  EXISTS (SELECT 1 FROM match_run m WHERE m.match_run_id = shortlist_override.match_run_id));

-- Catalogue: internal roles see everything; external viewers and anonymous see published, non-demo only.
CREATE POLICY product_internal ON finance_product FOR ALL USING (
  a2f_current_role() IN ('admin','analyst','reviewer','publisher','advisor','system'));
CREATE POLICY product_external ON finance_product FOR SELECT USING (
  a2f_current_role() = 'external_viewer' AND publication_state = 'published' AND NOT is_demo);
CREATE POLICY institution_internal ON institution FOR ALL USING (
  a2f_current_role() IN ('admin','analyst','reviewer','publisher','advisor','system'));
CREATE POLICY institution_external ON institution FOR SELECT USING (
  a2f_current_role() = 'external_viewer' AND publication_state = 'published' AND NOT is_demo);
CREATE POLICY call_internal ON opportunity_call FOR ALL USING (
  a2f_current_role() IN ('admin','analyst','reviewer','publisher','advisor','system'));
CREATE POLICY call_external ON opportunity_call FOR SELECT USING (
  a2f_current_role() = 'external_viewer' AND publication_state = 'published' AND NOT is_demo);
-- Discovery queue is internal intelligence: never visible to external roles or advisors.
CREATE POLICY candidate_internal ON discovery_candidate FOR ALL USING (
  a2f_current_role() IN ('admin','analyst','reviewer','publisher','system'));

-- ---------------------------------------------------------------- runtime grants (least privilege)
GRANT USAGE ON SCHEMA public TO a2f_app;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO a2f_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO a2f_app;
GRANT INSERT, UPDATE ON institution, institution_coverage, finance_product, product_coverage, opportunity_call,
  eligibility_rule, document_requirement, source, domain_state, snapshot, evidence, programme, programme_product,
  crawl_run, discovery_candidate, review_event, published_version, sme_profile, match_run, shortlist_override,
  job, notification, import_batch, import_ledger, decision_log, app_user, api_key, taxonomy_term, country TO a2f_app;
GRANT INSERT ON audit_log TO a2f_app;                         -- append-only
GRANT DELETE ON product_coverage, institution_coverage, programme_product, shortlist_override TO a2f_app;  -- join tables only
-- Sensitive internal contacts are hidden from external roles at the API layer and excluded from v_published_product.
