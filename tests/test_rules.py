from datetime import date
from decimal import Decimal

import pytest

from acme_invoices import normalize
from acme_invoices.readers import parse_text


def codes(result):
    return {finding.code: finding.severity.value for finding in result.findings}


def test_stock_is_added_up_across_lines(service, invoice_file):
    lines = [{"item": name, "quantity": 8, "unit_price": 250} for name in ("WidgetA", "Widget A")]
    result = service.process(invoice_file(line_items=lines, total=4000))
    assert codes(result) == {"over_stock": "reject"}


def test_paying_does_not_use_up_stock(service, invoice_file):
    lines = [{"item": "WidgetA", "quantity": 15, "unit_price": 250}]
    for number in ("INV-1", "INV-2"):
        path = invoice_file(
            invoice_number=number, vendor=f"Vendor {number}", line_items=lines, total=3750
        )
        assert service.process(path).status == "paid"


@pytest.mark.parametrize(
    ("changes", "code", "status"),
    [
        ({"total": 500.04}, None, "paid"),
        ({"total": 501}, "total_mismatch", "rejected"),
        ({"vendor": ""}, "missing_fields", "rejected"),
        ({"invoice_number": ""}, "missing_fields", "rejected"),
        ({"due_date": ""}, "unclear_due_date", "held"),
        ({"due_date": "2026-01-21"}, "due_date_conflicts_with_terms", "held"),
        ({"date": "2026-02-15", "due_date": "2026-03-17"}, "future_invoice_date", "held"),
        ({"notes": "URGENT"}, "payment_pressure", "held"),
        ({"currency": "GBP"}, "foreign_currency", "held"),
        (
            {"line_items": [{"item": "WidgetA", "quantity": 0, "unit_price": 250}]},
            "invalid_quantity",
            "rejected",
        ),
    ],
)
def test_single_problem(service, invoice_file, changes, code, status):
    result = service.process(invoice_file(**changes))
    assert result.status == status
    assert code is None or code in codes(result)


@pytest.mark.parametrize(("quantities", "deep"), [((13, 8, 2), False), ((14, 8, 3), True)])
def test_totals_just_under_the_limit_get_the_deep_review(service, invoice_file, quantities, deep):
    prices = {"WidgetA": 250, "WidgetB": 500, "GadgetX": 750}
    lines = [
        {"item": item, "quantity": quantity, "unit_price": price}
        for (item, price), quantity in zip(prices.items(), quantities, strict=True)
    ]
    total = sum(line["quantity"] * line["unit_price"] for line in lines)
    result = service.process(invoice_file(line_items=lines, total=total))
    assert total < 10_000
    assert ("deep_review" in codes(result)) is deep
    assert result.status == ("held" if deep else "paid")


def test_same_date_and_total_under_a_new_number_is_held(service, invoice_file):
    assert service.process(invoice_file()).status == "paid"
    result = service.process(invoice_file(invoice_number="INV-2"))
    assert codes(result) == {"possible_duplicate": "hold"}


def test_reused_number_is_rejected_even_with_a_new_total(service, invoice_file):
    service.process(invoice_file())
    lines = [{"item": "WidgetA", "quantity": 4, "unit_price": 250}]
    result = service.process(invoice_file(line_items=lines, total=1000))
    assert codes(result) == {"duplicate": "reject"}


def test_corrected_invoice_is_accepted_after_a_rejection(service, invoice_file):
    assert service.process(invoice_file(total=900)).status == "rejected"
    assert service.process(invoice_file()).status == "paid"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("26-Jan-2O26", date(2026, 1, 26)),
        ("January 27, 2026", date(2026, 1, 27)),
        ("01/28/2026", date(2026, 1, 28)),
        ("yesterday", None),
        ("2026-02-30", None),
    ],
)
def test_parse_date(text, expected):
    assert normalize.parse_date(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [("$3,500.O0", "3500.00"), ("(250.00)", "-250.00"), ("-5", "-5"), ("n/a", None)],
)
def test_parse_decimal(text, expected):
    assert normalize.parse_decimal(text) == (Decimal(expected) if expected else None)


@pytest.mark.parametrize("text", ["1012", "INV 1012", "inv-1012", "INV#1012"])
def test_invoice_number_spellings_match(text):
    assert normalize.invoice_number(text) == "INV-1012"


def test_ordinary_words_are_not_repaired():
    text = "Orlando Tools 10 lots, 5 oz each"
    assert normalize.fix_ocr_digits(text) == text
    assert parse_text(text).corrections == []
