-- Geographic scope of a funder, for the country / pan-African grouping of the directory.
-- national: one country; regional: several countries in one region (e.g. East Africa);
-- pan_african: several African regions; global: also outside Africa.
ALTER TABLE institution ADD COLUMN geographic_scope text NOT NULL DEFAULT 'national'
  CHECK (geographic_scope IN ('national','regional','pan_african','global'));
COMMENT ON COLUMN institution.geographic_scope IS 'Where the funder operates; country list in institution_coverage';
