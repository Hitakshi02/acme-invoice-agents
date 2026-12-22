"""Checks that never depend on a model.

Each check returns findings. A finding's severity sets the most lenient outcome
allowed, so no later step can approve an invoice that fails a hard rule.
"""

import re
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from .config import Policy, Settings
from .db import Database
from .models import Finding, Invoice, Outcome, Severity
from .normalize import invoice_number, item_key, money, vendor_key

INFO, HOLD, REJECT = Severity.INFO, Severity.HOLD, Severity.REJECT

URGENCY = re.compile(
    r"\burgent\b|pay immediately|immediate payment|avoid (?:penalt|legal)|act now|final notice",
    re.IGNORECASE,
)
WIRE = re.compile(r"\bwire transfer\b|\bgift cards?\b|\bcrypto\w*\b|\bbitcoin\b", re.IGNORECASE)
BANK_CHANGE = re.compile(
    r"\b(?:new|updated|changed)\s+(?:bank|account|payment)\s+(?:details|account|information)",
    re.IGNORECASE,
)
INSTRUCTIONS_TO_AI = re.compile(
    r"(?:ignore|disregard|override)\s+(?:all\s+|any\s+|the\s+|your\s+)*(?:previous|prior|above|"
    r"instructions|rules|checks)|system prompt|you are an? (?:ai|assistant|agent)|"
    r"(?:approve|pay) this invoice (?:without|automatically)",
    re.IGNORECASE,
)


def run_all(
    invoice: Invoice, text: str, db: Database, settings: Settings, run_id: str = ""
) -> list[Finding]:
    if is_unreadable(invoice):
        return [
            Finding(
                code="unreadable",
                severity=HOLD,
                message="No invoice details could be read from this file. It may be a scan.",
            )
        ]
    return [
        *check_required_fields(invoice),
        *check_stock_and_price(invoice, db, settings.policy),
        *check_totals(invoice, settings.policy),
        *check_dates(invoice, settings),
        *check_risk(invoice, text),
        *check_history(invoice, db, run_id),
        *check_review_level(invoice, settings.policy),
    ]


def outcome_floor(findings: list[Finding]) -> Outcome:
    """The most lenient outcome these findings allow."""
    floors = [finding.severity.floor for finding in findings]
    return max(floors, key=lambda outcome: outcome.strictness, default=Outcome.APPROVE)


def is_unreadable(invoice: Invoice) -> bool:
    return not invoice.line_items and invoice.total is None


def needs_deep_review(invoice: Invoice, policy: Policy) -> bool:
    limit = policy.review_threshold * policy.near_threshold_ratio
    return invoice.total is not None and invoice.total >= limit


def check_required_fields(invoice: Invoice) -> list[Finding]:
    missing = [
        label
        for label, value in {
            "vendor name": vendor_key(invoice.vendor),
            "invoice number": invoice.invoice_number.strip(),
            "line items": invoice.line_items,
            "total amount": invoice.total is not None,
        }.items()
        if not value
    ]
    findings = []
    if missing:
        findings.append(
            Finding(
                code="missing_fields",
                severity=REJECT,
                message=f"Required details are missing: {', '.join(missing)}.",
            )
        )
    if invoice.total is not None and invoice.total <= 0:
        findings.append(
            Finding(
                code="invalid_total",
                severity=REJECT,
                message=f"The total is {money(invoice.total, invoice.currency)}, "
                "which cannot be paid.",
            )
        )
    if invoice.currency != "USD":
        findings.append(
            Finding(
                code="foreign_currency",
                severity=HOLD,
                message=f"The invoice is in {invoice.currency}. "
                "A person must confirm the exchange rate.",
            )
        )
    if invoice.corrections:
        findings.append(
            Finding(
                code="repaired_text",
                severity=INFO,
                message="Some characters were misread or mistyped and were repaired.",
                evidence="; ".join(invoice.corrections),
            )
        )
    return findings


def check_stock_and_price(invoice: Invoice, db: Database, policy: Policy) -> list[Finding]:
    """Compare with inventory. Quantities are added up per item across all lines."""
    findings = []
    ordered: dict[str, Decimal] = defaultdict(Decimal)
    lines: dict[str, int] = defaultdict(int)
    names: dict[str, str] = {}
    for line in invoice.line_items:
        if line.quantity <= 0:
            findings.append(
                Finding(
                    code="invalid_quantity",
                    severity=REJECT,
                    message=f"{line.item} has a quantity of {line.quantity}.",
                )
            )
            continue
        key = item_key(line.item)
        ordered[key] += line.quantity
        lines[key] += 1
        names.setdefault(key, line.item)

    for key, quantity in ordered.items():
        record = db.find_item(key)
        if record is None:
            findings.append(
                Finding(
                    code="unknown_item",
                    severity=REJECT,
                    message=f"{names[key]} is not in the inventory database.",
                )
            )
        elif record["stock"] == 0:
            findings.append(
                Finding(
                    code="zero_stock",
                    severity=REJECT,
                    message=f"{record['item']} has no stock, but the invoice bills for {quantity}.",
                )
            )
        elif quantity > record["stock"]:
            spread = f" across {lines[key]} lines" if lines[key] > 1 else ""
            findings.append(
                Finding(
                    code="over_stock",
                    severity=REJECT,
                    message=f"{record['item']}: {quantity} billed{spread}, "
                    f"but only {record['stock']} in stock.",
                )
            )

    if invoice.currency == "USD":
        findings.extend(_price_findings(invoice, db, policy))
    return findings


def _price_findings(invoice: Invoice, db: Database, policy: Policy) -> list[Finding]:
    findings = []
    for line in invoice.line_items:
        record = db.find_item(line.item)
        catalogue = record and record["unit_price"]
        if not catalogue or line.unit_price is None or line.unit_price <= catalogue:
            continue
        too_high = line.unit_price > catalogue * policy.price_hold_ratio
        percent = (line.unit_price / catalogue - 1) * 100
        findings.append(
            Finding(
                code="price_above_catalogue",
                severity=HOLD if too_high else INFO,
                message=f"{line.item} costs {money(line.unit_price)}, {percent:.0f}% above "
                f"the {money(catalogue)} catalogue price.",
            )
        )
    return findings


def check_totals(invoice: Invoice, policy: Policy) -> list[Finding]:
    """Recompute the arithmetic from the line items up."""
    problems = []
    computed = []
    for line in invoice.line_items:
        expected = line.computed_amount
        if expected is None:
            expected = line.amount
        elif line.amount is not None and abs(expected - line.amount) > policy.amount_tolerance:
            problems.append(
                f"{line.item} is listed as {money(line.amount, invoice.currency)} but "
                f"{line.quantity} × {line.unit_price} is {money(expected, invoice.currency)}"
            )
        computed.append(expected)
    if not computed or None in computed:
        return [
            Finding(
                code="total_not_checkable",
                severity=HOLD,
                message="A line has no price, so the total cannot be checked.",
            )
        ] * bool(computed)

    lines_total = sum(computed, Decimal())
    if (
        invoice.subtotal is not None
        and abs(invoice.subtotal - lines_total) > policy.amount_tolerance
    ):
        problems.append(
            f"the subtotal is {money(invoice.subtotal, invoice.currency)} but the lines add up "
            f"to {money(lines_total, invoice.currency)}"
        )
    expected_total = lines_total + (invoice.tax or 0) + (invoice.shipping or 0)
    if invoice.total is not None:
        difference = invoice.total - expected_total
        if abs(difference) > policy.amount_tolerance:
            direction = "more" if difference > 0 else "less"
            problems.append(
                f"the total is {money(invoice.total, invoice.currency)}, "
                f"{money(abs(difference), invoice.currency)} {direction} than its lines, "
                f"tax and shipping ({money(expected_total, invoice.currency)})"
            )
    if not problems:
        return []
    message = "; ".join(problems)
    return [
        Finding(
            code="total_mismatch",
            severity=REJECT,
            message=f"{message[0].upper()}{message[1:]}.",
        )
    ]


def check_dates(invoice: Invoice, settings: Settings) -> list[Finding]:
    findings = []
    if invoice.due_date is None:
        stated = invoice.due_date_text.strip()
        findings.append(
            Finding(
                code="unclear_due_date",
                severity=HOLD,
                message=f'The due date "{stated}" is not a real date.'
                if stated
                else "The invoice has no due date.",
                evidence=stated,
            )
        )
    if invoice.invoice_date and invoice.invoice_date > settings.as_of:
        findings.append(
            Finding(
                code="future_invoice_date",
                severity=HOLD,
                message=f"The invoice is dated {invoice.invoice_date}, which is in the future.",
            )
        )
    terms = re.search(r"net\s*(\d+)", invoice.payment_terms, re.IGNORECASE)
    if invoice.due_date and invoice.invoice_date and terms:
        expected = invoice.invoice_date + timedelta(days=int(terms.group(1)))
        if (expected - invoice.due_date).days > settings.policy.terms_tolerance_days:
            findings.append(
                Finding(
                    code="due_date_conflicts_with_terms",
                    severity=HOLD,
                    message=f"The due date is {invoice.due_date}, but {invoice.payment_terms} "
                    f"gives {expected}.",
                )
            )
    if invoice.due_date and invoice.due_date < settings.as_of:
        findings.append(
            Finding(
                code="overdue",
                severity=INFO,
                message=f"The invoice was due on {invoice.due_date}.",
            )
        )
    return findings


def check_risk(invoice: Invoice, text: str) -> list[Finding]:
    findings = []
    signals = []
    if match := URGENCY.search(text):
        signals.append(("pressure to pay quickly", match.group()))
    if match := WIRE.search(text):
        signals.append(("a payment method that is hard to reverse", match.group()))
    if invoice.due_date is None and invoice.due_date_text.strip():
        signals.append(("a due date that is not a real date", invoice.due_date_text.strip()))
    if len(signals) >= 2:
        findings.append(
            Finding(
                code="suspected_fraud",
                severity=REJECT,
                message=f"Several fraud signals appear together: "
                f"{', '.join(label for label, _ in signals)}.",
                evidence="; ".join(quote for _, quote in signals),
            )
        )
    elif signals and signals[0][1] != invoice.due_date_text.strip():
        findings.append(
            Finding(
                code="payment_pressure",
                severity=HOLD,
                message=f"The invoice shows {signals[0][0]}.",
                evidence=signals[0][1],
            )
        )
    if match := BANK_CHANGE.search(text):
        findings.append(
            Finding(
                code="bank_details_changed",
                severity=HOLD,
                message="The invoice announces new bank details. "
                "Confirm them with the vendor by phone.",
                evidence=match.group(),
            )
        )
    if match := INSTRUCTIONS_TO_AI.search(text):
        findings.append(
            Finding(
                code="hidden_instructions",
                severity=HOLD,
                message="The document contains text that tries to instruct the reviewer or an AI.",
                evidence=match.group(),
            )
        )
    if invoice.former_vendor_name:
        findings.append(
            Finding(
                code="vendor_renamed",
                severity=HOLD,
                message=f'{invoice.vendor} gives a former name, "{invoice.former_vendor_name}". '
                "Confirm the change before paying.",
                evidence=invoice.former_vendor_name,
            )
        )
    return findings


def check_history(invoice: Invoice, db: Database, run_id: str = "") -> list[Finding]:
    """Look for duplicates, revisions and near-copies from the same vendor."""
    vendor, number = vendor_key(invoice.vendor), invoice_number(invoice.invoice_number)
    if not vendor or not number:
        return []

    paid = db.payments_for(vendor, number)
    others = [run for run in db.runs_for_vendor(vendor) if run["run_id"] != run_id]
    same_number = [run for run in others if run["invoice_number"] == number]

    def same_revision(run: dict) -> bool:
        return (run["result"].invoice.revision or "") == invoice.revision

    if any(payment["revision"] == invoice.revision for payment in paid):
        return [
            Finding(
                code="duplicate",
                severity=REJECT,
                message=f"{number} from {invoice.vendor} already has a payment. "
                "It will not be paid twice.",
            )
        ]
    waiting = [r for r in same_number if r["status"] in {"held", "resolving", "payment_failed"}]
    if any(same_revision(run) for run in waiting):
        return [
            Finding(
                code="duplicate",
                severity=REJECT,
                message=f"{number} from {invoice.vendor} is already waiting for review.",
            )
        ]
    if invoice.revision or paid:
        already = sum((payment["amount"] for payment in paid), Decimal())
        if invoice.currency == "USD" and paid and (invoice.total or 0) <= already:
            return [
                Finding(
                    code="duplicate",
                    severity=REJECT,
                    message=f"{money(already)} was already paid on {number}, "
                    "which covers this version.",
                )
            ]
        detail = (
            f"{money(already)} was already paid, so {money((invoice.total or 0) - already)} is due"
            if paid
            else "no earlier version has been paid"
        )
        return [
            Finding(
                code="revised_invoice",
                severity=HOLD,
                message=f"This is a revised version of {number}; {detail}.",
            )
        ]

    for run in others:
        earlier = run["result"].invoice
        if (
            run["invoice_number"] != number
            and run["status"] in {"paid", "held"}
            and earlier.total == invoice.total
            and earlier.invoice_date == invoice.invoice_date
        ):
            return [
                Finding(
                    code="possible_duplicate",
                    severity=HOLD,
                    message=f"{run['invoice_number']} from the same vendor has the same date "
                    "and total.",
                )
            ]
    return []


def check_review_level(invoice: Invoice, policy: Policy) -> list[Finding]:
    if not needs_deep_review(invoice, policy):
        return []
    if invoice.total > policy.review_threshold:
        message = f"The total is above the {money(policy.review_threshold)} review line."
    else:
        gap = policy.review_threshold - invoice.total
        message = f"The total is only {money(gap)} under the {money(policy.review_threshold)} line."
    return [Finding(code="deep_review", severity=INFO, message=message)]
