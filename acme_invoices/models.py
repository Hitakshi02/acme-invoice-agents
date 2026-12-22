"""Data passed between agents."""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field


class Outcome(StrEnum):
    APPROVE = "approve"
    HOLD = "hold"
    REJECT = "reject"

    @property
    def strictness(self) -> int:
        return ["approve", "hold", "reject"].index(self.value)


class Severity(StrEnum):
    INFO = "info"
    HOLD = "hold"
    REJECT = "reject"

    @property
    def floor(self) -> Outcome:
        """The most lenient outcome allowed while this finding stands."""
        return {
            Severity.INFO: Outcome.APPROVE,
            Severity.HOLD: Outcome.HOLD,
            Severity.REJECT: Outcome.REJECT,
        }[self]


class LineItem(BaseModel):
    item: str
    quantity: Decimal
    unit_price: Decimal | None = None
    amount: Decimal | None = None
    note: str = ""

    @property
    def computed_amount(self) -> Decimal | None:
        return None if self.unit_price is None else self.quantity * self.unit_price


class Invoice(BaseModel):
    invoice_number: str = ""
    revision: str = ""
    vendor: str = ""
    former_vendor_name: str = ""
    invoice_date: date | None = None
    due_date: date | None = None
    due_date_text: str = ""
    line_items: list[LineItem] = Field(default_factory=list)
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    shipping: Decimal | None = None
    total: Decimal | None = None
    currency: str = "USD"
    payment_terms: str = ""
    notes: str = ""
    corrections: list[str] = Field(default_factory=list)


class Finding(BaseModel):
    code: str
    severity: Severity
    message: str
    evidence: str = ""
    source: str = "rules"  # rules | model


class Decision(BaseModel):
    outcome: Outcome
    reason: str
    decided_by: str  # rules | model | the name of a person


class Critique(BaseModel):
    accepted: bool
    comments: str
    reviewed_by: str = "rules"


class ProcessResult(BaseModel):
    run_id: str
    source_file: str
    mode: str
    invoice: Invoice | None = None
    findings: list[Finding] = Field(default_factory=list)
    decision: Decision
    critiques: list[Critique] = Field(default_factory=list)
    status: str  # paid | held | rejected | payment_failed
    amount_payable: Decimal | None = None
    vendor_message: str = ""
    warnings: list[str] = Field(default_factory=list)
    duration_ms: int = 0
    model_calls: int = 0
    tokens: int = 0
