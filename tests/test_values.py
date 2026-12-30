import pytest

import values


@pytest.mark.parametrize("value,number,positive,price", [
    (1, True, True, True), (0.5, True, True, True), (0, True, False, False), (-0.5, True, False, False),
    (float("nan"), True, False, False), (float("inf"), True, True, False), (True, False, False, False),
    ("1", False, False, False), (None, False, False, False),
])
def test_the_three_checks_differ_in_what_they_accept(value, number, positive, price):
    assert values.is_number(value) is number
    assert values.is_positive(value) is positive
    assert values.is_price(value) is price


@pytest.mark.parametrize("value,found", [
    (1, 1.0), ("0.5", 0.5), (True, 1.0), (0, None), ("0", None), (-0.5, None), ("nan", None), ("inf", None),
    (10 ** 400, None), ("text", None), (None, None),
])
def test_positive_also_reads_text(value, found):
    assert values.positive(value) == found


def test_rate_row_has_every_field_in_the_published_order():
    ins = {"code": "sol", "kind": "crypto", "unit": 1, "quote": "usd", "en": "Solana", "fa": "سولانا", "flag": "S",
           "bonbast_key": None}
    row = values.rate_row(ins, price=150.0)
    assert list(row) == ["code", "kind", "unit", "quote", "buy", "sell", "price", "en", "fa", "flag", "icon",
                         "computed", "buyRaw", "sellRaw"]
    assert row["price"] == 150.0 and row["computed"] is False
    assert [row[k] for k in ("buy", "sell", "buyRaw", "sellRaw")] == [None] * 4


@pytest.mark.parametrize("flag,icon", [
    ("\U0001F1FA\U0001F1F8", "/icons/flags/1/us.png"), ("\U0001F1EA\U0001F1FA", "/icons/flags/1/eu.png"),
    ("\U0001F1E6\U0001F1FF", "/icons/flags/1/az.png"), ("\U0001F947", None), ("\U0001F3F3\ufe0f", None),
    ("us", None), ("\U0001F1FA", None), ("\U0001F1FA\U0001F1F8\U0001F1FA", None), ("", None), (None, None), (7, None),
    ("\U0001F1FA\U0001F200", None),
])
def test_only_a_country_flag_has_an_icon(flag, icon):
    assert values.flag_icon(flag) == icon
    ins = {"code": "x", "kind": "currency", "unit": 1, "quote": "toman", "en": "X", "fa": "x", "flag": flag}
    assert values.rate_row(ins)["icon"] == icon
