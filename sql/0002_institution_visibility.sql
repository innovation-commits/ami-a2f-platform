-- External viewers may see an institution when it is published OR offers at least one published, non-demo product.
-- (Internal contact fields are never returned to external roles by the application.)
CREATE OR REPLACE FUNCTION a2f_has_published_product(iid text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
  SELECT EXISTS (SELECT 1 FROM finance_product p WHERE p.institution_id = iid AND p.publication_state = 'published'
                 AND p.verification_status = 'verified' AND NOT p.is_demo)
$$;
REVOKE ALL ON FUNCTION a2f_has_published_product(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION a2f_has_published_product(text) TO a2f_app;
DROP POLICY institution_external ON institution;
CREATE POLICY institution_external ON institution FOR SELECT USING (
  a2f_current_role() = 'external_viewer' AND NOT is_demo
  AND (publication_state = 'published' OR a2f_has_published_product(institution_id)));
