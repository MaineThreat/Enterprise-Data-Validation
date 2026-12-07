# Test plan

## Scope

The customer master and sales data platform:

- landing files from CRM, ERP and the e-commerce shop, plus orders;
- the Bronze, Silver, MDM, stewardship and Gold layers;
- PostgreSQL serving databases (dev, prod);
- the Power BI semantic model;
- the supervisory authority over automated decisions;
- the reports produced for release.

Out of scope: source-system front ends, Power BI visuals and layout, and network and infrastructure security.

## Approach

| Test type | Marker | Purpose | Oracle (what "correct" is measured against) |
|---|---|---|---|
| Functional | `functional`, `mapping` | Each transformation and comparison behaves as specified | Specification examples; an independent re-implementation of the mapping |
| Integration | `integration` | Layers hand over complete, correct data | File checksums and row counts; saved Power BI exports |
| System | `system` | Whole pipeline runs, fails and recovers like production | End-to-end reconciliation after restart; CLI exit codes |
| Regression | `regression` | Approved behaviour does not move | `tests/baselines/metrics.json`; idempotent re-runs |
| Reconciliation | `reconciliation` | Totals agree from landing files to Gold | Landing files read with the csv module, not pipeline code |
| Data quality | `dq` | Six quality dimensions | `config/dq_rules.yaml`; each rule shown to catch a planted violation |
| MDM | `mdm`, `stewardship` | Matching, crosswalk, survivorship, golden records, stewardship | Generator's answer key; independent survivorship oracle |
| ETL | `etl` | Loads, watermarks, rejects, restart, lineage, publication | Load log, checkpoints, lineage graph |
| BI | `bi` | Measures equal approved calculations and source totals | Source control totals, approved SQL, finance figures |
| Security | `security`, `postgres` | RBAC, least privilege, PII, RLS, environments, deployment, non-prod data | `config/access_matrix.yaml`, compared with the database's actual grants |
| Governance | `governance` | Supervisor, receipts, reports | `config/authority.yaml`; ledger verification |
| UAT support | `uat` | Business scenarios for sign-off | Given / When / Then scripts (`docs/uat-scripts.md`) |

Each test carries `@pytest.mark.req(...)` linking it to `requirements/requirements.yaml`. The RTM is generated from
these links and the latest results.

## Test data

`edv generate` writes two batches for 1,240 synthetic people (seed 20261207). The data includes these hard cases:

- within-source duplicates;
- nicknames;
- typos;
- ERP "LAST, FIRST" names;
- day/month date swaps;
- ZIPs that lost leading zeros;
- several phone formats;
- people who moved (one source has an old address and no date of birth);
- twins at the same address;
- parents and adult children with the same name;
- common names;
- e-commerce accounts with only a name and address;
- orphan orders;
- cancelled and returned orders;
- e-mail changes in the second batch.

The answer key in `truth/` is read only by tests and the simulated stewards.

## Entry and exit criteria

- **Entry:** the build installs, the data generates, and the PostgreSQL service is reachable in CI.
- **Exit (the release gates in `config/readiness.yaml`, 14 gates):**
  - reconciliation agrees, with zero mapping mismatches and zero critical DQ failures;
  - matching precision ≥ 0.99 and recall ≥ 0.95 after stewardship, with the queue cleared;
  - the survivorship oracle and crosswalk agree;
  - BI agrees;
  - lineage is complete;
  - receipts verify;
  - security checks pass;
  - there are no test failures and every requirement is covered;
  - every seeded defect is caught.

  `edv release-check` exits 0 only when all of these hold, and refuses to run while a seeded defect is switched on.

## Is the suite trustworthy? The defect matrix

`edv defects` switches each of 14 realistic bugs on in turn (`src/edv/defects.py`) and runs the relevant tests.
Each bug must make at least one test fail. The bugs are:

- raw phone kept;
- ZIP cast to a number;
- auto-merge threshold lowered;
- wrong e-mail survivorship;
- unmerge without audit;
- overrides lost;
- double load;
- non-idempotent restart;
- orphan orders dropped;
- lineage step missing;
- Net Revenue including cancelled orders;
- non-prod PII unmasked;
- row-level security missing;
- supervisor skipping authority.

## Environments and roles

| Environment | Use |
|---|---|
| Local | DuckDB workspace and a throwaway PostgreSQL cluster (`edv.security.pg.cluster`) |
| CI | GitHub Actions; each test process starts its own PostgreSQL cluster from the runner's binaries; `EDV_REQUIRE_PG=1` turns a missing database into a failure |

The synthetic users and their roles are in `config/authority.yaml`.

## Deliverables

All are written by `edv report` to `<workspace>/out/`:

- test plan (this document plus a generated inventory);
- RTM (`rtm.csv`, `rtm.html`);
- defect report;
- reconciliation report;
- UAT sign-off pack;
- readiness summary;
- executive report;
- evidence JSON;
- a manifest covered by a signed receipt.

The regression suite is `tests/test_regression.py`, together with the defect matrix.
