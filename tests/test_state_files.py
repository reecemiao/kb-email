"""State files are read and replaced while other programs and other kbmail commands have them open."""

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from kbmail import assist, wiki, workspace
from kbmail.cli import main
from kbmail.importers import import_eml
from kbmail.records import message_index
from kbmail.workspace import WorkspaceError

STATE = "state/labels.json"
quiet = lambda *a, **k: None


@pytest.fixture
def refused(monkeypatch):
    """Lets Windows refuse the next `n` attempts to replace or read a file; returns the attempts made."""
    waits = []
    monkeypatch.setattr(workspace.time, "sleep", waits.append)

    def refuse(owner, name, n):
        real, tries = getattr(owner, name), []

        def fn(*args, **kwargs):
            tries.append(args)
            if len(tries) <= n:
                raise PermissionError(13, "Access is denied")
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, fn)
        return tries

    return refuse


def test_saving_waits_until_the_file_is_free(ws, refused):
    ws.save_json(STATE, {"a": 1})
    tries = refused(os, "replace", 3)
    ws.save_json(STATE, {"a": 2})
    assert len(tries) == 4 and ws.load_json(STATE) == {"a": 2}


def test_reading_waits_until_the_file_is_free(ws, refused):
    ws.save_json(STATE, {"a": 1})
    refused(Path, "read_text", 3)
    assert ws.load_json(STATE) == {"a": 1}


def test_a_file_that_stays_open_is_named_and_keeps_its_content(ws, refused, capsys):
    ws.save_json("state/runs.json", {})
    before = ws.path("state/runs.json").read_text(encoding="utf-8")
    refused(os, "replace", 1000)
    with pytest.raises(WorkspaceError, match=r"runs\.json can't be saved"):
        ws.save_json("state/runs.json", {"a": 1})
    assert ws.path("state/runs.json").read_text(encoding="utf-8") == before
    assert not list(ws.path("state").glob("*.tmp"))
    assert main(["-w", str(ws.root), "triage"]) == 2  # one line, no traceback
    assert "can't be saved" in capsys.readouterr().err


@pytest.mark.skipif(os.name != "nt", reason="other systems replace open files")
def test_saving_a_file_that_is_really_open(ws):
    ws.save_json(STATE, {"a": 1})
    reader = ws.path(STATE).open()
    threading.Timer(0.3, reader.close).start()
    ws.save_json(STATE, {"a": 2})
    assert ws.load_json(STATE) == {"a": 2}


def test_commands_that_run_at_the_same_time_save_the_same_file(ws):
    code = (
        "import sys; from kbmail.workspace import Workspace; ws = Workspace(sys.argv[1])\n"
        "for n in range(30): ws.save_json('state/history.json', {'n': [n] * 500}); ws.load_json('state/history.json')"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(workspace.__file__).parent.parent)}
    runs = [
        subprocess.Popen([sys.executable, "-c", code, str(ws.root)], stderr=subprocess.PIPE, env=env) for _ in range(4)
    ]
    assert [r.communicate()[1] for r in runs] == [b""] * 4
    assert len(ws.load_json("state/history.json")["n"]) == 500 and not list(ws.path("state").glob("*.tmp"))


def test_searching_works_when_a_cache_cannot_be_saved(ws, mailbox, refused):
    import_eml(ws, [str(mailbox)], log=quiet)
    ws.path("wiki/systems").mkdir(exist_ok=True)
    ws.path("wiki/systems/billing.md").write_text("---\ntitle: Billing\n---\nBilling runs at night.", encoding="utf-8")
    refused(os, "replace", 1000)
    assert [r["path"] for r in wiki.search(ws, "billing")] == ["wiki/systems/billing.md"]
    assert assist.mail_search(ws, "billing")[0]["subject"] == "Billing system migration"


def test_a_line_separator_in_a_subject_does_not_break_the_index(ws):
    index = message_index(ws)
    index.upsert({"id": "m1", "date": "2026-12-01T09:00:00+00:00", "subject": "Plan\u2028part two\x85"})
    index.save()
    assert message_index(ws).get("m1")["subject"] == "Plan\u2028part two\x85"
