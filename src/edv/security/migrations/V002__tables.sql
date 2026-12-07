-- V002: serving tables (Gold, audit, access mapping)
CREATE TABLE IF NOT EXISTS gold.dim_customer (
  customer_sk integer PRIMARY KEY, golden_id text NOT NULL, version integer NOT NULL,
  first_name text, last_name text, dob date, email text, phone text, city text, state text, postal_code text,
  region text NOT NULL, ssn_last4 text, is_current boolean NOT NULL, valid_from timestamp, valid_to timestamp);
CREATE TABLE IF NOT EXISTS gold.fact_orders (
  order_id text PRIMARY KEY, customer_sk integer NOT NULL REFERENCES gold.dim_customer (customer_sk),
  golden_id text NOT NULL, order_date date NOT NULL, amount numeric(12,2) NOT NULL CHECK (amount > 0),
  status text NOT NULL CHECK (status IN ('COMPLETED','CANCELLED','RETURNED')), source text, batch_id integer);
CREATE TABLE IF NOT EXISTS audit.publication (
  run_id text, batch_id integer, target text, row_count bigint, control_amount numeric(18,2), receipt_id text,
  status text, ts timestamp);
CREATE TABLE IF NOT EXISTS security.region_access (role_name text NOT NULL, region text NOT NULL,
  PRIMARY KEY (role_name, region));
INSERT INTO security.region_access VALUES ('edv_analyst_east', 'East'), ('edv_analyst_west', 'West')
  ON CONFLICT DO NOTHING;
