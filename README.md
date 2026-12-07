# Enterprise Data Validation

A working test platform for master data management (MDM) and data platforms. It runs a realistic customer-and-orders
pipeline (landing files → Bronze → Silver → MDM → Gold → PostgreSQL serving layer and a Power BI semantic model) and
tests every layer: mappings, matching, survivorship, stewardship, loads and restarts, reconciliation, BI measures,
security and governance. A supervisory authority approves, escalates or denies every automated decision, and every
decision is covered by a signed, hash-chained receipt.

Everything runs locally and in CI on synthetic data. The data comes with a hidden answer key (`truth/`), which the
tests use to measure matching quality and expected business results. The pipeline never reads it.

## What it tests

| Area | What is checked | Where |
|---|---|---|
| Source-to-target mapping | Every Silver value is re-derived from Bronze by an independent implementation of the mapping, record by record | `tests/test_mapping.py`, `docs/sttm.md` |
| Standardisation | Names, dates, e-mail, E.164 phone, USPS street, ZIP with leading zeros (with property-based tests) | `tests/test_mapping.py` |
| Record and column comparison | Missing, extra, duplicate and changed records; count, null, distinct, min, max, sum and fingerprint per column | `tests/test_compare_dq.py` |
| Data quality | 23 rules over correctness, completeness, consistency, uniqueness, referential integrity and business rules, each shown to catch a planted violation | `src/edv/config/dq_rules.yaml` |
| Matching | Precision and recall against the answer key, confidence calibration per band, vetoes for twins and parent/child pairs, people who moved | `tests/test_mdm.py` |
| Crosswalk, survivorship, golden records | Crosswalk completeness and history, an independent survivorship oracle, stable golden IDs, Type-2 history | `tests/test_mdm.py`, `docs/survivorship.md` |
| Stewardship | Exception queue, role checks, maker-checker for overrides and unmerges, merge and unmerge, audit history | `tests/test_stewardship.py` |
| ETL | Historical and incremental loads, watermarks, file checksums, rejects, schema drift, restart from the failed step, lineage, gated Gold publication | `tests/test_etl.py` |
| Reconciliation | Control totals from landing files to Gold; every break located at its layer | `tests/test_reconciliation.py` |
| BI | Semantic-model measures (TMDL and DAX) against source control totals, approved SQL and finance's expected figures; Power BI export and REST adapters | `tests/test_bi.py`, `docs/bi-test-plan.md` |
| Security | Exact access matrix, least privilege, PII column denial, row-level security, environment separation, deployment controls, masking of non-production data, on a real PostgreSQL 16 | `tests/test_security.py` |
| Governance | Supervisor outcomes, policy lock, receipt ledger verification and tamper detection | `tests/test_governance.py` |
| Reports | Test plan, RTM, defect report, reconciliation report, UAT pack, readiness summary, executive report; AI narrative with a grounding check | `tests/test_reports.py` |
| UAT | Business scenarios written as Given / When / Then | `tests/test_uat.py`, `docs/uat-scripts.md` |
| Regression | Key metrics against an approved baseline; re-runs change nothing | `tests/test_regression.py` |

## Results on the release candidate

Latest local run (seed 20261207, 1,240 synthetic people, 2,774 source records, 3,066 orders):

- **Tests:** 170 of 170 pass, including the PostgreSQL security tests. Every one of the 38 requirements has at least
  one passing test.
- **Seeded defects:** all 14 are caught. The defect matrix switches each realistic bug on in turn
  (`EDV_DEFECT=<name>`) and requires a test of the expected kind to fail.
- **Matching before stewardship:** precision 1.000 and recall 0.908. The AUTO band is 100% correct (1,856 pairs).
  236 pairs land in the REVIEW queue, of which 90% are true matches, so a steward is needed.
- **Matching after stewardship:** 1,240 golden records for 1,240 people, with no split people and no over-merges.
  Here the stewards are simulated from the answer key, as a UAT tester would work from an answer sheet.
- **Reconciliation:** 15 of 15 control checks agree. 3,066 orders worth 305,660.55 reach Gold unchanged.
- **BI:** 28 of 28 measure checks agree with source totals, approved SQL and expected figures, to the cent.
- **Security:** 7 of 7 checks pass.
- **Readiness:** 14 of 14 release gates pass, so the verdict is READY.

## Quick start

Requirements: Python 3.11+. PostgreSQL 15+ binaries are optional; without them, the security tests are skipped
unless `EDV_REQUIRE_PG=1` is set.

```bash
pip install -e ".[dev]"
edv demo -w workspace --fresh       # generate, load both batches, steward, deploy and test security, write reports
EDV_RESULTS_FILE=workspace/out/test_results.json pytest -n 4
edv defects -w workspace            # every seeded defect must be caught (about 3 minutes on 4 cores)
edv report -w workspace             # --ai (with EDV_CLAUDE_MODEL set): Claude-written narrative, grounding-checked
edv release-check -w workspace      # exit 0 only if all 14 gates pass
```

Open `workspace/out/executive_report.html` for the executive view. The other artefacts are in the same folder.

## Documentation

- [Architecture and supervisory authority](docs/architecture.md)
- [Test plan](docs/test-plan.md), [defect log](docs/defect-log.md), [UAT scripts](docs/uat-scripts.md)
- [Source-to-target mapping](docs/sttm.md), [matching and survivorship](docs/survivorship.md),
  [BI test plan](docs/bi-test-plan.md)
- [Implementation guide](docs/implementation-guide.md), [support runbook](docs/support-runbook.md)

## Limits

- The data is synthetic. Real source systems bring errors the generator does not simulate. The answer key makes
  matching quality measurable here; in production that role is played by a labelled sample reviewed by stewards.
- The Power BI REST adapter (`ExecuteQueriesClient`) is unit-tested with a stubbed transport only. No tenant was
  available. Measures are checked with a local evaluator for a documented subset of DAX, and unsupported DAX is
  refused rather than guessed.
- DuckDB stands in for the warehouse. The serving layer and every security control run on real PostgreSQL.

## Licence

MIT
