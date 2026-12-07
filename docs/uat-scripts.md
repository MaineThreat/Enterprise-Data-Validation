# UAT scripts

Business scenarios for sign-off. Each one is automated in `tests/test_uat.py`. The UAT sign-off pack
(`out/uat_signoff_pack.md`) lists their latest results, together with sample golden records that business users
check against the source systems.

| # | Given | When | Then | Test |
|---|---|---|---|---|
| U1 | A customer exists in CRM, ERP and the web shop | The loads run | There is one customer record, and its address is the ERP billing address | `test_customer_in_three_systems_becomes_one_golden_record_with_the_billing_address` |
| U2 | A parent and an adult child share a name and an address | Matching runs | They stay two customers | `test_parent_and_child_with_the_same_name_and_address_stay_two_customers` |
| U3 | A customer changes e-mail in CRM | The next batch loads | The customer record shows the new address, and the previous version is kept | `test_a_new_email_in_crm_reaches_the_customer_record_and_the_old_one_is_kept` |
| U4 | A steward rejects a suggested match | The pipeline runs again | The two records stay apart | `test_a_rejected_suggestion_stays_rejected_after_the_next_load` |
| U5 | A steward requests an unmerge and a steward lead approves it | The next run applies it | The record has its own customer ID | `test_a_steward_can_correct_a_wrong_rejection` |
| U6 | Finance's agreed figures for the period | The sales report is refreshed | Net Revenue per region matches to the cent, with unknown customers shown as UNKNOWN | `test_finance_sees_the_agreed_net_revenue_per_region` |
| U7 | Cancelled orders in the period | The report is refreshed | Cancellation Rate = cancelled orders ÷ all orders | `test_cancellation_rate_is_cancelled_orders_over_all_orders` |
| U8 | An analyst in the East region | They open the report | They see East customers only, and no names, e-mails or phone numbers | `test_an_east_analyst_sees_only_east_customers_and_no_personal_data` |

## Manual steps for a business tester

1. Run `edv demo -w uat --fresh`, then open `uat/out/uat_signoff_pack.md`.
2. For each sample golden record, look up its member records in the source systems and confirm it is one person,
   and that the name, e-mail and address shown are the ones the business expects (see `docs/survivorship.md`).
3. Run `edv steward tasks -w uat` and decide a task as `ana.steward`. Try the same as `dana.release` and confirm it
   is refused.
4. Open `uat/out/executive_report.html` and compare the Net Revenue figures with finance's.
5. Sign the pack.
