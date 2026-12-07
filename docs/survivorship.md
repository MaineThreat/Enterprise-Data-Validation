# Matching, golden records and survivorship

Configuration: `src/edv/config/mdm.yaml`. Its SHA-256 is locked by the supervisor and recorded on every receipt.

## Candidate pairs (blocking)

Two records are compared if any of these keys agree:

- e-mail;
- phone;
- SSN last four + date of birth;
- first three letters of surname + birth year;
- surname + postal code;
- SSN last four + surname.

## Rules and confidence

| Rule | Fires when | Confidence | Band |
|---|---|---|---|
| M1_SSN4_DOB_SURNAME | SSN last four and date of birth equal, surname similar ≥ 0.92 | 0.98 | AUTO |
| M2_EMAIL_NAME | E-mail equal, surname ≥ 0.92, first name ≥ 0.85 (nicknames resolved) | 0.95 | AUTO |
| M3_PHONE_NAME_POSTAL | Phone and postal code equal, names similar | 0.88 | REVIEW (households share phones) |
| M4_SSN4_FULLNAME | SSN last four equal, names similar, no date of birth to confirm | 0.80 | REVIEW |
| M5_NAME_ADDRESS | Names similar, postal code equal, street ≥ 0.95 | 0.80 | REVIEW (households share addresses) |
| F1_WEIGHTED | Weighted agreement over the attributes both records have | computed | by threshold |

A pair's confidence is the highest of the rules that fire. Two vetoes then cap it at 0.60, which is never merged:

- **dob_conflict:** both dates are present and differ, other than a day/month swap. This keeps parent and child
  apart.
- **ssn_last4_conflict:** both are present and differ. This keeps twins apart.

Bands: AUTO ≥ 0.92, REVIEW ≥ 0.75, NO_MATCH below. The match agent may merge AUTO pairs, subject to the supervisor,
which escalates flagged pairs and clusters larger than 6. REVIEW pairs go to the stewardship queue.

## Golden records

Clusters are built with union-find over approved AUTO pairs and steward MERGE decisions. Steward NO_MERGE decisions
and approved unmerges are respected on every run. A cluster keeps the earliest golden ID its members already had (others are retired with a MERGE event), so
IDs are stable across batches. A golden record that changes gets a new version (Type 2: `version`, `valid_from`,
`valid_to`, `is_current`). The crosswalk `mdm.xref` keeps every earlier link as history.

## Survivorship

| Attribute | Rule |
|---|---|
| first_name, last_name, ssn_last4 | Most trusted source with a value (CRM, then ERP, then e-commerce) |
| dob | Most frequent value; ties go to the most trusted source |
| email, phone | Most recently updated record with a value |
| address_line, city, state, postal_code | Together, from ERP (verified billing address); otherwise the most recent |
| Any attribute | An approved steward override wins (maker-checker: requested by a steward, approved by a steward lead) |

Each golden record carries `provenance`, naming the source record (or `override:<request>`) each attribute came
from. `edv.validate.mdm_eval.survivorship` is an independent oracle that recomputes every golden attribute from the
crosswalk and Silver, and the release gate requires zero disagreements.
