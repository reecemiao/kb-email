"""The knowledge base seen from Outlook: `kbmail kb tag` marks the mail in it, `kbmail kb add` puts a missed one in."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import yaml

from kbmail import kb, outlook, wiki
from kbmail.cli import main
from kbmail.labels import load_labels, save_labels, set_label
from kbmail.records import message_index
from kbmail.workspace import Workspace
from tests.test_outlook_fake import NS, Coll, Folder, Items, Mail, _now

quiet = lambda *a, **k: None


class SavedMail(Mail):
    saves = 0
    readonly = busy = False

    @property
    def Categories(self):
        if self.busy:
            raise RuntimeError("Outlook is busy")
        return self._categories

    @Categories.setter
    def Categories(self, value):
        self._categories = value

    def Save(self):
        if self.readonly:
            raise RuntimeError("you don't have permission")
        self.saves += 1


class CategoryList(list):
    def Add(self, name, colour):
        self.append(SimpleNamespace(Name=name, Color=colour))


class Outlook(NS):
    """A mailbox with Inbox, Projects and Deleted Items. Finds items by EntryID, like Outlook."""

    def __init__(self):
        self.folders = {name: Folder(name, Items([])) for name in ("Inbox", "Sent Items", "Projects", "Deleted Items")}
        super().__init__(self.folders["Inbox"], self.folders["Sent Items"], Folder("Calendar", Items([])))
        for f in self.folders.values():
            f.Parent = SimpleNamespace(Folders=Coll(self.folders.values()))
        self.Categories, self.selected, self.lookups = CategoryList(), [], 0
        selection = Coll([])
        selection._items = self.selected
        self.Application = SimpleNamespace(ActiveExplorer=lambda: SimpleNamespace(Selection=selection))

    def receive(self, subject, conv, hours, folder="Inbox"):
        who = ("Dan", "dan@contoso.com"), [("Taro", "taro@contoso.com")]
        m = SavedMail(subject, _now() - timedelta(hours=hours), *who, f"About {subject}.", f"<{subject}@x>", conv=conv)
        self.move(m, folder)
        return m

    def move(self, mail, folder):
        for f in self.folders.values():
            if mail in f.Items._items:
                f.Items._items.remove(mail)
                mail.EntryID += "'"  # Exchange gives a moved item a new one
        self.folders[folder].Items._items.append(mail)
        mail.Parent = self.folders[folder]

    def GetItemFromID(self, entry_id, store_id):
        self.lookups += 1
        return next(m for f in self.folders.values() for m in f.Items._items if m.EntryID == entry_id)


@pytest.fixture
def box(monkeypatch):
    box = Outlook()
    monkeypatch.setattr(outlook, "connect", lambda: box)
    return box


def _run(ws, *args):
    return main(["-w", str(ws.root), *args])


def _export(ws):
    outlook.export_mail(ws, log=quiet)
    labels = load_labels(ws)
    for rec in message_index(ws).all():
        if rec["id"] not in labels and rec["subject"] != "Unlabeled":
            set_label(labels, rec["id"], ["infra"], "confirmed", "user", 1.0, "test")
    save_labels(ws, labels)


def _copilot(ws, **decisions):
    """Copilot's answer to the open batches: {subject: a decision, or a list of the subjects to keep}."""
    kb.prepare_select(ws, log=quiet)
    index = message_index(ws)
    for b in ws.load_json(kb.SELECT_BATCHES)["open"].values():
        rows = []
        for tid, ids in b["ids"].items():
            d = decisions[index.get(ids[0])["subject"]]
            keep = [i for i in ids if index.get(i)["subject"] in d] if isinstance(d, list) else "all"
            rows.append({"thread": tid, "decision": d if isinstance(d, str) else "select", "messages": keep})
        ws.path(b["result"]).write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    kb.import_select(ws, log=quiet)
    kb.convert(ws, log=quiet)


def _ingest(ws, *subjects):
    index = message_index(ws)
    threads = {r["thread_id"] for r in index.all() if r["subject"] in subjects}
    wiki.mark(ws, [e["raw_target"] for t, e in ws.load_json(kb.CONVERTED).items() if t in threads], log=quiet)


@pytest.fixture
def mails(ws, box):
    """One conversation in the wiki, one selected and waiting, one skipped, and a mail without a label."""
    m = SimpleNamespace(
        price=box.receive("Price", "A", 50),
        reply=box.receive("RE: Price", "A", 40),
        server=box.receive("Server", "B", 30),
        lunch=box.receive("Lunch", "C", 20),
        unlabeled=box.receive("Unlabeled", "D", 10),
    )
    _export(ws)
    _copilot(ws, Price="select", Server="select", Lunch="skip")
    _ingest(ws, "Price")
    return m


def _categories(mails):
    return {name: m.Categories.removeprefix("Blue, Project").strip(", ") for name, m in vars(mails).items()}


# ---------------------------------------------------------------- kb tag


def test_mail_gets_a_category_for_its_state(ws, box, mails):
    assert _run(ws, "kb", "tag") == 0
    assert _categories(mails) == {"price": "KB", "reply": "KB", "server": "KB queued", "lunch": "", "unlabeled": ""}
    assert all(m.Categories.startswith("Blue, Project") for m in vars(mails).values())  # the user's own stay
    assert (mails.lunch.saves, mails.unlabeled.saves) == (0, 0)
    assert [(c.Name, c.Color) for c in box.Categories] == [("KB", 5), ("KB queued", 4)]


def test_only_mail_whose_state_has_changed_is_opened_again(ws, box, mails):
    outlook.tag(ws, log=quiet)
    box.lookups = 0
    assert outlook.tag(ws, log=quiet)["changed"] == 0 and box.lookups == 0
    _ingest(ws, "Server")
    again = box.receive("RE: Price again", "A", 5)  # the conversation goes on: not in the wiki yet
    _export(ws)
    _copilot(ws, Price="select")
    assert outlook.tag(ws, log=quiet)["changed"] == 2 and box.lookups == 2 and len(box.Categories) == 2
    assert _categories(mails) | {"again": again.Categories.split(", ")[-1]} == {
        "price": "KB", "reply": "KB", "server": "KB", "lunch": "", "unlabeled": "", "again": "KB queued",
    }  # fmt: skip


def test_a_mail_that_was_moved_is_found_and_a_deleted_one_reported_once(ws, box, mails):
    box.move(mails.price, "Projects")
    box.move(mails.server, "Deleted Items")
    out = []
    assert outlook.tag(ws, log=out.append) == {"changed": 2, "missing": 1, "failed": []}
    assert "1 not found" in out[-1] and _categories(mails)["price"] == "KB" and _categories(mails)["server"] == ""
    rec = next(r for r in message_index(ws).all() if r["subject"] == "Price")
    assert rec["entry_id"] == mails.price.EntryID  # a draft that answers it finds it, too
    out.clear()
    assert outlook.tag(ws, log=out.append)["missing"] == 0 and out == ["Outlook: nothing to change."]


def test_a_mail_that_cannot_be_changed_does_not_stop_the_others(ws, mails, capsys):
    mails.reply.readonly = True
    assert _run(ws, "kb", "tag") == 1
    out = capsys.readouterr().out
    assert "RE: Price: you don't have permission" in out and "1 can't be changed" in out
    assert _categories(mails)["price"] == "KB" and _categories(mails)["server"] == "KB queued"
    assert _run(ws, "kb", "tag") == 0  # said once, not every day


def test_categories_that_cannot_be_read_are_not_overwritten(ws, mails):
    mails.price.busy = True
    assert len(outlook.tag(ws, log=quiet)["failed"]) == 1
    mails.price.busy = False
    assert mails.price.Categories == "Blue, Project" and mails.price.saves == 0


def test_signed_and_encrypted_mail_is_left_alone(ws, mails):
    mails.price.PropertyAccessor.props[outlook.PR_MESSAGE_CLASS] = "IPM.Note.SMIME.MultipartSigned"
    mails.reply.PropertyAccessor.props[outlook.PR_SECURITY_FLAGS] = 1
    out = []
    assert outlook.tag(ws, log=out.append) == {"changed": 1, "missing": 0, "failed": []}
    assert "2 signed or encrypted, left as they are" in out[-1]
    assert (mails.price.saves, mails.reply.saves, mails.server.saves) == (0, 0, 1)
    mails.server.Permission = 1  # do not forward
    _ingest(ws, "Server")
    assert outlook.tag(ws, log=quiet)["changed"] == 0 and mails.server.saves == 1


def test_trying_it_out_and_taking_it_back(ws, box, mails, monkeypatch, capsys):
    monkeypatch.setattr(outlook, "connect", None)  # a dry run doesn't even open Outlook
    assert _run(ws, "kb", "tag", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "KB queued" in out and "Server" in out and "Lunch" not in out and "3 mail(s) to change" in out
    monkeypatch.setattr(outlook, "connect", lambda: box)
    assert _run(ws, "kb", "tag", "--limit", "1") == 0
    assert _categories(mails) == {"price": "", "reply": "", "server": "KB queued", "lunch": "", "unlabeled": ""}
    for _ in range(2):
        assert _run(ws, "kb", "tag") == 0
        assert [m.saves for m in vars(mails).values()] == [1, 1, 1, 0, 0]  # what is right already is not saved again
        ws.path(outlook.TAGS).unlink()  # another PC, where nothing is recorded
    assert _run(ws, "kb", "tag", "--remove") == 0
    assert {m.Categories for m in vars(mails).values()} == {"Blue, Project"}


def _set(ws, **settings):
    p = ws.path("kbmail.yaml")
    cfg = yaml.safe_load(p.read_text(encoding="utf-8"))
    cfg["outlook"] |= settings
    p.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return Workspace(ws.root)


def test_the_categories_can_be_renamed_or_left_out(ws, mails, capsys):
    outlook.tag(ws, log=quiet)
    ws = _set(ws, category_ingested="In wiki", category_selected="")
    outlook.tag(ws, log=quiet)
    assert _categories(mails) == {"price": "In wiki", "reply": "In wiki", "server": "", "lunch": "", "unlabeled": ""}
    _set(ws, category_ingested="A, B")
    assert _run(ws, "kb", "tag") == 2 and "outlook.category_ingested" in capsys.readouterr().err


def test_other_regional_settings_separate_categories_differently(ws, mails, monkeypatch):
    monkeypatch.setattr(outlook, "_list_separator", lambda: ";")
    mails.price.Categories = "Blue; Plan A, B"
    outlook.tag(ws, log=quiet)
    assert mails.price.Categories == "Blue; Plan A, B; KB"


def test_kbmails_own_categories_are_not_exported(ws, box, mails):
    outlook.tag(ws, log=quiet)
    outlook.export_mail(ws, force=True, log=quiet)
    assert {tuple(r["categories"]) for r in message_index(ws).all()} == {("Blue", "Project")}


def test_sync_sets_the_categories_when_it_is_switched_on(ws, mails, capsys):
    assert _run(ws, "sync") == 0 and _categories(mails)["price"] == ""
    ws = _set(ws, tag=True)
    assert _run(ws, "sync", "--no-export") == 0 and _categories(mails)["price"] == ""
    mails.reply.readonly = True
    assert _run(ws, "sync", "--skip-export-within", "9") == 1  # no export, but Outlook may be used
    assert _categories(mails)["price"] == "KB"
    assert ws.last_run("sync")["problems"][0]["step"] == "Outlook categories"


# ---------------------------------------------------------------- kb add


def _state(ws, subject):
    rec = next(r for r in message_index(ws).all() if r["subject"] == subject)
    return kb.where(ws).get(rec["id"])


def test_adding_the_mail_that_is_selected_in_outlook(ws, box, mails, capsys):
    ws = _set(ws, tag=True)
    box.selected += [mails.lunch, box.receive("In a folder kbmail does not export", "E", 5, "Projects")]
    assert _run(ws, "kb", "add") == 0
    out = capsys.readouterr().out
    assert "Lunch: added" in out and "does not export: added" in out and "/kb-wiki-ingest" in out
    assert [m.Categories for m in box.selected] == ["Blue, Project, KB queued"] * 2  # visible at once
    queue = ws.path(wiki.QUEUE).read_text(encoding="utf-8")
    assert "_lunch_" in queue and "raw/email/general/" in queue  # nobody has said which area the other one is

    _ingest(ws, "Lunch")
    capsys.readouterr()
    assert _run(ws, "kb", "add") == 0
    out = capsys.readouterr().out
    assert "Lunch: already in the wiki" in out and "does not export: already selected" in out


def test_adding_by_id(ws, mails, capsys):
    ids = {r["subject"]: r["id"] for r in message_index(ws).all()}
    assert _run(ws, "kb", "add", ids["Unlabeled"], "m0123456789a") == 1
    assert "unknown message or thread id: m0123456789a" in capsys.readouterr().err
    assert _state(ws, "Unlabeled") == "selected"
    thread = next(r["thread_id"] for r in message_index(ws).all() if r["subject"] == "Lunch")
    assert _run(ws, "kb", "add", thread) == 0 and _state(ws, "Lunch") == "selected"


def test_a_conversation_is_added_once_and_as_a_whole(ws, box, mails, capsys):
    a, b, c = (box.receive(f"Offer {n}", "F", 9 - n) for n in range(3))
    _export(ws)
    capsys.readouterr()
    box.selected += [a, b]
    assert _run(ws, "kb", "add") == 0
    assert "Offer 1: added, with 1 more message(s) of the conversation" in capsys.readouterr().out
    assert {_state(ws, m.Subject) for m in (a, b, c)} == {"selected"}


def test_what_the_user_added_stays_when_copilot_decides_again(ws, box, mails):
    ids = {r["subject"]: r["id"] for r in message_index(ws).all()}
    _run(ws, "kb", "add", ids["Lunch"])
    box.receive("RE: Lunch", "C", 4)
    _export(ws)
    _copilot(ws, Lunch="skip")
    assert _state(ws, "Lunch") == "selected"
    box.receive("RE: Lunch, menu", "C", 3)
    _export(ws)
    _copilot(ws, Lunch=["RE: Lunch, menu"])  # it may leave out other messages of the conversation
    assert [_state(ws, s) for s in ("Lunch", "RE: Lunch", "RE: Lunch, menu")] == ["selected", None, "selected"]


def test_adding_a_message_that_copilot_left_out_of_a_selected_conversation(ws, box):
    for n, subject in enumerate(("Plan", "Plan: thanks", "Plan: numbers")):
        box.receive(subject, "G", 9 - n)
    _export(ws)
    _copilot(ws, Plan=["Plan"])
    ids = {r["subject"]: r["id"] for r in message_index(ws).all()}
    assert _run(ws, "kb", "add", ids["Plan: numbers"]) == 0
    assert [_state(ws, s) for s in ("Plan", "Plan: thanks", "Plan: numbers")] == ["selected", None, "selected"]
    raw = next(ws.path("raw/email").rglob("*.md")).read_text(encoding="utf-8")
    assert "About Plan: numbers." in raw and "About Plan: thanks." not in raw


def test_adding_without_a_selection_says_what_to_do(ws, mails, capsys):
    assert _run(ws, "kb", "add") == 1
    assert "No mail is selected in Outlook" in capsys.readouterr().err
