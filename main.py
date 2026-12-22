"""Process invoices from the command line.

python main.py --invoice_path=data/invoices/invoice_1001.txt
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from acme_invoices.config import Settings
from acme_invoices.context import log_to_file
from acme_invoices.models import ProcessResult
from acme_invoices.normalize import invoice_number, money
from acme_invoices.readers import SUPPORTED, DocumentError
from acme_invoices.service import InvoiceService

STATUS_LABEL = {
    "paid": "PAID",
    "held": "HELD FOR A PERSON",
    "rejected": "REJECTED",
    "payment_failed": "PAYMENT FAILED",
}


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Process vendor invoices for Acme Corp.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--invoice_path", "--invoice-path", type=Path, help="one invoice file")
    source.add_argument("--batch", type=Path, metavar="FOLDER", help="every invoice in a folder")
    parser.add_argument(
        "--mode",
        choices=["auto", "grok", "offline"],
        help="auto uses Grok when XAI_API_KEY is set (default)",
    )
    parser.add_argument("--as-of", type=date.fromisoformat, help="treat this date as today")
    parser.add_argument("--db", type=Path, help="database file (default: inventory.db)")
    parser.add_argument(
        "--reset", action="store_true", help="forget earlier runs and payments before starting"
    )
    parser.add_argument("--json", action="store_true", help="print results as JSON on stdout")
    return parser.parse_args(argv)


def show(result: ProcessResult) -> None:
    invoice = result.invoice
    print(f"\n{STATUS_LABEL[result.status]}  {result.source_file}")
    print(f"  Invoice   {invoice_number(invoice.invoice_number) or 'no number'}", end="")
    print(f" from {invoice.vendor or 'an unnamed vendor'}")
    print(f"  Total     {money(invoice.total, invoice.currency)}", end="")
    print(f" (paid {money(result.amount_payable)})" if result.amount_payable else "")
    print(f"  Reason    {result.decision.reason}")
    for finding in result.findings:
        print(f"  {finding.severity.value.upper():<8}  {finding.message}")
    for warning in result.warnings:
        print(f"  WARNING   {warning}")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = Settings.from_env(mode=args.mode, as_of=args.as_of, db_path=args.db)
    try:
        service = InvoiceService(settings)
        if args.reset:
            service.db.reset()
        mode = service.mode
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    log_to_file(settings.log_path)
    print(f"Mode: {mode}. Treating {settings.as_of} as today.", file=sys.stderr)

    def log_step(agent: str, message: str, data: dict) -> None:
        print(f"  [{agent}] {message}", file=sys.stderr)

    paths = [args.invoice_path]
    if args.batch:
        paths = sorted(p for p in args.batch.glob("*") if p.suffix.lower() in SUPPORTED)
        if not paths:
            print(f"Error: no invoices found in {args.batch}", file=sys.stderr)
            return 2

    results, failed = [], False
    for path in paths:
        try:
            result = service.process(path, listener=log_step)
        except DocumentError as error:
            print(f"Error: {error}", file=sys.stderr)
            failed = True
            continue
        results.append(result)
        if not args.json:
            show(result)

    if args.json:
        payload = [result.model_dump(mode="json") for result in results]
        print(json.dumps(payload if args.batch else payload[0] if payload else None, indent=2))
    elif args.batch:
        counts = {label: sum(r.status == s for r in results) for s, label in STATUS_LABEL.items()}
        print("\n" + ", ".join(f"{n} {label.lower()}" for label, n in counts.items() if n))
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
