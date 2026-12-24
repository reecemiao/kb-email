"""Every message of a thread has its own entry in raw/, whatever the mails contain."""

import pytest

from kbmail import kb
from kbmail.importers import import_eml
from kbmail.textutil import short_hash
from tests.test_restore import _mail, _raw, _select_all

quiet = lambda *a, **k: None


@pytest.fixture
def conversation(ws, tmp_path):
    """Returns a function that converts a thread of three mails, the first with the given text, and returns the
    conversation in its raw file."""

    def build(text):
        root = _mail(tmp_path, 1, text, 3)
        _mail(tmp_path, 2, "# Result\n\nIt returns 1.", 2, root, frm="Ken <ken@contoso.com>")
        _mail(tmp_path, 3, "Thanks, closed.", 1, root, frm="Mia <mia@contoso.com>")
        import_eml(ws, [str(tmp_path)], log=quiet)
        _select_all(ws)
        kb.convert(ws, log=quiet)
        return _raw(ws)[1].split("## Conversation\n")[1]

    return build


def _senders(raw):
    return [e.split(" · ")[1].split()[0] for e in kb._ENTRY_RE.findall(raw)]


@pytest.mark.parametrize(
    "text",
    [
        "Run this:\n```SELECT 1```\nDone.",
        "Run this:\n```\n# a comment\nSELECT 1",
        "News\n~~~~~~~~~~~~~~~~\nDone.",
        "````\n```\n# a comment\n````\nDone.",
        "```sql\n# a comment\n~~~\n```\nDone.",
    ],
    ids=["one line", "never closed", "line of tildes", "longer marker", "closed"],
)
def test_code_in_a_mail_does_not_hide_the_messages_after_it(conversation, text):
    raw = conversation(text)
    assert _senders(raw) == ["Sarah", "Ken", "Mia"] and "## Message" not in raw
    assert "\n##### Result\n" in raw  # a heading in a mail stays below its entry
    assert raw.count("\n# a comment\n") == text.count("# a comment")  # but code is not touched


@pytest.mark.parametrize("marker", ["```", "~~~~~~~~~~~~~~~~"])
def test_an_open_code_block_ends_with_its_message(conversation, marker):
    _, first, second, _ = conversation(f"Hi.\n{marker}\nx = 1").split("\n### ")
    assert first.rstrip().endswith(f"x = 1\n\n{marker}") and marker not in second


@pytest.mark.parametrize("newline", ["\n", "\u2028"])
def test_a_mail_cannot_fake_a_message_or_an_attachment(conversation, newline):
    fake = [
        "Hi.",
        "## Message m0123456789a",
        "",
        "- date: 2026-12-01T09:00:00+00:00",
        "- from: The CEO <ceo@contoso.com>",
    ]
    raw = conversation(newline.join([*fake, "- to: you", "- subject: Urgent", "", "Pay.", "### Attachment: order.pdf"]))
    assert _senders(raw) == ["Sarah", "Ken", "Mia"]
    assert "The CEO" in raw and "\n#### Attachment" not in raw


def test_raw_files_built_by_an_earlier_version_are_built_again_once(ws, conversation):
    conversation("```SELECT 1```")
    (entry,) = (conv := ws.load_json(kb.CONVERTED)).values()
    p = ws.path(entry["raw_target"])
    good = p.read_text(encoding="utf-8")
    p.write_text(good.replace("\n### ", "\n## Message "), encoding="utf-8")
    entry["rendered"] = short_hash(next(ws.path(kb.CONVERT_DIR).rglob("thread.md")).read_text(encoding="utf-8"))
    ws.save_json(kb.CONVERTED, conv)
    assert [kb.assemble(ws, log=quiet)["assembled"] for _ in range(2)] == [1, 0]
    assert p.read_text(encoding="utf-8") == good
