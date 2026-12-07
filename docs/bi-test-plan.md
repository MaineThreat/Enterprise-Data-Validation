# BI test plan: semantic model and Power BI outputs

## Approved calculations

These are the business definitions signed off with finance. They are implemented once in `src/edv/semantic/model.tmdl`
(DAX) and once, independently, in SQL in `edv.validate.bi.approved_sql`.

| Measure | Definition |
|---|---|
| Gross Revenue | Sum of order amount, all statuses |
| Net Revenue | Sum of order amount where status = COMPLETED |
| Order Count | Number of orders |
| Cancelled Orders | Orders with status = CANCELLED |
| Cancellation Rate | Cancelled Orders ÷ Order Count (blank when there are no orders) |
| Active Customers | Distinct golden customers with at least one completed order; unknown customers excluded |
| Average Order Value | Net Revenue ÷ number of completed orders |

Orders whose customer cannot be resolved belong to the unknown member (customer_sk −1, region UNKNOWN). They are
counted in revenue and never dropped.

## Three references

1. **Source control totals:** Order Count, Gross Revenue, Net Revenue, Cancelled Orders and Cancellation Rate,
   computed from the landing files with the csv module. No pipeline code is involved.
2. **Approved calculations:** the SQL above, per region and overall, including Active Customers.
3. **Expected business outcomes:** finance's figures (Net Revenue per region, to the cent) from the generator's
   answer key.

Tolerance: 0.005 on amounts, 1e-9 on rates, exact on counts.

## Sources of Power BI results

| Adapter | Use |
|---|---|
| `LocalEngine` | Evaluates the model's DAX against Gold. Used in CI. Supports SUM, COUNTROWS, DISTINCTCOUNT, DIVIDE, CALCULATE with column filters, SUMMARIZECOLUMNS and ROW; anything else raises `Unsupported` instead of guessing. |
| `ExportFile` | A saved `executeQueries` response (REST API, DAX Studio, pipeline export), validated offline. |
| `ExecuteQueriesClient` | `POST /v1.0/myorg/datasets/{id}/executeQueries` with a bearer token from `PBI_ACCESS_TOKEN`. The request and response handling are unit-tested with a stubbed transport; it has not been run against a tenant. |

## Cases

- Every measure against all three references, overall and per region.
- Regions sum to the total.
- Net Revenue excludes cancelled and returned orders. Seeded defect `measure-net-includes-cancelled` must fail this.
- Active Customers counts people, not source records. Before stewardship it reads 804 against 774 people; after, 774.
- DIVIDE by zero returns blank.
- A tampered export is caught.
