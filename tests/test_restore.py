"""Another machine: git has raw/ and the state, but the new export only reaches back 30 days."""

import json
import shutil
from datetime import datetime, timedelta

import pytest

from kbmail import kb, teams, wiki
from kbmail.importers import import_eml
from kbmail.labels import load_labels, save_labels, set_label
from kbmail.records import message_index
from kbmail.textutil import parse_frontmatter
from kbmail.workspace import Workspace
from tests.conftest import make_eml

quiet = lambda *a, **k: None
NOW = datetime.now().astimezone().replace(microsecond=0)


def _mail(d, n, body, days, root=None, frm="Sarah <sarah@contoso.com>"):
    return make_eml(
        d / f"{n}.eml", subject="Cut-over", frm=frm, to=["taro@contoso.com"], body=body, refs=root,
        date=NOW - timedelta(days=days), msgid=f"<{n}@contoso.com>",
    )  # fmt: skip


def _confirm_all(ws):
    labels = load_labels(ws)
    for rec in message_index(ws).all():
        set_label(labels, rec["id"], ["infra"], "confirmed", "user", 1.0, "test")
    save_labels(ws, labels)


def _select_all(ws):
    """Copilot selects every thread that needs an assessment."""
    _confirm_all(ws)
    kb.prepare_select(ws, log=quiet)
    for b in ws.load_json(kb.SELECT_BATCHES, {"open": {}})["open"].values():
        rows = [{"thread": t, "decision": "select", "title": "Cut-over plan"} for t in b["threads"]]
        ws.path(b["result"]).write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    kb.import_select(ws, log=quiet)


def _raw(ws):
    (p,) = (p for folder in ("raw/email", "raw/teams") for p in ws.path(folder).rglob("*.md"))
    return parse_frontmatter(p.read_text(encoding="utf-8"))


def _clone(ws):
    """What `git clone` leaves of a workspace: neither the export nor work/."""
    shutil.rmtree(ws.path("data"))
    shutil.rmtree(ws.path("work"))
    for name in ("index.jsonl", "history.json", "kb_select_batches.json", "label_batches.json"):
        ws.path("state", name).unlink(missing_ok=True)
    return Workspace(ws.root)


@pytest.fixture
def restored(ws, tmp_path):
    """A thread with a mail from two months ago and one from last week, restored; only the latter is exported again."""
    d = tmp_path / "eml"
    d.mkdir()
    root = _mail(d, 1, "DECISION: roll back after 10 minutes. The password: hunter2secret", 60)
    _mail(d, 2, "Confirmed for Monday.", 5, root, frm="Ken <ken@vendor.example.com>")
    import_eml(ws, [str(d)], log=quiet)
    _select_all(ws)
    kb.convert(ws, log=quiet)
    wiki.write_queue(ws, log=quiet)
    wiki.mark(ws, [], all_queued=True, log=quiet)
    ws = _clone(ws)
    import_eml(ws, [str(d / "2.eml")], log=quiet)
    return ws, d, root


def test_restoring_leaves_the_raw_file_alone(restored):
    ws, *_ = restored
    before = _raw(ws)
    for _ in range(2):
        assert kb.convert(ws, log=quiet)["unchanged"] == 1
        assert _raw(ws) == before
    assert wiki.compute_queue(ws) == {"new": [], "changed": [], "deleted": []}


def test_new_mail_after_a_restore_is_added_below_the_old_messages(restored):
    ws, d, root = restored
    old_meta, old_body = _raw(ws)
    _mail(d, 3, "Moved to Tuesday.", 1, root, frm="Hanako <hanako@contoso.com>")
    import_eml(ws, [str(d / "3.eml")], log=quiet)
    _select_all(ws)
    assert kb.convert(ws, log=quiet)["converted"] == 1
    meta, body = _raw(ws)
    assert body.startswith(old_body.rstrip()) and body.index("DECISION") < body.index("Moved to Tuesday.")
    assert len(meta["message_ids"]) == 3 and meta["message_ids"][:2] == old_meta["message_ids"]
    assert [p.split(" <")[0] for p in meta["participants"]] == ["Sarah", "taro@contoso.com", "Ken", "Hanako"]
    assert meta["period"] == f"{old_meta['period'][:10]} .. {(NOW - timedelta(days=1)).date()}"
    assert kb.convert(ws, log=quiet)["unchanged"] == 1 and _raw(ws) == (meta, body)

    _mail(d, 4, "Done.", 0, root)  # and once more: nothing is added twice
    import_eml(ws, [str(d / "4.eml")], log=quiet)
    _select_all(ws)
    kb.convert(ws, log=quiet)
    body = _raw(ws)[1]
    assert [body.count(x) for x in ("DECISION", "Confirmed", "Moved to Tuesday.", "Done.")] == [1, 1, 1, 1]

    import_eml(ws, [str(d / "1.eml")], log=quiet)  # exported further back: built from the mail again
    _confirm_all(ws)
    kb.convert(ws, log=quiet)
    assert "kept" not in next(iter(ws.load_json(kb.CONVERTED).values()))
    assert _raw(ws)[1].count("DECISION") == 1


def test_force_redacts_kept_messages_with_the_current_patterns(restored):
    ws, *_ = restored
    p = ws.path(next(iter(ws.load_json(kb.CONVERTED).values()))["raw_target"])
    p.write_text(
        p.read_text(encoding="utf-8").replace("[REDACTED]", "hunter2secret"), encoding="utf-8"
    )  # leaked before
    kb.convert(ws, force=True, log=quiet)
    assert "hunter2secret" not in p.read_text(encoding="utf-8") and "DECISION" in p.read_text(encoding="utf-8")


def test_a_chat_pasted_again_after_a_restore_keeps_the_older_days(ws):
    def paste(*rows):
        text = "\n".join(f"[{(NOW - timedelta(days=d)):%m/%d/%Y} 9:0{n} AM] Ken: {t}" for n, (d, t) in enumerate(rows))
        teams.import_chat_text(ws, text, NOW, title="Ops", log=quiet)

    paste((40, "We use vendor A."), (3, "Patch is ready."))
    _select_all(ws)
    kb.convert(ws, log=quiet)
    ws = _clone(ws)
    paste((3, "Patch is ready."), (3, "Rollout tonight."))
    _select_all(ws)
    kb.convert(ws, log=quiet)
    body = _raw(ws)[1]
    assert "We use vendor A." in body and "Rollout tonight." in body
