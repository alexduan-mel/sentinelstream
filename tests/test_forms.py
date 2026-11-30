from __future__ import annotations

from decimal import Decimal

from filings.forms import FORM_DESCRIPTIONS, form4_summary, form_description, trade_label


def test_forms_have_plain_descriptions_and_amendments_say_so() -> None:
    assert form_description("144") == "Notice of a planned sale of restricted or control shares"
    assert form_description("10-Q") == "Quarterly report"
    assert form_description("SC 13G/A") == "Holding of over 5% by a passive investor (amended)"
    assert form_description(" s-1/a ") == "Registration of new shares, such as for an IPO (amended)"
    assert form_description("1-U") is None
    # Every description is a short phrase, not a sentence.
    assert all(len(text) <= 70 and not text.endswith(".") for text in FORM_DESCRIPTIONS.values())


def test_trades_read_in_plain_words_with_a_fallback_for_rare_codes() -> None:
    assert trade_label("S", "D") == "Sale"
    assert trade_label("F", "D") == "Withheld for tax"
    assert trade_label("J", "D") == "Code J, disposed"
    assert trade_label("Z", None) == "Code Z"


def test_a_form4_summary_lists_the_largest_kinds_then_who_filed() -> None:
    trades = [("S", "D", Decimal("12000")), ("F", "D", 1200), ("A", "A", 300)]
    assert form4_summary(trades, "Huang Jen Hsun", "Director; President and CEO") == [
        "Sale 12,000 sh, withheld for tax 1,200 sh, and 1 other kind",
        "Huang Jen Hsun · Director, President and CEO",
    ]
    assert form4_summary([("P", "A", 1400.5), ("J", "D", 10)], "Jassy Andrew R", "") == [
        "Open-market purchase 1,400.5 sh, Code J, disposed 10 sh",
        "Jassy Andrew R",
    ]
    assert form4_summary([("G", "D", None)], None, None) == ["Gift given"]
    assert form4_summary([], "Doe Jane", "Director") == ["Doe Jane · Director"]
    assert form4_summary([], None, None) == []
