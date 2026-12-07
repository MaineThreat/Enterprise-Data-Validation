"""Source-to-target mapping and standardisation (functional)."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from edv.pipeline import standardize as s
from edv.validate import sttm

pytestmark = [pytest.mark.functional, pytest.mark.mapping]


@pytest.mark.req("MDM-01")
def test_every_silver_customer_value_matches_the_mapping(con):
    """Every Silver customer value equals the value re-derived from Bronze by the mapping."""
    res = sttm.validate_customers(con)
    assert res["summary"]["missing_in_right"] == 0 and res["summary"]["extra_in_right"] == 0, res["summary"]
    bad = {c: v for c, v in res["per_column"].items() if v["mismatches"]}
    assert not bad, f"mapping mismatches {bad}; examples {res['summary']['examples']}"


@pytest.mark.req("MDM-01")
def test_every_silver_order_matches_the_mapping(con):
    res = sttm.validate_orders(con)
    assert res["ok"], res["summary"]


@pytest.mark.req("MDM-02")
@pytest.mark.parametrize("raw, expected", [
    ("(410) 555-0123", "+14105550123"), ("410.555.0123", "+14105550123"), ("+1 410 555 0123", "+14105550123"),
    ("1-410-555-0123", "+14105550123"), ("4105550123", "+14105550123"), ("555-0123", None), ("", None)])
def test_phone_is_standardised_to_e164(raw, expected):
    assert s.phone(raw) == expected


@pytest.mark.req("MDM-02")
@pytest.mark.parametrize("raw, expected", [("2134", "02134"), ("02134", "02134"), ("21201-1234", "21201"),
                                           ("", None), ("ABCDE", None)])
def test_zip_keeps_leading_zeros(raw, expected):
    """ZIPs that lost a leading zero in an upstream spreadsheet export are restored to five digits."""
    assert s.postal(raw) == expected


@pytest.mark.req("MDM-02")
def test_erp_name_split_and_dates():
    assert s.split_last_first("O'NEIL,  MARY  ANN") == ("Mary Ann", "O'Neil")
    assert str(s.iso_date("02/29/1960", "%m/%d/%Y")) == "1960-02-29"
    assert s.iso_date("13/01/1960", "%m/%d/%Y") is None


@pytest.mark.req("MDM-02")
@pytest.mark.parametrize("raw, expected", [("12 Oak Street", "12 OAK ST"), ("12 OAK ST.", "12 OAK ST"),
                                           ("12 oak st", "12 OAK ST"), ("7 Mill Boulevard", "7 MILL BLVD")])
def test_street_follows_usps_abbreviations(raw, expected):
    assert s.street(raw) == expected


@pytest.mark.req("MDM-02")
@pytest.mark.parametrize("raw, expected", [(" Ana.Lee@Example.COM ", "ana.lee@example.com"), ("not-an-email", None),
                                           ("a@b", None)])
def test_email_lowercased_and_validated(raw, expected):
    assert s.email(raw) == expected


@pytest.mark.req("MDM-02")
@given(st.from_regex(r"[2-9][0-9]{2}[2-9][0-9]{6}", fullmatch=True), st.sampled_from(
    ["({a}) {b}-{c}", "{a}.{b}.{c}", "+1 {a} {b} {c}", "{a}{b}{c}", "1-{a}-{b}-{c}"]))
def test_any_us_phone_format_gives_the_same_e164(digits, fmt):
    raw = fmt.format(a=digits[:3], b=digits[3:6], c=digits[6:])
    assert s.phone(raw) == "+1" + digits == sttm.rule("e164_us")(raw)
