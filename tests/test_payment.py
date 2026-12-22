from decimal import Decimal

import pytest

from acme_invoices.models import Invoice
from acme_invoices.payment import PaymentBlocked, pay
from acme_invoices.service import ResolutionError

from .conftest import SAMPLES


def held_run(service, name):
    result = service.process(SAMPLES / name)
    assert result.status == "held"
    return result.run_id


def test_revision_pays_only_the_difference(service, bank):
    service.process(SAMPLES / "invoice_1004.json")
    run_id = held_run(service, "invoice_1004_revised.json")
    result = service.resolve(run_id, True, "Dana", "Checked the PO amendment")
    assert result.amount_payable == Decimal("4050.00")
    assert result.decision.decided_by == "Dana"
    assert [amount for _, amount in bank.payments] == [Decimal("1890.00"), Decimal("4050.00")]


def test_original_after_paid_revision_is_a_duplicate(service, bank):
    run_id = held_run(service, "invoice_1004_revised.json")
    service.resolve(run_id, True, "Dana", "First version seen")
    assert service.process(SAMPLES / "invoice_1004.json").status == "rejected"
    assert [amount for _, amount in bank.payments] == [Decimal("5940.00")]


def test_foreign_currency_needs_a_rate(service, bank):
    run_id = held_run(service, "invoice_1014.xml")
    with pytest.raises(ResolutionError, match="exchange rate"):
        service.resolve(run_id, True, "Dana", "Looks right")
    assert service.db.get_run(run_id)["status"] == "held"
    result = service.resolve(run_id, True, "Dana", "Rate from the bank", Decimal("1.1"))
    assert result.amount_payable == Decimal("4537.50")


def test_held_invoice_can_only_be_resolved_once(service, bank):
    run_id = held_run(service, "invoice_1012.txt")
    service.resolve(run_id, True, "Dana", "Called the vendor")
    with pytest.raises(ResolutionError, match="no longer waiting"):
        service.resolve(run_id, True, "Lee", "Called the vendor")
    assert len(bank.payments) == 1


def test_rejecting_a_held_invoice_pays_nothing(service, bank):
    result = service.resolve(held_run(service, "invoice_1012.txt"), False, "Dana", "Not our vendor")
    assert result.status == "rejected"
    assert bank.payments == []


def test_resolution_needs_a_name_and_a_reason(service):
    run_id = held_run(service, "invoice_1012.txt")
    with pytest.raises(ResolutionError, match="name and a reason"):
        service.resolve(run_id, True, " ", "ok")


def test_a_person_cannot_pay_a_rejected_invoice(service, bank):
    result = service.process(SAMPLES / "invoice_1003.txt")
    with pytest.raises(ResolutionError):
        service.resolve(result.run_id, True, "Dana", "Pay it")
    assert bank.payments == []


@pytest.mark.parametrize("failure", ["error", "refusal"])
def test_failed_payment_is_never_retried_automatically(service, bank, failure):
    if failure == "error":
        bank.error = TimeoutError("no answer")
    else:
        bank.response = {"status": "declined"}
    result = service.process(SAMPLES / "invoice_1001.txt")
    assert result.status == "payment_failed"
    assert "Check with the bank" in result.warnings[0]
    paid_before = len(bank.payments)

    bank.error, bank.response = None, {"status": "success"}
    assert service.process(SAMPLES / "invoice_1001.txt").status == "rejected"
    assert len(bank.payments) == paid_before


def test_payment_step_checks_the_rules_itself(service, bank):
    bad = Invoice(invoice_number="INV-9", vendor="X", total=Decimal(100))
    with pytest.raises(PaymentBlocked, match="payment rules"):
        pay(bad, "", "run", service.db, service.settings, pay_fn=bank)
    assert bank.payments == []


def test_only_one_payment_can_be_reserved(service):
    args = ("vendor", "INV-1", "")
    assert service.db.reserve_payment(*args, "run-1", Decimal(5)) is True
    assert service.db.reserve_payment(*args, "run-2", Decimal(5)) is False
