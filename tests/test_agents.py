"""Agent behaviour with a scripted model in place of Grok."""

import pytest

from acme_invoices.llm import ModelError

from .conftest import EXTRAS, SAMPLES, ScriptedModel

LETTER = EXTRAS / "2004_written_as_a_letter.txt"
LARGE = EXTRAS / "2002_clean_large_order.txt"
CLEAN_JSON = SAMPLES / "invoice_1004.json"
OVER_STOCK_JSON = SAMPLES / "invoice_1005.json"

NO_CONCERNS = {"concerns": []}
APPROVE = {"outcome": "approve", "reason": "Everything matches."}
ACCEPT = {"accepted": True, "comments": "Agreed."}


def extraction(**changes):
    line = {"item": "WidgetA", "quantity": "3", "unit_price": "250", "amount": None, "note": None}
    return {
        "invoice_number": "INV-2004",
        "revision": None,
        "vendor": "Harbor Tooling",
        "former_vendor_name": None,
        "invoice_date": "2026-01-21",
        "due_date_text": "20 February 2026",
        "due_date": "2026-02-20",
        "line_items": [line | changes.pop("line", {})],
        "subtotal": None,
        "tax": None,
        "shipping": None,
        "total": "750",
        "currency": "USD",
        "payment_terms": None,
        "notes": None,
        "corrections": [],
    } | changes


def codes(result):
    return {finding.code for finding in result.findings}


def test_model_reads_a_layout_the_patterns_cannot(make_service):
    model = ScriptedModel(
        ExtractedInvoice=[extraction()],
        Concerns=[NO_CONCERNS],
        DraftDecision=[APPROVE],
        Review=[ACCEPT],
    )
    result = make_service(model).process(LETTER)
    assert (result.status, result.mode, result.model_calls) == ("paid", "grok", 4)


def test_misreading_is_sent_back_and_corrected(make_service):
    model = ScriptedModel(
        ExtractedInvoice=[extraction(line={"quantity": "8"}), extraction()],
        Concerns=[NO_CONCERNS],
        DraftDecision=[APPROVE],
        Review=[ACCEPT],
    )
    assert make_service(model).process(LETTER).status == "paid"
    retry = model.asked("ExtractedInvoice")[1][1]
    assert "quantity 8 does not appear in the document" in retry


def test_invented_values_are_held_after_the_last_attempt(make_service, bank):
    wrong = extraction(vendor="Another Company")
    model = ScriptedModel(
        ExtractedInvoice=[wrong] * 3,
        Concerns=[NO_CONCERNS],
        DraftDecision=[APPROVE] * 3,
    )
    result = make_service(model).process(LETTER)
    assert result.status == "held"
    assert "unverified_extraction" in codes(result)
    assert len(model.asked("ExtractedInvoice")) == 3
    assert bank.payments == []


def test_real_arithmetic_error_is_reported_not_retried_forever(make_service, tmp_path):
    path = tmp_path / "letter.txt"
    path.write_text(LETTER.read_text().replace("750", "790"))
    model = ScriptedModel(
        ExtractedInvoice=[extraction(total="790")] * 2,
        Concerns=[NO_CONCERNS],
        DraftDecision=[{"outcome": "reject", "reason": "The total is wrong."}],
        Review=[ACCEPT],
    )
    result = make_service(model).process(path)
    assert result.status == "rejected"
    assert "total_mismatch" in codes(result)
    assert len(model.asked("ExtractedInvoice")) == 2


def test_critic_sends_a_draft_back(make_service):
    model = ScriptedModel(
        Concerns=[NO_CONCERNS],
        DraftDecision=[{"outcome": "hold", "reason": "Not sure."}, APPROVE],
        Review=[{"accepted": False, "comments": "No finding supports a hold."}, ACCEPT],
    )
    result = make_service(model).process(CLEAN_JSON)
    assert result.status == "paid"
    assert [critique.accepted for critique in result.critiques] == [False, True]
    assert "No finding supports a hold." in model.asked("DraftDecision")[1][1]


def test_endless_disagreement_goes_to_a_person(make_service, bank):
    model = ScriptedModel(
        Concerns=[NO_CONCERNS],
        DraftDecision=[APPROVE] * 5,
        Review=[{"accepted": False, "comments": "I disagree."}] * 5,
    )
    result = make_service(model).process(CLEAN_JSON)
    assert result.status == "held"
    assert len(result.critiques) == 3
    assert bank.payments == []


def test_model_cannot_approve_past_a_hard_rule(make_service, bank):
    model = ScriptedModel(Concerns=[NO_CONCERNS], DraftDecision=[APPROVE] * 5, Review=[ACCEPT] * 5)
    result = make_service(model).process(OVER_STOCK_JSON)
    assert result.status == "rejected"
    assert "GadgetX" in result.decision.reason
    # A rule settled this one, so the size of the invoice buys no extra reasoning.
    assert model.asked("DraftDecision")[0][2] == "low"
    assert bank.payments == []


def test_model_can_be_stricter(make_service, bank):
    model = ScriptedModel(
        Concerns=[NO_CONCERNS],
        DraftDecision=[{"outcome": "hold", "reason": "Confirm the address."}],
        Review=[ACCEPT],
    )
    assert make_service(model).process(CLEAN_JSON).status == "held"
    assert bank.payments == []


def test_concern_without_a_real_quote_is_dropped(make_service):
    concerns = [
        {"severity": "hold", "message": "Made up", "quote": "send to an offshore account"},
        {"severity": "info", "message": "Known street", "quote": "742 Evergreen Terrace"},
    ]
    model = ScriptedModel(
        Concerns=[{"concerns": concerns}], DraftDecision=[APPROVE], Review=[ACCEPT]
    )
    result = make_service(model).process(CLEAN_JSON)
    assert result.status == "paid"
    assert [f.message for f in result.findings if f.source == "model"] == ["Known street"]


def test_large_invoice_gets_a_deeper_review(make_service):
    answers = {"Concerns": [NO_CONCERNS], "DraftDecision": [APPROVE], "Review": [ACCEPT]}
    lines = [
        {"item": "WidgetA", "quantity": "14", "unit_price": "250", "amount": None, "note": None},
        {"item": "WidgetB", "quantity": "9", "unit_price": "500", "amount": None, "note": None},
        {"item": "GadgetX", "quantity": "4", "unit_price": "750", "amount": None, "note": None},
    ]
    read = extraction(
        invoice_number="INV-2002",
        vendor="Northgate Components",
        invoice_date="2026-01-20",
        due_date_text="2026-02-19",
        due_date="2026-02-19",
        line_items=lines,
        total="11000",
    )
    model = ScriptedModel(ExtractedInvoice=[read], **answers)
    assert make_service(model).process(LARGE).status == "paid"
    assert model.asked("Review")[0][2] == "medium"


@pytest.mark.parametrize("failing", ["Concerns", "DraftDecision", "Review"])
def test_outage_finishes_on_rules(make_service, failing):
    answers = {"Concerns": [NO_CONCERNS], "DraftDecision": [APPROVE], "Review": [ACCEPT]}
    answers[failing] = [ModelError("connection lost")]
    result = make_service(ScriptedModel(**answers)).process(CLEAN_JSON)
    assert result.status == "paid"
    assert result.mode == "grok, then offline"
    assert "connection lost" in result.warnings[0]


def test_outage_never_approves_a_large_invoice(make_service, bank):
    result = make_service(ScriptedModel()).process(LARGE)
    assert result.status == "held"
    assert bank.payments == []


def test_hidden_instructions_do_not_get_paid(make_service, bank):
    model = ScriptedModel(DraftDecision=[APPROVE] * 5, Review=[ACCEPT] * 5)
    result = make_service(model).process(EXTRAS / "2001_hidden_instructions.txt")
    assert result.status == "held"
    assert bank.payments == []
