# Implementation guide

How to put this test platform in front of a real MDM and data platform.

## 1. Install

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"            # add ".[ai]" for Claude-written report narrative
edv demo -w workspace --fresh      # a full run on synthetic data, to confirm the install
```

PostgreSQL 15 or later: install the binaries and the tests start a throwaway cluster per process. Alternatively, set
`EDV_PG_DSN` to a superuser connection string for a dedicated server where `edv_dev`, `edv_prod` and the `edv_*`
roles may be created, and run one test process at a time (roles are server-wide).

## 2. Point it at your platform

| Piece | Replace with | File |
|---|---|---|
| Source layouts | Your source extracts' column lists | `synth.SOURCE_COLUMNS`, `config/sttm.yaml` |
| Mapping rules | Your signed-off source-to-target mapping | `config/sttm.yaml`; add rules in `validate/sttm.py` (independently of the pipeline's code) |
| Data-quality rules | Your rules and severities | `config/dq_rules.yaml` |
| Match rules, thresholds, survivorship | Your MDM tool's configuration, transcribed | `config/mdm.yaml` |
| Authority | Who and what may decide, and what escalates | `config/authority.yaml` |
| Access matrix | Your approved grants, PII columns, RLS and environment access | `config/access_matrix.yaml` |
| Measures | Your semantic model saved as a Power BI project (TMDL) | `semantic/model.tmdl` |
| Release gates | Your thresholds | `config/readiness.yaml` |
| Requirements | Your requirement IDs | `requirements/requirements.yaml` |

If your MDM tool does the matching itself, keep the validators and replace `pipeline/mdm.py` with an extract of its
crosswalk, match pairs and golden records into the same tables (`mdm.xref`, `mdm.match_pair`, `mdm.golden`). The
validators in `validate/` read only those tables.

## 3. Labelled truth

Matching quality needs a labelled sample. Have stewards label several hundred record pairs, stratified across the
AUTO, REVIEW and NO_MATCH bands. Store them as `truth/record_entity.json` (record key to person ID). Precision,
recall and calibration are then measured against that sample.

## 4. Power BI

Export results with `executeQueries` (or DAX Studio) into a folder holding `totals.json` and `by_region.json`, and
validate them with `ExportFile`. Alternatively, set `PBI_ACCESS_TOKEN` and use `ExecuteQueriesClient` with the
dataset ID. Use a service principal with read access to that dataset only.

## 5. Signing key

Each workspace generates an Ed25519 key in `evidence/keys/`. In production, keep the private key in a key vault or
HSM, publish the public key to audit, and never commit either. Rotating the key starts a new ledger. Archive the old
ledger with its public key.

## 6. CI

`.github/workflows/ci.yml` runs these jobs:

- lint and security scan;
- the test suite with real PostgreSQL clusters (`EDV_REQUIRE_PG=1`);
- the defect matrix;
- the demo and the reports;
- the release check.

The reports are uploaded as artefacts.

## 7. AI narrative (optional)

`edv report --ai` asks Claude to write the executive summary. Set `EDV_CLAUDE_MODEL` to the Claude model ID to use,
and sign in with `ant auth login` or set `ANTHROPIC_API_KEY`. Claude sees only the aggregate summary (`render.summarise`): no records and no PII. Any number
not in the evidence gets the narrative rejected and replaced by the template text.
