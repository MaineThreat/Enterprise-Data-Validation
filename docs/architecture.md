# Architecture and supervisory authority

## Data flow

```
landing/{crm,erp,ecom,orders}/batch_NNN.csv
   │  bronze.load_batch     file SHA-256, rows in / loaded / rejected, watermark per source, schema-drift stop
   ▼
bronze.*  (text, as delivered, with row hash and source line)
   │  silver.build          source-to-target mapping (config/sttm.yaml), standardisation, DQ exceptions
   ▼
silver.customer, silver.orders
   │  mdm.run               blocking → features → rules and vetoes → bands → supervisor → clusters → golden ids
   │                        → survivorship (overrides win) → Type-2 history; stewardship decisions re-applied
   ▼
mdm.xref (crosswalk with history), mdm.golden (SCD2), mdm.audit_history, stewardship.*
   │  gold.build            dim_customer (SCD2, unknown member -1), fact_orders
   ▼
gold.dim_customer, gold.fact_orders
   │  gold.publish          publish agent asks the supervisor: reconciled? critical DQ passed? lineage complete?
   ▼
PostgreSQL edv_dev / edv_prod (security.deploy + serving.publish; dev is masked)
semantic/model.tmdl  →  Power BI (LocalEngine | ExportFile | ExecuteQueriesClient)
```

Every run writes `audit.run`, `audit.checkpoint` (per step), `audit.load_log`, `audit.lineage` (target, sources,
versioned transform) and `audit.publication`. A failed run resumes from its failed step (`edv run --resume`).

## Supervisory authority

Four agents act autonomously: `match-agent` (auto-merges), `publish-agent` (Gold publication), `deploy-agent`
(schema migrations) and `report-agent` (publishing reports with AI-written text). Steward roles act through the same
gate. None of them acts on its own authority. `edv.governance.supervisor.Supervisor.decide` returns one of:

| Outcome | Meaning |
|---|---|
| APPROVED | Within the delegated authority in `config/authority.yaml` |
| ESCALATED | Allowed only with a named role's approval (`approve_escalation`), e.g. production publication needs a release manager |
| DENIED | Outside the actor's authority, or a precondition fails (not reconciled, lineage incomplete, ungrounded narrative) |

Rules live in `config/authority.yaml`: minimum confidence, flags that force escalation (`dob_conflict`,
`ssn_last4_conflict`), maximum cluster size, required facts, and environments that need a person.

**Policy lock.** The supervisor hashes `authority.yaml` and `mdm.yaml` at start-up and refuses to decide
(`PolicyChanged`) if either changes during a run. Every receipt carries that hash.

## Evidence trail and decision receipts

Each batch of decisions is written to `governance.decision` and covered by one receipt appended to
`evidence/receipts.jsonl`:

```json
{"receipt_id": "R-000042", "ts": "...", "kind": "DECISION_BATCH", "actor": "match-agent", "action": "AUTO_MERGE",
 "subject": "212 decisions", "outcome": "APPROVED=210,ESCALATED=2", "policy_sha256": "...",
 "evidence_sha256": "...", "decisions_sha256": "...", "decision_count": 212, "key_id": "...",
 "prev_hash": "<hash of R-000041>", "signature": "<Ed25519 over the canonical body>", "hash": "<SHA-256>"}
```

`edv verify` (`verify_ledger`) checks numbering, hashes, the hash chain, Ed25519 signatures and, optionally, that
every receipt was signed under a known policy. The tests show that editing, re-hashing, deleting, reordering or
truncating receipts is detected, and that another key cannot vouch for the ledger.

The signing key is generated per workspace in `evidence/keys/` (mode 0600) and is never committed. In production it
belongs in a key vault or HSM, with the public key published to auditors.

## Reports and generative AI

`edv report` collects evidence (`reports/evidence.py`) and writes the test plan, RTM, defect report, reconciliation
report, UAT pack, readiness summary and executive report, with a SHA-256 manifest covered by a publication receipt.

The executive narrative is written by `TemplateWriter`, or by Claude (`ClaudeWriter`) when `--ai` is given and
credentials are present. The writer sees only an aggregate summary: no records and no PII. Every number in the
narrative must appear in that summary. Otherwise the report agent's publication is DENIED, the AI text is kept
aside as `rejected_narrative.txt`, and the template text is published. Refusals, errors and empty answers also fall
back to the template, and the report names which writer produced the text.
