"""Review app for the accounts team. Run with: streamlit run app.py"""

import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

import streamlit as st

from acme_invoices.config import ROOT, Settings
from acme_invoices.context import log_to_file
from acme_invoices.models import Outcome, ProcessResult
from acme_invoices.normalize import invoice_number, money
from acme_invoices.payment import amount_payable
from acme_invoices.readers import SUPPORTED, DocumentError
from acme_invoices.service import InvoiceService, ResolutionError

SAMPLES = ROOT / "data" / "invoices"
STATUS = {
    "held": ("Needs you", "orange", ":material/front_hand:"),
    "resolving": ("Being resolved", "orange", ":material/hourglass_top:"),
    "payment_failed": ("Payment problem", "red", ":material/error:"),
    "paid": ("Paid", "green", ":material/check_circle:"),
    "rejected": ("Rejected", "red", ":material/block:"),
}
SEVERITY = {
    "reject": (":material/block:", "Blocks payment"),
    "hold": (":material/front_hand:", "Needs a person"),
    "info": (":material/info:", "Good to know"),
}


def main() -> None:
    st.set_page_config("Acme invoices", ":material/receipt_long:", layout="wide")
    settings = Settings.from_env()
    log_to_file(settings.log_path)
    service = InvoiceService(settings)
    sidebar(service)

    if message := st.session_state.pop("flash", None):
        st.toast(message)
    runs = service.db.list_runs()
    selected = st.session_state.get("selected")
    run = service.db.get_run(selected) if selected else None
    if run:
        show_invoice(service, run)
    else:
        show_inbox(service, runs)


def sidebar(service: InvoiceService) -> None:
    with st.sidebar:
        st.title("Acme invoices")
        if service.mode == "grok":
            st.success(f"Grok is on ({service.settings.model})", icon=":material/smart_toy:")
        else:
            st.info(
                "Offline mode. Fixed rules decide, and no AI model is used.",
                icon=":material/cloud_off:",
            )
        st.subheader("Add invoices")
        uploads = st.file_uploader(
            "Drop files here",
            type=[suffix.lstrip(".") for suffix in sorted(SUPPORTED)],
            accept_multiple_files=True,
        )
        if st.button("Process files", type="primary", disabled=not uploads, width="stretch"):
            with tempfile.TemporaryDirectory() as folder:
                paths = []
                for upload in uploads:
                    path = Path(folder) / Path(upload.name).name
                    path.write_bytes(upload.getvalue())
                    paths.append(path)
                process(service, paths)
        if st.button("Process the 20 samples", width="stretch"):
            process(service, sorted(p for p in SAMPLES.iterdir() if p.suffix in SUPPORTED))
        st.caption(f"{service.settings.as_of:%d %B %Y} is treated as today, to match the samples.")
        with st.popover("Start over", width="stretch"):
            st.write("This clears every processed invoice, payment record and log entry here.")
            if st.button("Clear everything"):
                service.db.reset()
                st.session_state.pop("selected", None)
                st.rerun()


def process(service: InvoiceService, paths: list[Path]) -> None:
    errors = []
    with st.status("Processing invoices…", expanded=True) as status:
        line = st.empty()
        for index, path in enumerate(paths, start=1):

            def report(agent: str, message: str, data: dict, index=index, path=path) -> None:
                line.write(f"{index} of {len(paths)} · **{path.name}** · {agent}: {message}")

            try:
                service.process(path, listener=report)
            except DocumentError as error:
                errors.append(str(error))
        status.update(label="Done", state="error" if errors else "complete")
    for error in errors:
        st.error(error)
    if not errors:
        st.session_state["flash"] = f"Processed {len(paths)} file{'s' * (len(paths) > 1)}"
        st.session_state.pop("selected", None)
        st.rerun()


# Inbox


def show_inbox(service: InvoiceService, runs: list[dict]) -> None:
    st.header("Invoices")
    if not runs:
        st.write("Nothing has been processed yet.")
        st.write("Drop a file in the sidebar, or process the 20 samples to see how it works.")
        return

    waiting = [r for r in runs if r["status"] in {"held", "resolving", "payment_failed"}]
    paid = [r for r in runs if r["status"] == "paid"]
    rejected = [r for r in runs if r["status"] == "rejected"]
    duplicates = [r for r in rejected if is_duplicate(r["result"])]
    metrics = st.columns(4)
    metrics[0].metric("Waiting for you", len(waiting))
    metrics[1].metric(
        "Paid", len(paid), money(total_paid(paid)), delta_color="off", delta_arrow="off"
    )
    metrics[2].metric(
        "Rejected",
        len(rejected),
        f"{len(duplicates)} duplicate copies",
        delta_color="off",
        delta_arrow="off",
    )
    seconds = sum(r["result"].duration_ms for r in runs) / len(runs) / 1000
    metrics[3].metric(
        "Average time per file", f"{seconds:.1f} s" if seconds >= 0.1 else "under 0.1 s"
    )

    views = {
        f"Needs you ({len(waiting)})": waiting,
        f"Paid ({len(paid)})": paid,
        f"Rejected ({len(rejected)})": rejected,
        f"All ({len(runs)})": runs,
    }
    for tab, (view, group) in zip(st.tabs(list(views)), views.items(), strict=True):
        with tab:
            if not group:
                st.write("Nothing here.")
            for run in group:
                inbox_row(run, key=f"{view.split()[0]}-{run['run_id']}")


def inbox_row(run: dict, key: str) -> None:
    result: ProcessResult = run["result"]
    invoice = result.invoice
    label, color, icon = STATUS[run["status"]]
    with st.container(border=True):
        details, amount, action = st.columns([6, 2, 1.4], vertical_alignment="center")
        with details:
            badge = "Duplicate" if is_duplicate(result) else label
            st.markdown(
                f"**{escape(invoice.vendor or 'Unnamed vendor')}** · "
                f"{escape(invoice_number(invoice.invoice_number) or 'no number')} "
                f":{color}-badge[{icon} {badge}]"
            )
            st.caption(escape(shorten(result.decision.reason)))
        amount.markdown(f"**{escape(money(invoice.total, invoice.currency))}**")
        if action.button("Review" if run["status"] == "held" else "Open", key=key, width="stretch"):
            st.session_state["selected"] = run["run_id"]
            st.rerun()


# One invoice


def show_invoice(service: InvoiceService, run: dict) -> None:
    result: ProcessResult = run["result"]
    invoice = result.invoice
    label, color, icon = STATUS[run["status"]]
    if st.button("All invoices", icon=":material/arrow_back:"):
        st.session_state.pop("selected")
        st.rerun()

    st.header(escape(invoice.vendor or "Unnamed vendor"))
    st.markdown(
        f":{color}-badge[{icon} {label}] "
        f"{escape(invoice_number(invoice.invoice_number) or 'no number')} · "
        f"{escape(money(invoice.total, invoice.currency))} · "
        f"due {invoice.due_date or escape(invoice.due_date_text) or 'not stated'}"
    )
    for warning in result.warnings:
        st.warning(escape(warning))

    left, right = st.columns([3, 2], gap="large")
    with left:
        st.subheader("Why")
        blocking = [
            f.message for f in result.findings if f.severity.floor == result.decision.outcome
        ]
        if result.decision.outcome is Outcome.APPROVE or result.decision.reason != " ".join(
            blocking
        ):
            st.write(escape(result.decision.reason))
        st.caption(decided_by(result))
        if result.amount_payable is not None:
            st.write(f"Paid: **{escape(money(result.amount_payable))}**")
        for level in ("reject", "hold", "info"):
            show_findings(result, level)
    with right:
        if run["status"] == "held":
            resolve_form(service, run)
        if result.vendor_message:
            st.subheader("Reply to the vendor")
            st.caption("A draft for you to copy. Nothing has been sent.")
            st.code(result.vendor_message, language=None, wrap_lines=True)

    lines, document, history = st.tabs(["Line items", "Original document", "What happened"])
    with lines:
        show_lines(result)
    with document:
        st.code(run["document_text"] or "No text could be read.", language=None)
    with history:
        for event in service.db.events_for(run["run_id"]):
            time = event["created_at"][11:19]
            st.markdown(f"`{time}` **{event['agent']}** {escape(event['message'])}")
            detail = event["data"].get("reason") or event["data"].get("comments")
            if detail:
                st.caption(escape(str(detail)))


def show_findings(result: ProcessResult, level: str) -> None:
    findings = [f for f in result.findings if f.severity.value == level]
    if not findings:
        return
    icon, title = SEVERITY[level]
    st.markdown(f"**{icon} {title}**")
    for finding in findings:
        source = " (raised by Grok)" if finding.source == "model" else ""
        st.markdown(f"- {escape(finding.message)}{source}")
        if finding.evidence:
            st.caption(f"In the document: {escape(finding.evidence)}")


def show_lines(result: ProcessResult) -> None:
    invoice = result.invoice
    rows = [
        {
            "Item": line.item,
            "Quantity": f"{line.quantity:f}",
            "Unit price": money(line.unit_price, invoice.currency),
            "Amount": money(line.computed_amount, invoice.currency),
            "Note": line.note,
        }
        for line in invoice.line_items
    ]
    if rows:
        st.dataframe(rows, hide_index=True, width="stretch")
    else:
        st.write("No line items were found.")
    summary = {
        "Subtotal": invoice.subtotal,
        "Tax": invoice.tax,
        "Shipping": invoice.shipping,
        "Total": invoice.total,
    }
    parts = [f"{k}: {money(v, invoice.currency)}" for k, v in summary.items() if v is not None]
    st.write(escape(" · ".join(parts)))


def resolve_form(service: InvoiceService, run: dict) -> None:
    result: ProcessResult = run["result"]
    st.subheader("Your decision")
    if result.invoice.currency == "USD" and result.invoice.total is not None:
        due = amount_payable(result.invoice, service.db)
        st.write(f"Approving pays **{escape(money(due))}**.")
    with st.form("resolve"):
        rate_text = ""
        if result.invoice.currency != "USD":
            rate_text = st.text_input(f"US dollars per 1 {result.invoice.currency}")
        person = st.text_input("Your name", value=st.session_state.get("person", ""))
        note = st.text_area("Reason", placeholder="What did you check?")
        buttons = st.columns(2)
        approve = buttons[0].form_submit_button("Approve and pay", type="primary", width="stretch")
        reject = buttons[1].form_submit_button("Reject", width="stretch")
    if not (approve or reject):
        return
    st.session_state["person"] = person
    try:
        rate = Decimal(rate_text) if rate_text.strip() else None
        updated = service.resolve(run["run_id"], approve, person, note, rate)
    except InvalidOperation:
        st.error("Enter the exchange rate as a number, such as 1.08.")
        return
    except ResolutionError as error:
        st.error(escape(str(error)))
        return
    st.session_state["flash"] = (
        f"Paid {money(updated.amount_payable)}" if updated.status == "paid" else "Decision saved"
    )
    st.rerun()


# Helpers


def is_duplicate(result: ProcessResult) -> bool:
    return any(finding.code == "duplicate" for finding in result.findings)


def total_paid(runs: list[dict]) -> Decimal:
    return sum((run["result"].amount_payable or Decimal() for run in runs), Decimal())


def decided_by(result: ProcessResult) -> str:
    who = {"rules": "fixed rules", "model": "the Grok approval agent and its reviewer"}
    return f"Decided by {who.get(result.decision.decided_by, escape(result.decision.decided_by))}"


def shorten(text: str, limit: int = 160) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def escape(text: str) -> str:
    """Invoice text is untrusted, so show it literally instead of as Markdown."""
    for character in "\\`*_{}[]()<>#+-!|$:~":
        text = text.replace(character, f"\\{character}")
    return text


main()
