"""The review app, driven without a browser."""

import pytest
from streamlit.testing.v1 import AppTest

from acme_invoices.config import ROOT


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ACME_DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("ACME_MODE", "offline")
    monkeypatch.setenv("ACME_LOG_PATH", str(tmp_path / "events.jsonl"))
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()


def click(app, label):
    next(button for button in app.button if button.label == label).click()
    return app.run()


def test_held_invoice_can_be_approved_in_the_app(app):
    assert not app.exception
    app = click(app, "Process the 20 samples")
    assert [metric.value for metric in app.metric[:3]] == ["3", "6", "11"]

    app = click(app, "Review")
    assert not app.exception
    app = click(app, "Reject")
    assert "Enter your name" in app.error[0].value

    fields = {field.label: field for field in app.text_input}
    fields["Your name"].input("Dana")
    app.text_area[0].input("Checked with the vendor")
    for label, field in fields.items():
        if label.startswith("US dollars"):
            field.input("1.1")
    app = click(app, "Approve and pay")
    assert not app.exception and not app.error
    app = click(app, "All invoices")
    assert [metric.value for metric in app.metric[:3]] == ["2", "7", "11"]
