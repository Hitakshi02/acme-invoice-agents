"""Entry points used by the command line and the review app."""

import time
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from .config import Settings
from .context import EventListener, RunContext
from .db import Database
from .llm import GrokModel, Model
from .models import Decision, Finding, Outcome, ProcessResult
from .normalize import invoice_number, money, vendor_key
from .payment import PaymentBlocked, PaymentFailed, mock_payment, pay
from .readers import read_document
from .workflow import build_workflow

# Never tell a suspected fraudster which check caught them, and a duplicate or an
# unclear file needs no correction from the vendor.
NO_VENDOR_REPLY = {"suspected_fraud", "duplicate", "hidden_instructions", "unreadable"}


class ResolutionError(Exception):
    """A held invoice could not be resolved as asked."""


class InvoiceService:
    def __init__(
        self,
        settings: Settings,
        model_factory: Callable[[Settings], Model] = GrokModel,
        pay_fn: Callable = mock_payment,
    ):
        self.settings = settings
        self.db = Database(settings.db_path)
        self._model_factory = model_factory
        self._pay_fn = pay_fn
        self._workflow = build_workflow()

    @property
    def mode(self) -> str:
        return "grok" if self.settings.use_model else "offline"

    def process(self, path: Path, listener: EventListener | None = None) -> ProcessResult:
        started = time.perf_counter()
        document = read_document(path, self.settings.policy.max_file_bytes)
        model = self._model_factory(self.settings) if self.settings.use_model else None
        ctx = RunContext(
            run_id=uuid.uuid4().hex[:12],
            settings=self.settings,
            db=self.db,
            model=model,
            pay_fn=self._pay_fn,
            listener=listener,
        )
        ctx.emit("Ingestion", f"Opened {document.name}", mode=self.mode)
        state = self._workflow.invoke({"document": document}, context=ctx)
        invoice, findings, decision = state["invoice"], state["findings"], state["decision"]
        result = ProcessResult(
            run_id=ctx.run_id,
            source_file=document.name,
            mode="grok, then offline" if model and not ctx.model else self.mode,
            invoice=invoice,
            findings=findings,
            decision=decision,
            critiques=state["critiques"],
            status=state["status"],
            amount_payable=state.get("amount"),
            vendor_message=_vendor_message(invoice, findings, decision),
            warnings=ctx.warnings,
            duration_ms=round((time.perf_counter() - started) * 1000),
            model_calls=model.usage.calls if model else 0,
            tokens=model.usage.tokens if model else 0,
        )
        self.db.save_run(
            result,
            document.text,
            invoice_number(invoice.invoice_number),
            vendor_key(invoice.vendor),
        )
        return result

    def resolve(
        self,
        run_id: str,
        approve: bool,
        person: str,
        note: str,
        exchange_rate: Decimal | None = None,
    ) -> ProcessResult:
        """Record a person's decision on a held invoice, and pay it if they approved."""
        if not person.strip() or not note.strip():
            raise ResolutionError("Enter your name and a reason. Both go in the audit trail.")
        if not self.db.claim_held_run(run_id):
            raise ResolutionError("This invoice is no longer waiting for review.")
        run = self.db.get_run(run_id)
        result: ProcessResult = run["result"]
        ctx = RunContext(run_id=run_id, settings=self.settings, db=self.db)
        try:
            if approve:
                result.amount_payable = pay(
                    result.invoice,
                    run["document_text"],
                    run_id,
                    self.db,
                    self.settings,
                    approved_by_person=True,
                    rate=exchange_rate,
                    pay_fn=self._pay_fn,
                )
                result.status = "paid"
            else:
                result.status = "rejected"
        except PaymentBlocked as error:
            result.status = "held"
            self.db.update_run(result)
            raise ResolutionError(str(error)) from error
        except PaymentFailed as error:
            result.status = "payment_failed"
            result.warnings.append(f"{error} Check with the bank before trying again.")
        result.decision = Decision(
            outcome=Outcome.APPROVE if approve else Outcome.REJECT,
            reason=note.strip(),
            decided_by=person.strip(),
        )
        self.db.update_run(result)
        ctx.emit(
            "Person",
            f"{person.strip()} {'approved' if approve else 'rejected'} the invoice",
            reason=note.strip(),
            exchange_rate=exchange_rate,
        )
        if result.status == "paid":
            ctx.emit("Payment", f"Paid {money(result.amount_payable)}")
        return result


def _vendor_message(invoice, findings: list[Finding], decision: Decision) -> str:
    """A draft for a person to send. Nothing is sent from here."""
    if decision.outcome is not Outcome.REJECT or NO_VENDOR_REPLY & {f.code for f in findings}:
        return ""
    problems = "\n".join(f"- {f.message}" for f in findings if f.severity.value == "reject")
    if not problems:
        return ""
    return (
        f"Hello {invoice.vendor or 'there'},\n\n"
        f"We could not process invoice {invoice_number(invoice.invoice_number)}:\n\n{problems}\n\n"
        "Please send a corrected invoice and we will review it promptly.\n\n"
        "Accounts Payable, Acme Corp"
    )
