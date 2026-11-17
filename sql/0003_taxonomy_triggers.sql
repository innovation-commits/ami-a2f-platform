-- Taxonomy validation moves from CHECK constraints to triggers.
-- Reason: CHECK constraints that query another table break pg_dump/pg_restore (data can load before taxonomy_term).
-- Triggers are restored after data, so backups restore cleanly; validation on insert/update is unchanged.
CREATE OR REPLACE FUNCTION a2f_terms_valid(tax text, codes text[]) RETURNS boolean
LANGUAGE sql STABLE SET search_path = public AS $$
  SELECT codes IS NULL OR NOT EXISTS (
    SELECT 1 FROM unnest(codes) c
    WHERE NOT EXISTS (SELECT 1 FROM public.taxonomy_term t WHERE t.taxonomy = tax AND t.code = c))
$$;

ALTER TABLE institution DROP CONSTRAINT ins_type_valid;
ALTER TABLE finance_product DROP CONSTRAINT prd_terms_valid;
ALTER TABLE product_coverage DROP CONSTRAINT cov_location_valid;
ALTER TABLE document_requirement DROP CONSTRAINT doc_code_valid;

CREATE OR REPLACE FUNCTION a2f_check_terms() RETURNS trigger LANGUAGE plpgsql SET search_path = public AS $$
DECLARE bad text;
BEGIN
  IF TG_TABLE_NAME = 'institution' THEN
    IF NOT a2f_terms_valid('institution_type', ARRAY[NEW.institution_type]) THEN bad := 'institution_type=' || NEW.institution_type; END IF;
  ELSIF TG_TABLE_NAME = 'finance_product' THEN
    IF NOT a2f_terms_valid('instrument_class', ARRAY[NEW.instrument_class]) THEN bad := 'instrument_class';
    ELSIF NOT a2f_terms_valid('instrument_type', ARRAY[NEW.instrument_type]) THEN bad := 'instrument_type';
    ELSIF NOT a2f_terms_valid('access_route', ARRAY[NEW.access_route]) THEN bad := 'access_route';
    ELSIF NOT a2f_terms_valid('purpose', NEW.purposes) THEN bad := 'purposes';
    ELSIF NOT a2f_terms_valid('sector', NEW.sectors) THEN bad := 'sectors';
    ELSIF NOT a2f_terms_valid('stage', NEW.stages) THEN bad := 'stages';
    ELSIF NOT a2f_terms_valid('target_group', NEW.target_groups) THEN bad := 'target_groups';
    ELSIF NOT a2f_terms_valid('application_channel', NEW.application_channels) THEN bad := 'application_channels';
    END IF;
  ELSIF TG_TABLE_NAME = 'product_coverage' THEN
    IF NOT a2f_terms_valid('location_tag', NEW.location_tags) THEN bad := 'location_tags'; END IF;
  ELSIF TG_TABLE_NAME = 'document_requirement' THEN
    IF NOT a2f_terms_valid('document_type', ARRAY[NEW.document_code]) THEN bad := 'document_code=' || NEW.document_code; END IF;
  END IF;
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'value not in controlled vocabulary: %.%', TG_TABLE_NAME, bad USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER institution_terms BEFORE INSERT OR UPDATE ON institution FOR EACH ROW EXECUTE FUNCTION a2f_check_terms();
CREATE TRIGGER product_terms BEFORE INSERT OR UPDATE ON finance_product FOR EACH ROW EXECUTE FUNCTION a2f_check_terms();
CREATE TRIGGER coverage_terms BEFORE INSERT OR UPDATE ON product_coverage FOR EACH ROW EXECUTE FUNCTION a2f_check_terms();
CREATE TRIGGER document_terms BEFORE INSERT OR UPDATE ON document_requirement FOR EACH ROW EXECUTE FUNCTION a2f_check_terms();

-- Other SQL helper functions: pin search_path for the same reason.
ALTER FUNCTION a2f_current_role() SET search_path = public;
ALTER FUNCTION a2f_current_user() SET search_path = public;
