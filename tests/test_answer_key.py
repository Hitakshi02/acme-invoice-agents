"""Every sample and extra invoice reaches the agreed outcome for the agreed reasons."""

import json
from collections import Counter
from decimal import Decimal

import pytest

from evaluate import cases

from .conftest import SAMPLES


@pytest.mark.parametrize(("path", "expected"), list(cases()), ids=lambda v: getattr(v, "name", ""))
def test_outcome_and_findings(service, path, expected):
    result = service.process(path)
    assert result.status == expected["status"]
    assert {finding.code for finding in result.findings} == set(expected["codes"])


def test_answer_key_covers_every_sample():
    key = json.loads((SAMPLES.parent / "answer_key.json").read_text())
    assert set(key) == {path.name for path in SAMPLES.iterdir()}


def test_whole_folder_pays_each_invoice_once(service, bank):
    results = [service.process(path) for path in sorted(SAMPLES.iterdir())]
    assert Counter(r.status for r in results) == {"paid": 6, "held": 3, "rejected": 11}
    assert sum(amount for _, amount in bank.payments) == Decimal("26325.00")
    duplicates = [r.source_file for r in results if "duplicate" in {f.code for f in r.findings}]
    assert duplicates == ["invoice_1011.txt", "invoice_1012.txt"]
