"""One damaged mail, attachment, document or Copilot answer must not stop everything else, and must not go unnoticed."""

import gzip
import json

import pytest

from kbmail import kb, people, questions
from kbmail.cli import main
from kbmail.importers import import_eml
from kbmail.labels import load_labels, save_labels, set_label
from kbmail.records import message_index, read_message
from kbmail.status import collect
from kbmail.svg2mermaid import convert
from kbmail.workspace import Workspace
from tests.conftest import make_eml

quiet = lambda *a, **k: None
SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="90" height="40"><text x="1" y="9">{}</text></svg>'


# ---------------------------------------------------------------- SVG attachments


@pytest.mark.parametrize(
    "encoding, label", [("gb2312", "支付网关"), ("GBK", "支付網關"), ("Shift_JIS", "決済"), ("big5", "支付")]
)
def test_svg_in_an_asian_encoding_is_read(encoding, label):
    data = (f'<?xml version="1.0" encoding="{encoding}"?>' + SVG.format(label)).encode(encoding)
    assert label in convert(data).texts


@pytest.mark.parametrize(
    "data",
    [
        gzip.compress(SVG.format("x" * 500).encode())[:12] + b"\xff" * 40,  # damaged .svgz
        ("<svg>" + "<g>" * 5000 + "</g>" * 5000 + "</svg>").encode(),
        b'<?xml version="1.0" encoding="no-such-code"?><svg/>',
        SVG.format("a").replace('x="1"', 'x="1e999"').encode(),
        b"",
    ],
    ids=["damaged-svgz", "nesting", "encoding", "coordinates", "empty"],
)
def test_a_damaged_svg_is_reported_as_invalid(data):
    res = convert(data)
    assert res.kind == "invalid" and "Could not parse" in res.digest


# ---------------------------------------------------------------- selected threads


@pytest.fixture
def two_threads(ws, tmp_path):
    """Two confirmed one-message threads, waiting for Copilot's KB selection. Returns (ws, first id, second id)."""
    d = tmp_path / "eml"
    d.mkdir()
    for n in (1, 2):
        make_eml(
            d / f"{n}.eml",
            subject=f"Topic {n}",
            frm="Dan <dan@contoso.com>",
            to=["taro@contoso.com"],
            body=f"Fact {n}.",
        )
    import_eml(ws, [str(d)], log=quiet)
    recs = sorted(message_index(ws).all(), key=lambda r: r["subject"])
    labels = load_labels(ws)
    for r in recs:
        set_label(labels, r["id"], ["infra"], "confirmed", "user", 1.0, "test")
    save_labels(ws, labels)
    kb.prepare_select(ws, log=quiet)
    return ws, *recs


def _answer(ws, *rows):
    (b,) = ws.load_json(kb.SELECT_BATCHES)["open"].values()
    ws.path(b["result"]).write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return kb.import_select(ws, log=quiet)


def _select(rec, **extra):
    return {"thread": rec["thread_id"], "decision": "select", "title": rec["subject"], **extra}


def _raw(ws):
    return sorted(p.read_text(encoding="utf-8").split("\n# ")[1].split("\n")[0] for p in ws.path("raw").rglob("*.md"))


def test_a_thread_that_cannot_be_converted_is_tried_again_and_the_others_go_on(two_threads):
    ws, one, two = two_threads
    _answer(ws, _select(one), _select(two))
    mail = ws.path(one["path"])
    text = mail.read_text(encoding="utf-8")
    mail.unlink()
    assert main(["-w", str(ws.root), "sync", "--no-export"]) == 1
    assert _raw(ws) == ["Topic 2"]
    warning = collect(Workspace(ws.root))["next"][0]
    assert warning.startswith("WARNING") and "KB conversion" in warning and one["thread_id"] in warning

    mail.write_text(text, encoding="utf-8")
    assert main(["-w", str(ws.root), "sync", "--no-export"]) == 0
    assert _raw(ws) == ["Topic 1", "Topic 2"]
    assert not any(a.startswith("WARNING") for a in collect(Workspace(ws.root))["next"])


def test_sloppy_but_clear_answers_from_copilot_are_understood(two_threads):
    ws, one, two = two_threads
    stats = _answer(
        ws,
        _select(one, topics=None, messages=None, attachments=None, reason=None, questions="What is ZPLAN?"),
        _select(two, topics="retries", messages=[two["id"]], attachments="spec.docx", questions=["Who owns it?", ""]),
    )
    assert stats["errors"] == 0 and stats["select"] == 2
    assert [q["question"] for q in questions.load(ws)] == ["What is ZPLAN?", "Who owns it?"]
    sel = ws.load_json(kb.SELECTION)
    assert sel[one["thread_id"]]["topics"] == [] and sel[one["thread_id"]]["messages"] == "all"
    assert sel[two["thread_id"]]["topics"] == ["retries"] and sel[two["thread_id"]]["attachments"] == ["spec.docx"]
    assert kb.convert(ws, log=quiet)["converted"] == 2


@pytest.mark.parametrize(
    "extra", [{"topics": {"a": 1}}, {"messages": []}, {"messages": ["m-unknown"]}, {"questions": [1]}]
)
def test_answers_that_make_no_sense_are_reported_not_stored(two_threads, extra):
    ws, one, two = two_threads
    stats = _answer(ws, _select(one, **extra), _select(two))
    assert stats["errors"] == 1 and list(ws.load_json(kb.SELECTION)) == [two["thread_id"]]


def test_null_values_stored_by_an_earlier_version_no_longer_stop_the_conversion(two_threads):
    ws, one, _ = two_threads
    entry = {"decision": "select", "title": None, "topics": None, "messages": None, "assessed_ids": [one["id"]]}
    ws.save_json(kb.SELECTION, {one["thread_id"]: entry})
    assert kb.convert(ws, log=quiet)["converted"] == 1 and _raw(ws) == ["Topic 1"]


# ---------------------------------------------------------------- kbmail sync


def test_a_failing_step_is_reported_and_the_steps_after_it_still_run(two_threads, monkeypatch, capsys):
    ws, *_ = two_threads
    ws.path("review/images/descriptions.yaml").write_text("- id: [unclosed\n", encoding="utf-8")  # edited by hand
    assert main(["-w", str(ws.root), "sync", "--no-export"]) == 1
    err = capsys.readouterr().err
    assert "KB conversion FAILED" in err and "Traceback" in err  # for state/sync.log
    assert ws.path(people.DIGEST).exists() and ws.path("work/triage/TRIAGE.md").exists()
    first = collect(Workspace(ws.root))["next"][0]
    assert first.startswith("WARNING") and "KB conversion" in first and "Outlook" not in first

    ws.path("review/images/descriptions.yaml").unlink()
    assert main(["-w", str(ws.root), "sync", "--no-export"]) == 0
    assert collect(Workspace(ws.root))["sync_problems"] == []


# ---------------------------------------------------------------- saved .eml files


def _eml(path, charset, body, kind="plain"):
    head = f"From: a@x.com\nTo: taro@contoso.com\nSubject: {path.stem}\nContent-Type: text/{kind}{charset}\n"
    path.write_bytes(head.encode() + b"Content-Transfer-Encoding: 8bit\n\n" + body)


@pytest.mark.parametrize(
    "charset, text, encoding",
    [
        ("; charset=x-unknown", "价格 40 元", "utf-8"),
        ("; charset=x-unknown", "Müller: 40 €", "cp1252"),
        ("; charset=x-gbk", "价格 40 元", "gbk"),
        ("; charset=us-ascii", "价格 40 元", "utf-8"),
        ("", "价格 40 元", "utf-8"),
    ],
)
def test_a_mail_with_an_unknown_or_wrong_character_set_is_read(ws, tmp_path, charset, text, encoding):
    _eml(tmp_path / "plain.eml", charset, text.encode(encoding))
    _eml(tmp_path / "html.eml", charset, f"<p>{text}</p>".encode(encoding), kind="html")
    assert import_eml(ws, [str(tmp_path)], log=quiet) == {"imported": 2, "failed": []}
    for rec in message_index(ws).all():
        assert read_message(ws, rec)[1].strip() == text


def test_a_mail_file_that_cannot_be_imported_is_reported(ws, tmp_path, capsys):
    for n in (1, 3):
        _eml(tmp_path / f"{n}.eml", "; charset=utf-8", b"Hi.")
    (tmp_path / "2.eml").mkdir()  # can't be read
    assert main(["-w", str(ws.root), "import-eml", str(tmp_path), str(tmp_path / "typo.eml")]) == 1
    out = capsys.readouterr().out
    assert "2.eml: " in out and "typo.eml: FileNotFoundError" in out and "2 file(s) FAILED" in out
    assert sorted(r["subject"] for r in message_index(ws).all()) == ["1", "3"]


HTML_MAIL = """<html><head><title>Mail</title><style>p.x { color: red }</style></head><body>
<p class="x">Pay<b>ment</b>&nbsp;&amp; terms:<br>40&nbsp;&euro; per
unit</p><!-- [if mso]>junk<![endif] --><table><tr><th>step</th><th>owner</th></tr>
<tr><td>freeze</td><td>Mia</td></tr></table><pre>ERROR 1
    at line 2</pre>
<div>On Thu, Jul 30, 2026 at 3:48 PM Dan &lt;dan@x.com&gt; wrote:</div><blockquote><div>How much?</div></blockquote>
<div>See above.</div></body></html>"""


def test_a_mail_with_only_html_is_read_as_text(ws, tmp_path):
    _eml(tmp_path / "1.eml", "; charset=utf-8", HTML_MAIL.encode(), kind="html")
    import_eml(ws, [str(tmp_path)], log=quiet)
    (rec,) = message_index(ws).all()
    assert read_message(ws, rec)[1].strip().split("\n") == [
        "Payment & terms:",
        "40 € per unit",
        "",
        "step owner",
        "freeze Mia",
        "",
        "ERROR 1",
        "    at line 2",
        "",
        "On Thu, Jul 30, 2026 at 3:48 PM Dan <dan@x.com> wrote:",
        "",
        "> How much?",
        "",
        "See above.",
    ]


def test_showing_an_unknown_message_is_a_short_error(ws, capsys):
    assert main(["-w", str(ws.root), "show", "m0123456789a"]) == 1
    assert capsys.readouterr().err == "unknown message/thread id m0123456789a\n"


@pytest.mark.parametrize("updated", ["2026-02-30", "[" * 5000], ids=["impossible date", "nested brackets"])
def test_one_bad_page_does_not_stop_the_wiki_commands(ws, capsys, updated):
    ws.path("wiki/systems").mkdir(exist_ok=True)
    ws.path("wiki/systems/billing.md").write_text("---\ntitle: Billing\n---\nBilling runs at night.", encoding="utf-8")
    page = f"---\ntitle: Ledger\nupdated: {updated}\n---\nThe ledger closes after billing."
    ws.path("wiki/systems/ledger.md").write_text(page, encoding="utf-8")
    for command in (["status"], ["wiki", "lint"], ["wiki", "search", "billing"]):
        assert main(["-w", str(ws.root), *command]) == 0
    out = capsys.readouterr().out
    assert "wiki/systems/billing.md" in out and "wiki/systems/ledger.md" in out
