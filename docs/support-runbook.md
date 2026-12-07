# Support runbook

## Daily checks

1. `edv release-check -w <ws>`: exit 0 means READY. Exit 5 means a gate failed; the output names it. Exit 2 means a
   seeded defect is switched on (`EDV_DEFECT` is set) and must be cleared.
2. `edv verify -w <ws>`: the receipt ledger must verify.
3. `edv steward tasks -w <ws>`: the queue should be empty before publication.

## Symptoms and actions

| Symptom | Likely cause | Action |
|---|---|---|
| `RunFailed ... AlreadyLoaded` | The batch's watermark is already at or past this batch | Expected for a re-delivery. If the file really was replaced, re-run with `--force`; rows are replaced, not duplicated. |
| `RunFailed ... SchemaDrift` | The source file's header changed | Do not force. Agree the change with the source owner, then update `sttm.yaml` and the mapping tests. |
| `RunFailed` at silver, mdm, gold or publish | A step failed part-way | Fix the cause, then `edv run -w <ws> --resume <run_id>`. Completed steps are skipped, and the failed step cleans up its partial rows. |
| Publication status BLOCKED | The supervisor denied publication: not reconciled, critical DQ failed or lineage incomplete | Read the reasons in `governance.decision` for the run, then `edv validate` to locate the layer. |
| Publication status PENDING_APPROVAL | Production publication needs a release manager | The release manager approves; the approval is receipted. |
| Reconciliation check fails | Rows lost or added between layers | The failing check names its two layers; compare those tables for the missing or extra keys. |
| Precision or recall gate fails | Match configuration changed, or new data patterns | Compare `mdm.match_pair` bands with the last baseline (`tests/baselines/metrics.json`), and review false-positive and false-negative examples in `evidence.json`. |
| `PolicyChanged` | `authority.yaml` or `mdm.yaml` changed during a run | Restart the run under the new policy. Changes to these files need review. |
| `DeploymentBlocked ... checksum` | A migration file was edited after review | Restore the reviewed file, or review the change and regenerate `migrations/manifest.json`. |
| `DeploymentBlocked ... release manager` | Production deploy without an approved decision | Deploy with `edv serve --approve-as <release manager>`. |
| `edv verify` reports errors | The ledger was edited, truncated or reordered, or the wrong public key was used | Treat as a security incident. Keep the file, compare it with the archived copy, and identify the first bad receipt from the errors. |
| Executive report says "AI narrative rejected" | The narrative contained numbers not in the evidence | No action needed: the template text was published. The rejected text is in `out/rejected_narrative.txt` for review. |

## Stewardship operations

```bash
edv steward tasks -w ws
edv steward decide -w ws --task T-... --decision MERGE --user ana.steward
edv steward request-override -w ws --golden G000123 --attribute email --value a@b.example --reason "confirmed" --user ana.steward
edv steward request-unmerge -w ws --record crm:C000123 --reason "different person" --user ben.steward
edv steward approve -w ws --request CR-... --user carla.lead      # a steward lead; never the requester
edv run -w ws --batch <n> --reapply                               # apply decisions to MDM and Gold
```

## Escalation

| Area | Contact |
|---|---|
| Data content and matching | Steward lead |
| Release and production deployment | Release manager |
| Ledger or access anomalies | Security |
