"""Reviewing Copilot's labels in Excel: Copilot writes and imports the list, the user fills in the decisions."""

import csv
import io

import pytest

from kbmail.cli import main
from kbmail.importers import import_eml
from kbmail.labels import CSV_FILE, load_labels, save_labels, set_label
from kbmail.records import message_index
from tests.conftest import make_eml

quiet = lambda *a, **k: None
SUBJECTS = ["Für Größe 4", "Two; three, four", '=HYPERLINK("http://x.example")', "Plain"]


@pytest.fixture
def proposed(ws, tmp_path):
    d = tmp_path / "eml"
    d.mkdir()
    for n, subject in enumerate(SUBJECTS):
        make_eml(d / f"{n}.eml", subject=subject, frm="Dan <dan@contoso.com>", to=["taro@contoso.com"], body="Hi.")
    import_eml(ws, [str(d)], log=quiet)
    labels = load_labels(ws)
    for r in message_index(ws).all():
        set_label(labels, r["id"], ["infra"], "proposed", "copilot", 0.8, "looks like it")
    save_labels(ws, labels)
    return ws


def _run(ws, *words) -> int:
    return main(["-w", str(ws.root), *words])


def _rows(ws) -> list[dict]:
    return list(csv.DictReader(io.StringIO(ws.path(CSV_FILE).read_bytes().decode("utf-8-sig"))))


def _decide(ws, decisions: list[str], encoding="utf-8-sig", delimiter=",") -> list[str]:
    """What the user does in Excel. Returns the ids in the order of the list."""
    rows = _rows(ws)
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, list(rows[0]), delimiter=delimiter)
    w.writeheader()
    for row, decision in zip(rows, decisions, strict=True):
        w.writerow({**row, "decision": decision})
    ws.path(CSV_FILE).write_bytes(buf.getvalue().encode(encoding))
    return [r["id"] for r in rows]


def _states(ws, ids) -> list[tuple]:
    return [(v["status"], *v["labels"]) for v in map(load_labels(ws).get, ids)]


@pytest.mark.parametrize("encoding, delimiter", [("utf-8-sig", ","), ("cp1252", ","), ("cp1252", ";")])
def test_decisions_come_back_however_excel_saves_them(proposed, encoding, delimiter):
    assert _run(proposed, "review", "export-csv") == 0
    ids = _decide(proposed, ["ok", "payments", "Payments; infra", ""], encoding, delimiter)
    assert _run(proposed, "review", "import-csv") == 0
    done = [("confirmed", "infra"), ("confirmed", "payments"), ("confirmed", "payments", "infra")]
    assert _states(proposed, ids) == [*done, ("proposed", "infra")]


def test_a_subject_is_never_a_formula_in_excel(proposed):
    _run(proposed, "review", "export-csv")
    subjects = {r["subject"] for r in _rows(proposed)}
    assert subjects == {"'" + s if s.startswith("=") else s for s in SUBJECTS}


def test_importing_the_list_again_changes_nothing(proposed):
    _run(proposed, "review", "export-csv")
    _decide(proposed, ["ok", "payments", "ok", "infra"])
    _run(proposed, "review", "import-csv")
    before = load_labels(proposed)
    _run(proposed, "review", "import-csv")
    assert load_labels(proposed) == before


def test_a_new_list_keeps_what_the_user_has_filled_in(proposed):
    _run(proposed, "review", "export-csv")
    ids = _decide(proposed, ["ok", "payments", "ok", ""])
    labels = load_labels(proposed)
    set_label(labels, ids[2], ["others"], "proposed", "copilot", 0.9, "labeled again")
    save_labels(proposed, labels)
    _run(proposed, "review", "export-csv")
    # The user said "ok" to `infra`, not to `others`.
    assert {r["id"]: r["decision"] for r in _rows(proposed)} == dict(zip(ids, ["ok", "payments", "", ""], strict=True))


def test_ok_confirms_only_the_label_the_user_saw(proposed, capsys):
    _run(proposed, "review", "export-csv")
    ids = _decide(proposed, ["ok", "ok", "ok", "nonsense"])
    labels = load_labels(proposed)
    set_label(labels, ids[1], ["others"], "proposed", "copilot", 0.9, "labeled again")
    save_labels(proposed, labels)
    _run(proposed, "review", "import-csv")
    assert [s[0] for s in _states(proposed, ids)] == ["confirmed", "proposed", "confirmed", "proposed"]
    out = capsys.readouterr().out
    assert f"{ids[1]}: is labeled others by now" in out and f"{ids[3]}: invalid decision 'nonsense'" in out


def test_without_a_list_there_is_nothing_to_import(proposed, capsys):
    assert _run(proposed, "review", "import-csv") == 0
    assert "kbmail review export-csv" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["export-csv", "import-csv"])
def test_a_list_that_is_open_in_excel_is_not_lost(proposed, capsys, monkeypatch, command):
    from kbmail import workspace

    _run(proposed, "review", "export-csv")
    _decide(proposed, ["ok", "ok", "ok", "ok"])
    before = proposed.path(CSV_FILE).read_bytes()

    def locked(*args):
        raise PermissionError(13, "The process cannot access the file")

    with monkeypatch.context() as m:
        m.setattr(workspace, "_WAITS", ())
        if command == "export-csv":
            m.setattr(workspace.os, "replace", locked)
        else:
            m.setattr(workspace.Path, "read_bytes", locked)
        assert _run(proposed, "review", command) == 2
    assert "another program has it open" in capsys.readouterr().err
    assert proposed.path(CSV_FILE).read_bytes() == before
