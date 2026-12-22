import json
from pathlib import Path

import pytest

from acme_invoices.config import ROOT, Settings
from acme_invoices.llm import ModelError, Usage
from acme_invoices.service import InvoiceService

SAMPLES = ROOT / "data" / "invoices"
EXTRAS = ROOT / "data" / "extra_invoices"


class Bank:
    """Records payments instead of printing them."""

    def __init__(self):
        self.payments = []
        self.response = {"status": "success"}
        self.error = None

    def __call__(self, vendor, amount):
        if self.error:
            raise self.error
        self.payments.append((vendor, amount))
        return self.response


class ScriptedModel:
    """Stands in for Grok. Each schema has a list of answers, used in order."""

    def __init__(self, **answers):
        self.answers = {name: list(values) for name, values in answers.items()}
        self.requests = []
        self.usage = Usage()

    def ask(self, instructions, content, schema, tools=None, effort="low", on_tool=None):
        self.requests.append((schema.__name__, content, effort))
        self.usage.calls += 1
        queue = self.answers.get(schema.__name__, [])
        if not queue:
            raise ModelError(f"no scripted answer for {schema.__name__}")
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return schema.model_validate(answer)

    def asked(self, schema_name):
        return [request for request in self.requests if request[0] == schema_name]


@pytest.fixture
def bank():
    return Bank()


@pytest.fixture
def make_service(tmp_path, bank):
    def make(model=None):
        settings = Settings(
            db_path=tmp_path / "test.db",
            mode="grok" if model else "offline",
            api_key="test" if model else "",
        )
        return InvoiceService(settings, model_factory=lambda _: model, pay_fn=bank)

    return make


@pytest.fixture
def service(make_service):
    return make_service()


@pytest.fixture
def invoice_file(tmp_path):
    """Write a small JSON invoice, with any field replaced."""

    def write(name="invoice.json", **changes) -> Path:
        data = {
            "invoice_number": "INV-1",
            "vendor": "Test Vendor",
            "date": "2026-01-20",
            "due_date": "2026-02-19",
            "line_items": [{"item": "WidgetA", "quantity": 2, "unit_price": 250}],
            "total": 500,
            "payment_terms": "Net 30",
        } | changes
        path = tmp_path / name
        path.write_text(json.dumps(data))
        return path

    return write
