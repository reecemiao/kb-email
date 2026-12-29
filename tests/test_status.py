"""`kbmail status` leads through every step: Copilot and the user do what it lists, and nothing is left out."""

import json
import re

import pytest
import yaml

from kbmail import images, kb, questions
from kbmail.cli import main
from kbmail.importers import import_eml
from kbmail.labels import BATCHES, load_labels, save_labels, set_label
from kbmail.status import collect, print_status
from kbmail.workspace import Workspace, init_workspace

quiet = lambda *a, **k: None


def _next(ws) -> list[str]:
    return collect(Workspace(ws.root))["next"]


def _run(ws, *words) -> int:
    return main(["-w", str(ws.root), *words])


def _named(ws, who: str) -> list[str]:
    """What the items for "Copilot" or "User" name first: a skill, a command or a file."""
    return [m[1] for a in _next(ws) if a.startswith(f"{who}:") and (m := re.search(r"`([^`]+)`", a))]


def _answer(ws, state: str, line) -> None:
    """Write Copilot's result files: `line(id)` for everything in the open batches."""
    for b in ws.load_json(state, {"open": {}})["open"].values():
        ids = b["threads"] if "threads" in b else b["ids"]
        ws.path(b["result"]).write_text("\n".join(json.dumps(line(i)) for i in ids), encoding="utf-8")


def _label(ws, *areas, confirm=True) -> None:
    assert _run(ws, "label", "prepare") == 0
    _answer(ws, BATCHES, lambda i: {"id": i, "labels": list(areas), "confidence": 0.8, "reason": "r"})
    assert _run(ws, "label", "import") == 0
    if confirm:
        _confirm(ws)


def _confirm(ws) -> None:
    labels = load_labels(ws)
    for mid, lab in list(labels.items()):
        if lab["status"] == "proposed":
            set_label(labels, mid, lab["labels"], "confirmed", "user", 1.0, "confirmed")
    save_labels(ws, labels)


def _select(ws) -> None:
    assert _run(ws, "kb", "prepare") == 0
    _answer(ws, kb.SELECT_BATCHES, lambda t: {"thread": t, "decision": "select", "title": f"About {t}"})
    assert _run(ws, "kb", "import") == 0


def _ingest_wiki(ws) -> None:
    assert _run(ws, "wiki", "queue") == 0
    queue = re.search(r"wiki mark --queue (\S+)", ws.path("work/wiki/QUEUE.md").read_text("utf-8"))[1]
    assert _run(ws, "wiki", "mark", "--queue", queue, "--all") == 0


def test_each_step_is_listed_until_it_is_done_and_not_longer(ws, mailbox):
    assert _named(ws, "User") == ["/kb-start"] and len(_next(ws)) == 1  # nothing else makes sense without mail
    import_eml(ws, [str(mailbox)], log=quiet)
    assert _named(ws, "Copilot") == ["/kb-label"] and _named(ws, "User") == []

    _run(ws, "label", "prepare")
    assert _named(ws, "Copilot") == ["/kb-label"]  # a batch that nobody has answered is no progress
    _answer(ws, BATCHES, lambda i: {"id": i, "labels": ["infra"], "confidence": 0.8, "reason": "r"})
    assert _named(ws, "Copilot") == ["/kb-label"]  # nor is an answer that nobody has imported
    _run(ws, "label", "import")
    assert _named(ws, "Copilot") == [] and _named(ws, "User") == ["kbmail review"]

    _confirm(ws)
    assert _named(ws, "Copilot") == ["/kb-select"]  # was "All caught up", with 4 threads to assess
    _run(ws, "kb", "prepare")
    assert _named(ws, "Copilot") == ["/kb-select"]
    _answer(ws, kb.SELECT_BATCHES, lambda t: {"thread": t, "decision": "select", "title": "T"})
    _run(ws, "kb", "import")
    assert _named(ws, "Copilot") == ["kbmail kb convert"]  # selected, but not in raw/ yet
    _run(ws, "kb", "convert")

    # The mail with the picture waits for its description; the other three can go into the wiki.
    assert _named(ws, "Copilot") == ["/kb-wiki-ingest"]
    assert [a for a in _next(ws) if a.startswith("User: describe 1 image(s) in review/images/descriptions.yaml")]
    f = ws.path(images.DESC)
    f.write_text(f.read_text("utf-8").replace("description: ''", "description: The cut-over plan"), encoding="utf-8")
    assert _named(ws, "User") == [] and _named(ws, "Copilot")[0] == "kbmail images import"
    _run(ws, "images", "import")
    assert _named(ws, "Copilot") == ["/kb-wiki-ingest"]
    _ingest_wiki(ws)
    assert _next(ws) == ["All caught up. Try `/kb-suggest` for emails to send, or `/kb-draft <topic or message id>`."]


def test_a_new_mail_in_a_selected_thread_is_assessed_again(ws, mailbox, tmp_path):
    from tests.conftest import make_eml

    import_eml(ws, [str(mailbox)], log=quiet)
    _label(ws, "infra")
    _select(ws)
    _run(ws, "kb", "convert")
    assert "/kb-select" not in _named(ws, "Copilot") and "kbmail kb convert" not in _named(ws, "Copilot")
    root = re.search(r"Message-ID: (\S+)", (mailbox / "03.eml").read_text("utf-8"))[1]
    d = tmp_path / "more"
    d.mkdir()
    make_eml(
        d / "6.eml",
        subject="RE: Server patching window",
        frm="Ops Bot <ops@contoso.com>",
        to=["taro@contoso.com"],
        body="Moved to Sunday.",
        refs=root,
    )
    import_eml(ws, [str(d)], log=quiet)
    _label(ws, "infra")
    assert _named(ws, "Copilot")[0] == "/kb-select" and "(1 thread(s) to assess" in " ".join(_next(ws))
    _select(ws)
    assert _named(ws, "Copilot")[0] == "kbmail kb convert"
    _run(ws, "kb", "convert")
    assert not {"/kb-select", "kbmail kb convert"} & set(_named(ws, "Copilot"))


def test_converted_threads_without_a_raw_file_are_listed_once_nothing_holds_them_up(ws, mailbox):
    import_eml(ws, [str(mailbox)], log=quiet)
    _label(ws, "infra")
    _select(ws)
    _run(ws, "kb", "convert")
    s = kb.status(ws)
    assert (s["selected"], s["converted"], s["assembled"], s["to_convert"]) == (4, 4, 3, 0)  # one waits for a picture
    raw = next(ws.path("raw/email").rglob("*.md"))
    raw.unlink()
    assert kb.status(ws)["to_convert"] == 1 and "kbmail kb convert" in _named(ws, "Copilot")
    _run(ws, "kb", "convert")
    assert raw.exists() and "kbmail kb convert" not in _named(ws, "Copilot")


@pytest.mark.parametrize("vision", [False, True])
def test_who_describes_a_picture_depends_on_the_setting(ws, vision):
    ws.config["copilot"]["vision"] = vision
    ws.path("kbmail.yaml").write_text(yaml.safe_dump(ws.config, allow_unicode=True), encoding="utf-8")
    _picture(ws)
    todo = [a for a in _next(ws) if "without a description" in a or "describe 1 image(s)" in a]
    assert len(todo) == 1 and todo[0].startswith("Copilot: run `/kb-images`" if vision else "User: describe")


def _picture(ws, iid="img_0123456789", kind="image") -> str:
    _mail(ws)
    reg = images.load(ws)
    reg[iid] = {"type": kind, "status": "pending", "file": f"review/images/{iid}.png", "sources": []}
    images.save(ws, reg)
    images.write_review_files(ws, reg)
    return iid


def _mail(ws) -> None:
    from tests.conftest import make_eml

    d = ws.root.parent / "one"
    d.mkdir(exist_ok=True)
    make_eml(d / "1.eml", subject="Hi", frm="Dan <dan@contoso.com>", to=["taro@contoso.com"], body="Hello.")
    import_eml(ws, [str(d)], log=quiet)


@pytest.mark.parametrize("how", ["description", "skip", "mermaid"])
def test_a_picture_somebody_dealt_with_is_there_to_import(ws, how):
    iid = _picture(ws)
    entry = {"id": iid, "description": "A chart" if how == "description" else ""}
    if how == "skip":
        entry["skip"] = True
    if how == "mermaid":
        ws.path(images.DIR, f"{iid}.mmd").write_text("flowchart LR\n  a --> b\n", encoding="utf-8")
    ws.save_yaml(images.DESC, [entry])
    assert "kbmail images import" in _named(ws, "Copilot") and not any("User: describe" in a for a in _next(ws))
    _run(ws, "images", "import")
    assert "kbmail images import" not in _named(ws, "Copilot") and not any("image(s)" in a for a in _next(ws))


def test_answers_typed_into_the_file_are_noticed(ws):
    _mail(ws)
    questions.add_question(ws, "What is ZPLAN?")
    questions.add_question(ws, "Who owns the gateway?")
    assert any(a.startswith("User: answer 2 open question(s)") for a in _next(ws))
    qs = questions.load(ws)
    qs[0]["answer"] = "The planning tool of the plant."  # `status` stays open: nobody edits that by hand
    questions.save(ws, qs)
    assert "kbmail questions ingest" in _named(ws, "Copilot")
    assert any(a.startswith("User: answer 1 open question(s)") for a in _next(ws))
    _run(ws, "questions", "ingest")
    assert "kbmail questions ingest" not in _named(ws, "Copilot")


def test_a_link_can_be_fetched_as_soon_as_the_user_lists_its_host(ws, allowed_hosts):
    _mail(ws)
    questions.add_question(ws, "Where is the runbook?")
    qs = questions.load(ws)
    qs[0]["answer"] = "https://wiki.contoso.invalid/runbook"
    questions.save(ws, qs)
    _run(ws, "questions", "ingest")
    assert "kbmail questions ingest" not in _named(ws, "Copilot")  # the user hasn't allowed the host: nothing to do
    allowed_hosts.write_text("wiki.contoso.invalid\n", encoding="utf-8")
    assert "kbmail questions ingest" in _named(ws, "Copilot")
    allowed_hosts.write_bytes(b"\xff\xfe\x00wiki")  # unreadable: `ingest` says so, status goes on
    assert "kbmail questions ingest" not in _named(ws, "Copilot")


@pytest.mark.parametrize(
    "rel, text",
    [
        (questions.FILE, "- id: q0001\n  question: What is X?\n  status: open\n  answer: Payments: the new API\n"),
        (questions.FILE, "id: q0001\nanswer: no list\n"),
        (images.DESC, "- id: img_1\n  description: Chart: sales per month\n"),
    ],
)
def test_a_typo_in_a_file_edited_by_hand_is_reported_and_hides_nothing_else(ws, capsys, rel, text):
    _mail(ws)
    ws.path(rel).parent.mkdir(parents=True, exist_ok=True)
    ws.path(rel).write_text(text, encoding="utf-8")
    first, *rest = _next(ws)
    assert first.startswith(f"WARNING: {rel} is not") and any("/kb-label" in a for a in rest)
    assert _run(ws, "status") == 0
    assert _run(ws, *(("questions", "ingest") if rel == questions.FILE else ("images", "import"))) == 2
    assert capsys.readouterr().err.strip().startswith(f"{rel} is not")
    assert ws.path(rel).read_text("utf-8") == text  # nothing the user wrote is lost


def test_every_item_says_whose_it_is(tmp_path, mailbox, capsys):
    root = tmp_path / "tpl"
    init_workspace(root)  # no areas, no mail addresses
    ws = Workspace(root)
    import_eml(ws, [str(mailbox)], log=quiet)
    todo = _next(ws)
    assert [a.split(":")[0] for a in todo] == ["User", "Copilot"]
    assert "me.emails" in todo[0] and "/kb-areas" in todo[1]
    print_status(ws)
    assert "Next (/kb-sync in Copilot Chat does what is marked Copilot):" in capsys.readouterr().out
