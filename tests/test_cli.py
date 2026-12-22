import json

import main

from .conftest import SAMPLES


def run(tmp_path, monkeypatch, *args):
    monkeypatch.setenv("ACME_LOG_PATH", str(tmp_path / "events.jsonl"))
    return main.main([*map(str, args), "--mode", "offline", "--db", str(tmp_path / "cli.db")])


def test_required_command(tmp_path, monkeypatch, capsys):
    assert run(tmp_path, monkeypatch, f"--invoice_path={SAMPLES / 'invoice_1001.txt'}") == 0
    assert "PAID  invoice_1001.txt" in capsys.readouterr().out


def test_json_output_is_clean(tmp_path, monkeypatch, capsys):
    run(tmp_path, monkeypatch, "--invoice_path", SAMPLES / "invoice_1002.txt", "--json")
    assert json.loads(capsys.readouterr().out)["status"] == "rejected"


def test_reset_allows_the_same_invoice_again(tmp_path, monkeypatch, capsys):
    command = ("--invoice_path", SAMPLES / "invoice_1001.txt", "--json")
    statuses = []
    for extra in ([], [], ["--reset"]):
        run(tmp_path, monkeypatch, *command, *extra)
        statuses.append(json.loads(capsys.readouterr().out)["status"])
    assert statuses == ["paid", "rejected", "paid"]


def test_problem_files_give_a_clear_error(tmp_path, monkeypatch, capsys):
    broken = tmp_path / "broken.pdf"
    broken.write_text("not a pdf")
    for path in (tmp_path / "missing.txt", tmp_path / "photo.png", broken):
        if path.suffix == ".png":
            path.touch()
        assert run(tmp_path, monkeypatch, "--invoice_path", path) == 2
        assert "Error:" in capsys.readouterr().err
