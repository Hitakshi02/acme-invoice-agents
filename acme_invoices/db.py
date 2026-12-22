"""SQLite storage: inventory, invoice runs, payments and the audit trail."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from .models import ProcessResult
from .normalize import item_key

# The first two columns match the brief's seed data. Prices are the ones used
# consistently across the sample invoices.
INVENTORY_SEED = [
    ("WidgetA", 15, "250.00"),
    ("WidgetB", 10, "500.00"),
    ("GadgetX", 5, "750.00"),
    ("FakeItem", 0, None),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS inventory (
    item TEXT PRIMARY KEY, stock INTEGER NOT NULL, unit_price TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    source_file TEXT NOT NULL,
    document_text TEXT NOT NULL,
    invoice_number TEXT NOT NULL,
    vendor_key TEXT NOT NULL,
    status TEXT NOT NULL,
    result TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_invoice ON runs (vendor_key, invoice_number);
CREATE TABLE IF NOT EXISTS payments (
    vendor_key TEXT NOT NULL,
    invoice_number TEXT NOT NULL,
    revision TEXT NOT NULL,
    run_id TEXT NOT NULL,
    amount TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (vendor_key, invoice_number, revision)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    agent TEXT NOT NULL,
    message TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_run ON events (run_id);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            conn.executemany("INSERT OR IGNORE INTO inventory VALUES (?, ?, ?)", INVENTORY_SEED)

    def reset(self) -> None:
        """Forget runs, payments and events. Inventory stays."""
        with self.connect() as conn:
            for table in ("runs", "payments", "events"):
                conn.execute(f"DELETE FROM {table}")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # Inventory

    def find_item(self, name: str) -> dict | None:
        with self.connect() as conn:
            for row in conn.execute("SELECT * FROM inventory"):
                if item_key(row["item"]) == item_key(name):
                    price = row["unit_price"]
                    return {
                        "item": row["item"],
                        "stock": row["stock"],
                        "unit_price": Decimal(price) if price else None,
                    }
        return None

    # Runs

    def save_run(self, result: ProcessResult, document_text: str, number: str, vendor: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    result.run_id,
                    now(),
                    result.source_file,
                    document_text,
                    number,
                    vendor,
                    result.status,
                    result.model_dump_json(),
                ),
            )

    def update_run(self, result: ProcessResult) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, result = ? WHERE run_id = ?",
                (result.status, result.model_dump_json(), result.run_id),
            )

    def claim_held_run(self, run_id: str) -> bool:
        """Take a held invoice for resolution. Only one caller can win."""
        with self.connect() as conn:
            cursor = conn.execute(
                "UPDATE runs SET status = 'resolving' WHERE run_id = ? AND status = 'held'",
                (run_id,),
            )
            return cursor.rowcount == 1

    def list_runs(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY created_at DESC, rowid DESC")
            return [self._run(row) for row in rows]

    def get_run(self, run_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return self._run(row) if row else None

    def runs_for_vendor(self, vendor: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE vendor_key = ? ORDER BY created_at DESC, rowid DESC",
                (vendor,),
            )
            return [self._run(row) for row in rows]

    @staticmethod
    def _run(row: sqlite3.Row) -> dict:
        run = dict(row)
        run["result"] = ProcessResult.model_validate_json(run["result"])
        return run

    # Payments

    def reserve_payment(
        self, vendor: str, number: str, revision: str, run_id: str, amount: Decimal
    ) -> bool:
        """Claim the right to pay before paying. The primary key blocks a second claim."""
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO payments VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                (vendor, number, revision, run_id, str(amount), now()),
            )
            return cursor.rowcount == 1

    def finish_payment(self, vendor: str, number: str, revision: str, status: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE payments SET status = ? "
                "WHERE vendor_key = ? AND invoice_number = ? AND revision = ?",
                (status, vendor, number, revision),
            )

    def payments_for(self, vendor: str, number: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM payments WHERE vendor_key = ? AND invoice_number = ?",
                (vendor, number),
            )
            return [dict(row) | {"amount": Decimal(row["amount"])} for row in rows]

    # Audit trail

    def add_event(self, run_id: str, agent: str, message: str, data: dict) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO events (run_id, created_at, agent, message, data) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, now(), agent, message, json.dumps(data, default=str)),
            )

    def events_for(self, run_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM events WHERE run_id = ? ORDER BY id", (run_id,))
            return [dict(row) | {"data": json.loads(row["data"])} for row in rows]
