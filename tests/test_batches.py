"""Copilot's answers to labeling and KB selection batches: partly wrong, badly encoded, corrected later."""

import json

import pytest

from kbmail import kb, questions
from kbmail.cli import main
from kbmail.importers import import_eml
from kbmail.labels import (
    BATCHES,
    import_results,
    interactive_review,
    load_labels,
    prepare_batches,
    save_labels,
    set_label,
)
from kbmail.records import message_index
from kbmail.status import collect
from kbmail.workspace import Workspace
from tests.conftest import make_eml

quiet = lambda *a, **k: None


@pytest.fixture
def mails(ws, tmp_path):
    d = tmp_path / "eml"
    d.mkdir()
    for n in range(4):
        make_eml(d / f"{n}.eml", subject=f"Topic {n}", frm="Dan <dan@contoso.com>", to=["taro@contoso.com"], body="Hi.")
    import_eml(ws, [str(d)], log=quiet)
    return ws


def _open(ws, state=BATCHES):
    return ws.load_json(state, {"open": {}})["open"]


def _line(mid, label="infra", **extra):
    return json.dumps({"id": mid, "labels": [label], "confidence": 0.8, "reason": "Größe", **extra}, ensure_ascii=False)


def _write(ws, b, lines, encoding="utf-8"):
    ws.path(b["result"]).write_text("\n".join(lines), encoding=encoding)


def test_a_corrected_answer_can_be_imported_again(mails):
    ws = mails
    prepare_batches(ws, log=quiet)
    (b,) = _open(ws).values()
    ids = b["ids"]
    _write(ws, b, [_line(ids[0]), _line(ids[1], "infrra"), _line(ids[2]), "not json"])
    out = []
    s = import_results(ws, log=out.append)
    assert s["imported"] == 2 and s["errors"] == 2 and s["missing"] == 2 and s["batches"] == 0
    assert ids[1] in out[-2] and ids[3] in out[-2] and "import again" in out[-1]
    assert ws.path(b["file"]).exists() and list(_open(ws)) == ["batch_001"]
    assert any("correct the result of batch_001" in a for a in collect(ws)["next"])
    assert main(["-w", str(ws.root), "label", "import"]) == 1  # unchanged: still incomplete
    assert len(load_labels(ws)[ids[0]]["history"]) == 0  # importing a line again changes nothing

    _write(ws, b, [_line(ids[1]), _line(ids[3])])  # only what was missing
    assert any("kbmail label import" in a for a in collect(ws)["next"])
    assert main(["-w", str(ws.root), "label", "import"]) == 0
    assert set(load_labels(ws)) == set(ids) and _open(ws) == {}
    assert ws.path("work/labeling/done/batch_001.md").exists() and not ws.path(b["file"]).exists()


def test_an_unreadable_answer_does_not_take_other_batches_with_it(mails):
    ws = mails
    prepare_batches(ws, batch_size=2, log=quiet)
    one, two = _open(ws).values()
    _write(ws, one, map(_line, one["ids"]))
    _write(ws, two, map(_line, two["ids"]), encoding="cp1252")  # Set-Content without -Encoding
    s = import_results(ws, log=quiet)
    assert s["batches"] == 1 and s["errors"] == 1 and s["missing"] == 2
    assert set(load_labels(ws)) == set(one["ids"]) and list(_open(ws)) == ["batch_002"]
    _write(ws, two, map(_line, two["ids"]))
    assert import_results(ws, log=quiet)["batches"] == 1
    assert len(load_labels(ws)) == 4 and _open(ws) == {}


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_answers_written_by_windows_powershell_are_read(mails, encoding):
    ws = mails
    prepare_batches(ws, log=quiet)
    (b,) = _open(ws).values()
    _write(ws, b, map(_line, b["ids"]), encoding=encoding)
    s = import_results(ws, log=quiet)
    assert s["imported"] == 4 and s["errors"] == 0
    assert {v["reason"] for v in load_labels(ws).values()} == {"Größe"}


def test_messages_nobody_labeled_are_queued_again(mails):
    ws = mails
    prepare_batches(ws, log=quiet)
    (b,) = _open(ws).values()
    _write(ws, b, map(_line, b["ids"][:3]))
    import_results(ws, log=quiet)
    prepare_batches(ws, log=quiet)  # the next `kbmail sync`
    assert {n: x["ids"] for n, x in _open(ws).items()} == {"batch_002": b["ids"][3:]}


def test_a_batch_whose_files_are_gone_does_not_block_its_messages(mails):
    """Earlier versions could leave a batch open after moving its files to done/."""
    ws = mails
    prepare_batches(ws, log=quiet)
    (b,) = _open(ws).values()
    ws.path(b["file"]).unlink()
    prepare_batches(ws, log=quiet)
    (again,) = _open(ws).values()
    assert again["ids"] == b["ids"] and ws.path(again["file"]).exists()


def test_a_confidence_that_is_not_a_number_does_not_break_the_review(mails):
    ws = mails
    prepare_batches(ws, log=quiet)
    (b,) = _open(ws).values()
    ids = b["ids"]
    odd = [
        _line(ids[0], confidence="high"),
        _line(ids[1], confidence="0.95", reason=None),
        _line(ids[2]),
        _line(ids[3]),
    ]
    _write(ws, b, odd)
    import_results(ws, log=quiet)
    labels = load_labels(ws)
    assert [labels[i]["confidence"] for i in ids] == [None, 0.95, 0.8, 0.8]
    labels[ids[0]]["confidence"] = "high"  # as earlier versions stored it
    save_labels(ws, labels)
    stats = interactive_review(ws, accept_above=0.9, input_fn=lambda _: "", out=quiet)
    assert stats["confirmed"] == 4


def test_kb_selection_can_be_corrected_the_same_way(mails):
    ws = mails
    labels = load_labels(ws)
    prepare_batches(ws, log=quiet)
    for mid in next(iter(_open(ws).values()))["ids"]:
        set_label(labels, mid, ["infra"], "confirmed", "user", 1.0, "test")
    save_labels(ws, labels)
    kb.prepare_select(ws, log=quiet)
    (b,) = _open(ws, kb.SELECT_BATCHES).values()
    row = lambda t, **k: json.dumps(
        {"thread": t, "decision": "select", "title": "T", "questions": ["Who owns it?"], **k}
    )
    _write(ws, b, [row(t) for t in b["threads"][:2]] + [row(b["threads"][2], decision="maybe")])
    assert main(["-w", str(ws.root), "kb", "import"]) == 1
    assert set(ws.load_json(kb.SELECTION)) == set(b["threads"][:2])
    assert any("correct the result of batch_001" in a for a in collect(Workspace(ws.root))["next"])
    _write(ws, b, map(row, b["threads"]))
    assert main(["-w", str(ws.root), "kb", "import"]) == 0
    assert set(ws.load_json(kb.SELECTION)) == set(b["threads"]) and _open(ws, kb.SELECT_BATCHES) == {}
    assert len(questions.load(ws)) == 1


def test_kb_batches_show_as_much_of_a_mail_as_the_setting_says(ws, tmp_path):
    body = "word " * 1000 + "THE-END"
    make_eml(tmp_path / "1.eml", subject="Long", frm="Dan <dan@contoso.com>", to=["taro@contoso.com"], body=body)
    import_eml(ws, [str(tmp_path)], log=quiet)
    labels = load_labels(ws)
    for rec in message_index(ws).all():
        set_label(labels, rec["id"], ["infra"], "confirmed", "user", 1.0, "test")
    save_labels(ws, labels)
    shown = []
    for limit in (6000, 300):
        ws.config["kb"]["message_chars"] = limit
        (batch,) = kb.prepare_select(ws, log=quiet)
        text = ws.path(batch).read_text(encoding="utf-8")
        shown.append((text.count("word "), "THE-END" in text))
        ws.path("state/kb_select_batches.json").unlink()
    assert shown == [(1000, True), (60, False)]
