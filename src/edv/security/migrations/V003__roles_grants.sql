-- V003: roles and least-privilege grants. {{env}} is dev or prod. Roles are cluster-wide; grants are per database.
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['edv_etl_{{env}}', 'edv_bi_reader', 'edv_analyst_east', 'edv_analyst_west',
                           'edv_steward', 'edv_auditor'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN', r);
    END IF;
  END LOOP;
END $$;
REVOKE CONNECT, TEMPORARY ON DATABASE {{database}} FROM PUBLIC;
GRANT CONNECT ON DATABASE {{database}} TO edv_etl_{{env}}, edv_bi_reader, edv_analyst_east, edv_analyst_west,
  edv_steward, edv_auditor;
GRANT USAGE ON SCHEMA gold TO edv_etl_{{env}}, edv_bi_reader, edv_analyst_east, edv_analyst_west, edv_steward;
GRANT USAGE ON SCHEMA audit TO edv_etl_{{env}}, edv_auditor;
GRANT USAGE ON SCHEMA security TO edv_analyst_east, edv_analyst_west, edv_bi_reader, edv_steward;
-- ETL writes Gold and the publication log in its own environment only
GRANT SELECT, INSERT, DELETE ON gold.dim_customer, gold.fact_orders, audit.publication TO edv_etl_{{env}};
-- BI and analysts: no PII columns (no name, date of birth, e-mail, phone, SSN)
GRANT SELECT (customer_sk, golden_id, version, city, state, postal_code, region, is_current, valid_from, valid_to)
  ON gold.dim_customer TO edv_bi_reader, edv_analyst_east, edv_analyst_west;
GRANT SELECT ON gold.fact_orders TO edv_bi_reader, edv_analyst_east, edv_analyst_west, edv_steward;
GRANT SELECT ON security.region_access TO edv_analyst_east, edv_analyst_west, edv_bi_reader, edv_steward;
-- Stewards see the full customer record, PII included, and change nothing
GRANT SELECT ON gold.dim_customer TO edv_steward;
-- Auditors read the publication log and nothing else
GRANT SELECT ON audit.publication TO edv_auditor;
