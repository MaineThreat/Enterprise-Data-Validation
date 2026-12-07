-- V004: row-level security by region. BI readers and stewards see every region; analysts see their own.
ALTER TABLE gold.dim_customer ENABLE ROW LEVEL SECURITY;
ALTER TABLE gold.fact_orders ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS read_by_region ON gold.dim_customer;
CREATE POLICY read_by_region ON gold.dim_customer FOR SELECT USING (
  pg_has_role(current_user, 'edv_bi_reader', 'MEMBER') OR pg_has_role(current_user, 'edv_steward', 'MEMBER')
  OR region IN (SELECT a.region FROM security.region_access a WHERE a.role_name = current_user));
DROP POLICY IF EXISTS read_by_region ON gold.fact_orders;
CREATE POLICY read_by_region ON gold.fact_orders FOR SELECT USING (
  pg_has_role(current_user, 'edv_bi_reader', 'MEMBER') OR pg_has_role(current_user, 'edv_steward', 'MEMBER')
  OR customer_sk IN (SELECT d.customer_sk FROM gold.dim_customer d));
DROP POLICY IF EXISTS etl_all ON gold.dim_customer;
CREATE POLICY etl_all ON gold.dim_customer FOR ALL TO edv_etl_{{env}} USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS etl_all ON gold.fact_orders;
CREATE POLICY etl_all ON gold.fact_orders FOR ALL TO edv_etl_{{env}} USING (true) WITH CHECK (true);
