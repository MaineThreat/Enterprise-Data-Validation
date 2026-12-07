## Defects found while building and testing the platform

These are real findings from this project's own test runs. They are not the seeded defects.

| ID | Severity | Found by | Finding | Root cause | Resolution |
|---|---|---|---|---|---|
| DEF-001 | Major | `test_people_who_moved_are_matched_by_ssn_and_birth_date` | A person who moved was never compared with their own ERP record: CRM had the old address and no date of birth, ERP the new address. | No blocking key covered "same SSN last four, same surname" when the date of birth was missing in one source. | Added the blocking key `ssn_last4_last_name` and rule `M4_SSN4_FULLNAME` (confidence 0.80, so the pair goes to a steward and is never auto-merged). |
| DEF-002 | Major | `test_active_customers_counts_people_not_source_records` | After stewardship, Active Customers read 782 against 774 real people. 25 people were split, all through e-commerce accounts with a personal e-mail and no phone, birth date or SSN. | Name, postal code and street agreed, but the fuzzy score (0.71) fell below the review band, so no steward ever saw the pair. | Added rule `M5_NAME_ADDRESS` (0.80, review only). Households share addresses, so these pairs are always decided by a person. After the fix: recall 1.0 after stewardship, and Active Customers equals 774. |
| DEF-003 | Major | `test_failure_at_any_later_step_is_recoverable` | A failed stewardship re-apply run could not be resumed. The resume re-ran the Bronze load and hit the watermark. | A run limited to MDM, Gold and publish recorded no checkpoint for the steps it skipped. | Skipped steps are recorded as `SKIPPED` checkpoints and treated as done on resume. |
| DEF-004 | Major | Pipeline integration run | The stewardship re-apply run was denied publication for "lineage incomplete". | The publish gate looked only at the current run's lineage, and a re-apply run has no Bronze or Silver steps. | Lineage is evaluated across all runs of the same batch, in both the publish gate and the lineage check. |
| DEF-005 | Major | Security integration run | Publishing to PostgreSQL failed: `COPY FROM not supported with row-level security`. | Bulk COPY into tables with RLS enabled. | The serving publish uses batched parameterised INSERTs. |
| DEF-006 | Minor | `test_every_measure_matches_source_totals_and_approved_calculations` | The DAX evaluator rejected `COUNTROWS(fact_orders)`. | The parser expected a column reference, not a bare table name. | Bare names are parsed as table references. |
| DEF-007 | Minor | Test-result collection under xdist | The RTM showed every requirement as uncovered when tests ran in parallel. | Requirement markers were read from collected items, which exist only in worker processes. | Markers travel with each report as `user_properties`, and only the controlling process writes results. |
| DEF-008 | Minor | Performance during development | One batch took 59 s. | Row-by-row inserts. | Bulk inserts through registered DataFrames: about 6 s per batch. |

### Observations, not defects

- Before stewardship, Active Customers reads 804 against 774 real people. The 236 open review tasks hide 213 true
  matches. The readiness gates require the queue to be cleared, so a report cannot be published with this overstatement.
- The REVIEW band is 90% true matches and the NO_MATCH band 0%. The bands are doing their job: uncertain pairs go to a
  person, and the AUTO band (1,856 pairs) has no false merges.
