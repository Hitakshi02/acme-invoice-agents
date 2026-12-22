"""Compare the system's decisions with the answer keys.

Each file runs against a fresh database, so results do not depend on order.
Use this after changing a rule, a prompt or the model.
"""

import argparse
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from acme_invoices.config import ROOT, Settings
from acme_invoices.service import InvoiceService

FOLDERS = (ROOT / "data" / "invoices", ROOT / "data" / "extra_invoices")
KEYS = (ROOT / "data" / "answer_key.json", ROOT / "data" / "extra_invoices" / "answer_key.json")


def cases():
    for folder, key in zip(FOLDERS, KEYS, strict=True):
        for name, expected in json.loads(key.read_text()).items():
            yield folder / name, expected


def run_case(path: Path, mode: str | None):
    with tempfile.TemporaryDirectory() as folder:
        settings = Settings.from_env(mode=mode, db_path=Path(folder) / "eval.db")
        service = InvoiceService(settings)
        return service.process(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["auto", "grok", "offline"])
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--only", nargs="+", default=[""], help="run files whose name has this text"
    )
    args = parser.parse_args()

    all_cases = [case for case in cases() if any(text in case[0].name for text in args.only)]
    if not all_cases:
        parser.error("no file matches --only")
    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(lambda case: run_case(case[0], args.mode), all_cases))

    wrong = wrongly_paid = 0
    print(f"{'File':<34}{'Mode':<21}{'Expected':<10}{'Actual':<10}")
    for (path, expected), result in zip(all_cases, results, strict=True):
        status = expected["status"]
        if result.mode == "grok":
            status = expected.get("grok_status", status)
        ok = result.status == status
        wrong += not ok
        wrongly_paid += result.status == "paid" and not ok
        mark = "" if ok else "  <-- differs"
        print(f"{path.name:<34}{result.mode:<21}{status:<10}{result.status:<10}{mark}")
        if not ok:
            print(f"    {result.decision.reason}")
        for warning in result.warnings:
            print(f"    {warning}")
    calls = sum(result.model_calls for result in results)
    tokens = sum(result.tokens for result in results)
    seconds = sorted(result.duration_ms / 1000 for result in results)
    print(
        f"\nTime per file: median {seconds[len(seconds) // 2]:.0f} s, longest {seconds[-1]:.0f} s"
    )
    print(
        f"{len(results) - wrong} of {len(results)} correct, {wrongly_paid} wrongly paid, "
        f"{calls} model calls, {tokens:,} tokens"
    )
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
