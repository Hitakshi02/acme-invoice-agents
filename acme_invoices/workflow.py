"""The agent graph. Loops are edges here, so they are visible and bounded.

extract → check → validate → draft → critique → decide → pay → END
   ↑________|                  ↑________|         └────→ END
"""

import operator
from decimal import Decimal
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from .agents import approval, ingestion, validation
from .context import RunContext
from .models import Critique, Decision, Finding, Invoice, Outcome
from .normalize import money
from .payment import PaymentBlocked, PaymentFailed, pay
from .readers import Document


class State(TypedDict, total=False):
    document: Document
    invoice: Invoice
    attempt: int
    problems: list[str]
    findings: Annotated[list[Finding], operator.add]
    decision: Decision
    critiques: Annotated[list[Critique], operator.add]
    status: str
    amount: Decimal | None


def _extract(state: State, runtime: Runtime[RunContext]) -> dict:
    attempt = state.get("attempt", 0) + 1
    problems = state.get("problems", [])
    invoice = ingestion.extract(state["document"], runtime.context, attempt, problems)
    return {"invoice": invoice, "attempt": attempt}


def _check(state: State, runtime: Runtime[RunContext]) -> dict:
    problems, findings = ingestion.check(
        state["invoice"], state["document"], runtime.context, state["attempt"]
    )
    return {"problems": problems, "findings": findings}


def _validate(state: State, runtime: Runtime[RunContext]) -> dict:
    return {"findings": validation.validate(state["invoice"], state["document"], runtime.context)}


def _draft(state: State, runtime: Runtime[RunContext]) -> dict:
    critiques = state.get("critiques", [])
    decision = approval.draft(
        state["invoice"],
        state["findings"],
        runtime.context,
        previous=state.get("decision"),
        critique=critiques[-1] if critiques else None,
    )
    return {"decision": decision}


def _critique(state: State, runtime: Runtime[RunContext]) -> dict:
    result = approval.critique(
        state["invoice"], state["findings"], state["decision"], runtime.context
    )
    return {"critiques": [result]}


def _decide(state: State, runtime: Runtime[RunContext]) -> dict:
    decision = approval.finalize(
        state["invoice"], state["findings"], state["decision"], state["critiques"], runtime.context
    )
    status = {Outcome.HOLD: "held", Outcome.REJECT: "rejected"}.get(decision.outcome, "approved")
    return {"decision": decision, "status": status}


def _pay(state: State, runtime: Runtime[RunContext]) -> dict:
    ctx = runtime.context
    try:
        amount = pay(
            state["invoice"],
            state["document"].text,
            ctx.run_id,
            ctx.db,
            ctx.settings,
            pay_fn=ctx.pay_fn,
        )
    except PaymentBlocked as error:
        ctx.emit("Payment", "Blocked before any money moved", reason=str(error))
        decision = Decision(outcome=Outcome.HOLD, reason=str(error), decided_by="rules")
        return {"decision": decision, "status": "held"}
    except PaymentFailed as error:
        ctx.emit("Payment", "The payment call failed", reason=str(error))
        ctx.warnings.append(f"{error} Check with the bank before trying again.")
        return {"status": "payment_failed"}
    ctx.emit("Payment", f"Paid {money(amount)}", vendor=state["invoice"].vendor)
    return {"status": "paid", "amount": amount}


def _after_critique(state: State, runtime: Runtime[RunContext]) -> str:
    limit = runtime.context.settings.policy.max_critique_rounds
    if state["critiques"][-1].accepted or len(state["critiques"]) > limit:
        return "decide"
    return "draft"


def build_workflow():
    graph = StateGraph(State, context_schema=RunContext)
    for name, node in {
        "extract": _extract,
        "check": _check,
        "validate": _validate,
        "draft": _draft,
        "critique": _critique,
        "decide": _decide,
        "pay": _pay,
    }.items():
        graph.add_node(name, node)
    graph.add_edge(START, "extract")
    graph.add_edge("extract", "check")
    graph.add_conditional_edges(
        "check", lambda s: "extract" if s["problems"] else "validate", ["extract", "validate"]
    )
    graph.add_edge("validate", "draft")
    graph.add_edge("draft", "critique")
    graph.add_conditional_edges("critique", _after_critique, ["draft", "decide"])
    graph.add_conditional_edges(
        "decide", lambda s: "pay" if s["status"] == "approved" else END, ["pay", END]
    )
    graph.add_edge("pay", END)
    return graph.compile()
