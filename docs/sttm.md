# Source-to-target mapping (Silver)

The machine-readable mapping is `src/edv/config/sttm.yaml`. `edv.validate.sttm` re-implements each rule
independently of `edv.pipeline.standardize` and compares every Silver value with the value re-derived from Bronze. It
reports missing, extra and mismatched records per column.

## silver.customer (key: source, source_key)

| Target | CRM | ERP | E-commerce | Rule |
|---|---|---|---|---|
| first_name | first_name | full_name (after comma) | given_name | Trim, collapse spaces, title case (keeps O'Neil) |
| last_name | last_name | full_name (before comma) | family_name | As above |
| dob | dob (`YYYY-MM-DD`) | birth_date (`MM/DD/YYYY`) | — | Parse the stated format; invalid gives null |
| email | email | email_addr | email | Lower case; null unless it looks like an address with a dotted domain |
| phone | phone | tel | mobile | E.164 for US numbers (`+1` and 10 digits); 7-digit and foreign numbers give null |
| address_line | address_line | street | ship_addr | Upper case, USPS suffixes (STREET → ST, BOULEVARD → BLVD), trailing punctuation removed |
| city, state | city, state | city, st | ship_city, ship_state | Upper case |
| postal_code | postal_code | zip5 | ship_zip | First 5 digits, left-padded with zeros (2134 → 02134) |
| ssn_last4 | ssn | tax_id_last4 | — | Last four digits |
| updated_at | updated_at | modified_ts | created | Timestamp |

When a later batch re-sends a source key, the newer record replaces the older one in Silver.

## silver.orders (key: order_id)

| Target | Source | Rule |
|---|---|---|
| source | source | Lower case |
| customer_key | customer_key | Trim |
| order_date | order_date | `YYYY-MM-DD` |
| amount | amount | Decimal, 2 places; ≤ 0 or unparseable goes to `silver.dq_exception` |
| status | status | Upper case; must be COMPLETED, CANCELLED or RETURNED |

## Rejects

Bronze rejects a row with no business key, or a business key repeated within the same file. Each reject is kept in
`bronze.rejects` with its line number, reason and raw row, so landing rows always equal loaded rows plus rejected rows.
