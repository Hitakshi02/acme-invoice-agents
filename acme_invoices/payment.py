"""The only code that can move money. It trusts no earlier step."""

import sys
from decimal import ROUND_HALF_UP, Decimal

from . import rules
from .config import Settings
from .db import Database
from .models import Invoice, Outcome
from .normalize import invoice_number, vendor_key


class PaymentBlocked(Exception):
    """A payment rule was not met. No money was sent."""


class PaymentFailed(Exception):
    """The bank call failed or its result is unknown."""


def mock_payment(vendor: str, amount: Decimal) -> dict:
    """Stand-in for the banking API in the brief. Prints to stderr to keep stdout for results."""
    print(f"Paid {amount} to {vendor}", file=sys.stderr)
    return {"status": "success"}


def amount_payable(invoice: Invoice, db: Database, rate: Decimal | None = None) -> Decimal:
    """The total in USD, less anything already paid on this invoice number."""
    if invoice.total is None:
        raise PaymentBlocked("The invoice has no total.")
    if invoice.currency != "USD" and rate is None:
        raise PaymentBlocked(f"An exchange rate from {invoice.currency} to USD is needed.")
    if rate is not None and rate <= 0:
        raise PaymentBlocked("The exchange rate must be above zero.")
    total = invoice.total if invoice.currency == "USD" else invoice.total * rate
    paid = db.payments_for(vendor_key(invoice.vendor), invoice_number(invoice.invoice_number))
    due = total - sum((payment["amount"] for payment in paid), Decimal())
    return due.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def pay(
    invoice: Invoice,
    text: str,
    run_id: str,
    db: Database,
    settings: Settings,
    approved_by_person: bool = False,
    rate: Decimal | None = None,
    pay_fn=mock_payment,
) -> Decimal:
    """Re-run every rule, reserve the payment, then call the bank."""
    floor = rules.outcome_floor(rules.run_all(invoice, text, db, settings, run_id))
    allowed = Outcome.HOLD if approved_by_person else Outcome.APPROVE
    if floor.strictness > allowed.strictness:
        raise PaymentBlocked("The invoice does not pass the payment rules.")

    amount = amount_payable(invoice, db, rate)
    if amount <= 0:
        raise PaymentBlocked("Nothing is left to pay on this invoice.")

    vendor, number = vendor_key(invoice.vendor), invoice_number(invoice.invoice_number)
    if not vendor or not number:
        raise PaymentBlocked("A payment needs a vendor and an invoice number.")
    if not db.reserve_payment(vendor, number, invoice.revision, run_id, amount):
        raise PaymentBlocked("This invoice already has a payment.")
    try:
        response = pay_fn(invoice.vendor, amount)
    except Exception as error:
        # The bank may have acted before the error, so the reservation stays and
        # blocks any retry until a person has checked.
        db.finish_payment(vendor, number, invoice.revision, "unknown")
        raise PaymentFailed(f"The payment call failed: {error}") from error
    if response.get("status") != "success":
        db.finish_payment(vendor, number, invoice.revision, "unknown")
        raise PaymentFailed(f"The bank answered: {response.get('status', 'no status')}")
    db.finish_payment(vendor, number, invoice.revision, "paid")
    return amount
