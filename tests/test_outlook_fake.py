"""Exercise the pywin32 exporter against a minimal fake of the Outlook object model."""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import yaml

from kbmail import assist, outlook, people
from kbmail.cli import main
from kbmail.labels import load_labels, save_labels, set_label
from kbmail.records import calendar_index, message_index, read_message
from kbmail.status import collect
from kbmail.workspace import Workspace
from tests.conftest import CORP_ZOOM_BLOCK

quiet = lambda *a, **k: None


class Coll:
    def __init__(self, items):
        self._items = list(items)

    @property
    def Count(self):
        return len(self._items)

    def Item(self, i):
        if isinstance(i, str):
            return next(x for x in self._items if x.Name == i)
        return self._items[i - 1]


class Items(Coll):
    def __init__(self, items, key="ReceivedTime"):
        super().__init__(items)
        self.IncludeRecurrences = False
        self._pos = 0

    def Sort(self, prop, desc=False):
        key = prop.strip("[]")
        self._items.sort(key=lambda x: getattr(x, key), reverse=desc)

    def Restrict(self, _query):
        raise RuntimeError("locale says no")  # forces the fallback path

    def GetFirst(self):
        self._pos = 0
        return self.GetNext()

    def GetNext(self):
        if self._pos >= len(self._items):
            return None
        self._pos += 1
        return self._items[self._pos - 1]


class PA:
    def __init__(self, props):
        self.props = props

    def GetProperty(self, name):
        if name not in self.props:
            raise KeyError(name)
        return self.props[name]


class Recip:
    def __init__(self, name, email, typ=1):
        self.Name, self.Address, self.Type = name, email, typ
        self.PropertyAccessor = PA({outlook.PR_SMTP_ADDRESS: email})


class Att:
    def __init__(self, name, data, cid=""):
        self.FileName, self.Type, self._data = name, 1, data
        self.Size = len(data)
        self.PropertyAccessor = PA({outlook.PR_ATTACH_CONTENT_ID: cid} if cid else {})

    def SaveAsFile(self, path):
        with open(path, "wb") as f:
            f.write(self._data)


class Mail:
    Class = 43

    def __init__(self, subject, when, sender, to, body, msgid, html="", atts=(), conv="conv1"):
        self.Subject, self.ReceivedTime, self.Body, self.HTMLBody = subject, when, body, html
        self.BodyFormat = 2 if html else 1
        self.SenderName, self.SenderEmailAddress, self.SenderEmailType = sender[0], sender[1], "SMTP"
        self.Recipients = Coll([Recip(n, e) for n, e in to])
        self.Attachments = Coll(atts)
        self.EntryID = "EID-" + msgid
        self.PropertyAccessor = PA({outlook.PR_INTERNET_MESSAGE_ID: msgid})
        self.ConversationID, self.ConversationTopic = conv, subject
        self.Importance, self.Categories, self.MessageClass = 1, "Blue, Project", "IPM.Note"


class Appt:
    def __init__(self, subject, start, attendees):
        self.Subject, self.Start, self.End = subject, start, start + timedelta(hours=1)
        self.Location, self.Body = (
            "Room 1",
            "Agenda\n" + "_" * 30 + "\nJoin the meeting now\nteams.microsoft.com/x\n" + "_" * 30,
        )
        self.Recipients = Coll([Recip(n, e) for n, e in attendees])
        self.GlobalAppointmentID, self.EntryID = "G-" + subject, "E-" + subject
        self.IsRecurring, self.ResponseStatus, self.Categories = False, 3, ""

    def GetOrganizer(self):
        raise RuntimeError("no organizer")


class Folder:
    def __init__(self, name, items, sub=()):
        self.Name, self.FolderPath, self.StoreID = name, "\\\\me@contoso.com\\" + name, "STORE"
        self.Items = items
        self.Folders = Coll(sub)
        self.DefaultItemType = 0


class NS:
    def __init__(self, inbox, sent, cal):
        self.f = {6: inbox, 5: sent, 9: cal}

    def GetDefaultFolder(self, n):
        return self.f[n]


def _now():
    return datetime.now().replace(microsecond=0)


def _fake_ns():
    now = _now()
    html = '<p>Plan</p><img src="cid:logo1"><table><tr><td>a</td></tr></table>'
    inbox_items = [
        Mail(
            "Plan",
            now - timedelta(days=1),
            ("Sarah", "sarah@contoso.com"),
            [("Taro", "taro@contoso.com")],
            "Plan body",
            "<a@x>",
            html,
            [Att("logo.png", b"x" * 9000, "logo1"), Att("spec.txt", b"spec")],
        ),
        Mail(
            "Old", now - timedelta(days=40), ("Bob", "bob@contoso.com"), [("Taro", "taro@contoso.com")], "old", "<b@x>"
        ),
    ]
    sub = Folder(
        "Inbox\\Sub",
        Items(
            [
                Mail(
                    "In sub",
                    now - timedelta(hours=5),
                    ("Ken", "ken@x.com"),
                    [("Taro", "taro@contoso.com")],
                    "sub",
                    "<s@x>",
                )
            ]
        ),
    )
    inbox = Folder("Inbox", Items(inbox_items), [sub])
    sent = Folder(
        "Sent Items",
        Items(
            [
                Mail(
                    "RE: Plan",
                    now - timedelta(hours=10),
                    ("Taro", "taro@contoso.com"),
                    [("Sarah", "sarah@contoso.com")],
                    "ok",
                    "<c@x>",
                )
            ]
        ),
    )
    cal = Folder(
        "Calendar",
        Items(
            [
                Appt("Old sync", now - timedelta(days=60), []),
                Appt("Weekly", now + timedelta(days=1), [("Sarah", "sarah@contoso.com")]),
                Appt("Far future", now + timedelta(days=90), []),
            ]
        ),
    )
    return NS(inbox, sent, cal)


def test_export_mail_delta_and_calendar(ws, monkeypatch):
    ns = _fake_ns()
    monkeypatch.setattr(outlook, "connect", lambda: ns)
    s = outlook.export_mail(ws, days=30, log=quiet)
    assert s["exported"] == 2  # old mail outside window, subfolder skipped by default
    idx = message_index(ws)
    recs = {r["subject"]: r for r in idx.all()}
    assert recs["RE: Plan"]["direction"] == "sent" and recs["Plan"]["direction"] == "received"
    assert recs["Plan"]["thread_id"] == recs["RE: Plan"]["thread_id"]
    meta, body = read_message(ws, recs["Plan"])
    assert meta["categories"] == ["Blue", "Project"]
    att = {a["name"]: a for a in meta["attachments"]}
    assert att["logo.png"]["inline"] is True and att["spec.txt"]["inline"] is False
    assert ws.path(att["spec.txt"]["file"]).read_bytes() == b"spec"
    assert ws.path(meta["html_file"]).exists()

    # delta: second run without --days exports nothing new, and new mail is picked up
    assert outlook.export_mail(ws, log=quiet)["exported"] == 0
    ns.f[6].Items._items.append(
        Mail("New", _now(), ("Sarah", "sarah@contoso.com"), [("Taro", "taro@contoso.com")], "new", "<n@x>")
    )
    assert outlook.export_mail(ws, log=quiet)["exported"] == 1
    # subfolders on request
    assert outlook.export_mail(ws, days=30, include_subfolders=True, log=quiet)["exported"] == 1

    c = outlook.export_calendar(ws, days=30, log=quiet)
    assert c["events"] == 1
    ev = calendar_index(ws).all()[0]
    assert ev["subject"] == "Weekly" and ev["attendees"][0]["email"] == "sarah@contoso.com"
    body = ws.path(ev["path"]).read_text(encoding="utf-8")
    assert "join info removed" in body and "teams.microsoft.com" not in body


def test_export_log_names_folder_and_type(ws, monkeypatch):
    ns = _fake_ns()
    monkeypatch.setattr(outlook, "connect", lambda: ns)
    lines: list[str] = []
    outlook.export_mail(ws, days=30, include_subfolders=True, log=lines.append)
    outlook.export_calendar(ws, days=30, log=lines.append)
    text = "\n".join(lines)
    for name in ("Inbox", "Inbox\\Sub", "Sent Items"):
        assert f'Exporting email folder "{name}" [me@contoso.com]' in text
        assert f'Done email folder "{name}" [me@contoso.com]:' in text
    assert 'Exporting calendar folder "Calendar" [me@contoso.com]' in text
    assert 'Done calendar folder "Calendar" [me@contoso.com]: 1 event(s)' in text


def test_com_dt_reinterprets_wall_clock():

    v = datetime(2026, 10, 1, 9, 30, tzinfo=UTC)  # what pywin32 hands back for 09:30 local
    out = outlook.com_dt(v)
    assert (out.hour, out.minute) == (9, 30) and out.tzinfo is not None
    assert outlook.com_dt(datetime(4501, 1, 1)) is None


def test_meeting_responses_without_comment_are_skipped(ws, monkeypatch):
    now = _now()
    empty = Mail(
        "Accepted: Weekly",
        now - timedelta(hours=3),
        ("Sarah", "sarah@contoso.com"),
        [("Taro", "taro@contoso.com")],
        "\r\nINTERNAL\r\n",
        "<r1@x>",
        conv="weekly",
    )
    empty.Class, empty.MessageClass = 56, "IPM.Schedule.Meeting.Resp.Pos"
    thanks = Mail(
        "Accepted: Weekly",
        now - timedelta(hours=2),
        ("Ken", "ken@x.com"),
        [("Taro", "taro@contoso.com")],
        "Thanks!\n\n-----Original Appointment-----\nFrom: Taro\nWhen: Monday\nAgenda",
        "<r2@x>",
        conv="weekly",
    )
    thanks.Class, thanks.MessageClass = 56, "IPM.Schedule.Meeting.Resp.Pos"
    declined = Mail(
        "Declined: Weekly",
        now - timedelta(hours=1),
        ("Bob", "bob@contoso.com"),
        [("Taro", "taro@contoso.com")],
        "On leave this week, please send me the notes.\nINTERNAL",
        "<r3@x>",
        conv="weekly",
    )
    declined.Class, declined.MessageClass = 55, "IPM.Schedule.Meeting.Resp.Neg"
    appt = Appt("Weekly", now + timedelta(days=1), [("Sarah", "sarah@contoso.com"), ("Bob", "bob@contoso.com")])
    appt.Recipients._items[0].MeetingResponseStatus = 3
    appt.Recipients._items[1].MeetingResponseStatus = 4
    ns = NS(
        Folder("Inbox", Items([empty, thanks, declined])),
        Folder("Sent Items", Items([])),
        Folder("Calendar", Items([appt])),
    )
    monkeypatch.setattr(outlook, "connect", lambda: ns)
    s = outlook.export_mail(ws, days=30, log=quiet)
    assert s["exported"] == 1 and s["skipped_notices"] == 2
    (rec,) = message_index(ws).all()
    assert rec["subject"] == "Declined: Weekly"  # it has a comment: kept
    outlook.export_calendar(ws, days=30, log=quiet)
    att = {a["email"]: a.get("response") for a in calendar_index(ws).all()[0]["attendees"]}
    assert att == {"sarah@contoso.com": "accepted", "bob@contoso.com": "declined"}

    # Responses exported before (setting off) are labeled `others` instead of going to Copilot.
    ws.config["outlook"]["skip_meeting_responses"] = False
    assert outlook.export_mail(ws, days=30, log=quiet)["exported"] == 2
    ws.config["outlook"]["skip_meeting_responses"] = True
    from kbmail.labels import load_labels, prepare_batches

    prepare_batches(ws, log=quiet)
    labels = load_labels(ws)
    noise = [m for m, v in labels.items() if v["source"] == "noise"]
    assert len(noise) == 2 and all(labels[m]["labels"] == ["others"] for m in noise)
    batch = ws.path("work/labeling/batch_001.md").read_text(encoding="utf-8")
    assert "Declined: Weekly" in batch and "Accepted: Weekly" not in batch


def test_cancellations_without_a_note_are_skipped_and_join_info_is_not_exported(ws, monkeypatch):
    now, zoom = _now(), CORP_ZOOM_BLOCK.replace("\n", "\r\n")
    me, sarah = ("Taro", "taro@contoso.com"), [("Sarah", "sarah@contoso.com")]
    cancel = Mail("Canceled: Catchup on status", now - timedelta(hours=3), me, sarah, zoom, "<x1@x>", conv="c1")
    moved = Mail(
        "Canceled: Design review", now - timedelta(hours=2), me, sarah, "Moving to next week.\r\n\r\n" + zoom, "<x2@x>"
    )
    for item in (cancel, moved):
        item.Class, item.MessageClass = 54, "IPM.Schedule.Meeting.Canceled"
    invite = Mail(
        "Frame update", now - timedelta(hours=1), me, sarah, "Agenda: frame changes.\r\n\r\n" + zoom, "<x3@x>"
    )
    invite.Class, invite.MessageClass = 53, "IPM.Schedule.Meeting.Request"
    appt = Appt("Frame update", now + timedelta(days=1), sarah)
    appt.Body = "Agenda: frame changes.\r\n\r\n" + zoom
    appt.Location = "https://contoso.zoom.us/j/12345678901?pwd=AbCdEfGh12345"
    ns = NS(
        Folder("Inbox", Items([])),
        Folder("Sent Items", Items([cancel, moved, invite])),
        Folder("Calendar", Items([appt])),
    )
    monkeypatch.setattr(outlook, "connect", lambda: ns)

    s = outlook.export_mail(ws, days=30, log=quiet)
    assert s["exported"] == 2 and s["skipped_notices"] == 1
    bodies = {r["subject"]: read_message(ws, r)[1] for r in message_index(ws).all()}
    assert set(bodies) == {"Canceled: Design review", "Frame update"}  # a note, or an invitation: kept
    assert "Moving to next week." in bodies["Canceled: Design review"]
    assert "Agenda: frame changes." in bodies["Frame update"]
    assert not any("zoom" in b.lower() or "424242" in b for b in bodies.values())
    outlook.export_calendar(ws, days=30, log=quiet)
    ev = calendar_index(ws).all()[0]
    assert ev["location"] == "Zoom"
    body = ws.path(ev["path"]).read_text(encoding="utf-8")
    assert "is_online: true" in body and "Agenda: frame changes." in body and "join info removed" in body
    assert "424242" not in body and "pwd=" not in body

    # Exported by an earlier version: the empty cancellation is labeled `others` instead of going to Copilot,
    # and the join block stays out of the batch.
    ws.config["outlook"].update(skip_meeting_responses=False, strip_join_info=False)
    assert outlook.export_mail(ws, days=30, force=True, log=quiet)["exported"] == 3
    ws.config["outlook"].update(skip_meeting_responses=True, strip_join_info=True)
    from kbmail.labels import load_labels, prepare_batches

    prepare_batches(ws, log=quiet)
    noise = {m: v for m, v in load_labels(ws).items() if v["source"] == "noise"}
    assert [v["reason"] for v in noise.values()] == ["meeting cancellation without a comment"]
    batch = ws.path("work/labeling/batch_001.md").read_text(encoding="utf-8")
    assert "Catchup on status" not in batch and "Design review" in batch and "Frame update" in batch
    assert "zoom" not in batch.lower() and "424242" not in batch


def _all_folders_ns():
    """Inbox (with a Projects subfolder and a calendar in it), Sent Items, Archive and Deleted Items."""
    ns = _fake_ns()
    inbox, sent = ns.f[6], ns.f[5]
    mail = ("Ken", "ken@x.com"), [("Taro", "taro@contoso.com")]
    archive = Folder(
        "Archive", Items([Mail("Archived", _now() - timedelta(hours=3), *mail, "a", "<ar@x>", conv="conv2")])
    )
    deleted = Folder("Deleted Items", Items([Mail("Trash", _now() - timedelta(hours=3), *mail, "t", "<tr@x>")]))
    private = Folder("Private calendar", Items([Mail("Not mail", _now() - timedelta(hours=3), *mail, "c", "<pc@x>")]))
    private.DefaultItemType = 1
    inbox.Folders._items.append(private)
    inbox.Parent = SimpleNamespace(Folders=Coll([inbox, sent, archive, deleted]))
    return ns


def _configure(ws, **sections):
    p = ws.path("kbmail.yaml")
    p.write_text(yaml.safe_dump(yaml.safe_load(p.read_text(encoding="utf-8")) | sections), encoding="utf-8")
    return Workspace(ws.root)


def test_sync_follows_the_settings_of_the_single_commands(ws, monkeypatch):
    monkeypatch.setattr(outlook, "connect", _all_folders_ns)
    ws = _configure(
        ws, outlook={"all_folders": True}, labeling={"limit": 3, "batch_size": 2}, kb={"select_batch_threads": 1}
    )
    assert main(["-w", str(ws.root), "sync"]) == 0
    subjects = {r["subject"] for r in message_index(ws).all()}
    assert subjects == {"Plan", "RE: Plan", "In sub", "Archived"}  # with subfolders, without Deleted Items
    batches = ws.load_json("state/label_batches.json")["open"].values()
    assert sorted(len(b["ids"]) for b in batches) == [1, 2]  # 3 of the 4 messages, 2 per batch

    labels = load_labels(ws)
    for rec in message_index(ws).all():
        set_label(labels, rec["id"], ["infra"], "confirmed", "user", 1.0, "test")
    save_labels(ws, labels)
    assert main(["-w", str(ws.root), "sync", "--no-export"]) == 0
    threads = {r["thread_id"] for r in message_index(ws).all()}
    assert len(ws.load_json("state/kb_select_batches.json")["open"]) == len(threads) > 1


def test_folder_on_the_command_line_beats_all_folders(ws, monkeypatch):
    monkeypatch.setattr(outlook, "connect", _all_folders_ns)
    ws = _configure(ws, outlook={"all_folders": True})
    assert main(["-w", str(ws.root), "export", "--folder", "sent", "--no-calendar"]) == 0
    assert {r["subject"] for r in message_index(ws).all()} == {"RE: Plan"}


def _one_folder_ns(*mails):
    empty = Folder("Sent Items", Items([]))
    return NS(Folder("Inbox", Items(list(mails))), empty, Folder("Calendar", Items([])))


def _mail(subject, **age):
    who = ("Dan", "dan@contoso.com"), [("Taro", "taro@contoso.com")]
    return Mail(subject, _now() - timedelta(**age), *who, "text", f"<{subject}@x>")


def test_half_an_emoji_does_not_stop_the_export(ws, monkeypatch):
    broken = _mail("cut off \ud83d", hours=2)
    broken.Body = "see you \ud83d"
    monkeypatch.setattr(outlook, "connect", lambda: _one_folder_ns(_mail("a", hours=1), broken, _mail("b", hours=3)))
    s = outlook.export_mail(ws, log=quiet)
    assert s["exported"] == 3 and s["failed"] == []
    rec = next(r for r in message_index(ws).all() if r["subject"].startswith("cut off"))
    assert read_message(ws, rec)[1].strip() == "see you \ufffd"


def test_a_mail_that_cannot_be_exported_is_reported_and_tried_again(ws, monkeypatch, capsys):
    write = outlook.write_message

    def refuses(ws, meta, body):
        if meta["subject"].startswith("damaged"):
            raise ValueError("cannot be saved")
        return write(ws, meta, body)

    bad = "damaged, password: hunter2secret"
    ns = _one_folder_ns(_mail("new", hours=1), _mail(bad, days=3), _mail("old", days=5))
    monkeypatch.setattr(outlook, "connect", lambda: ns)
    monkeypatch.setattr(outlook, "write_message", refuses)
    subjects = lambda: sorted(r["subject"] for r in message_index(ws).all())
    for _ in range(2):
        assert main(["-w", str(ws.root), "sync"]) == 1
        assert subjects() == ["new", "old"]
    assert "damaged" in capsys.readouterr().err
    warning = collect(Workspace(ws.root))["next"][0]
    assert "damaged" in warning and "hunter2secret" not in ws.path("state/runs.json").read_text(encoding="utf-8")

    monkeypatch.setattr(outlook, "write_message", write)
    assert main(["-w", str(ws.root), "sync"]) == 0  # three days old, but the window still reaches back to it
    assert subjects() == [bad, "new", "old"]


# ---------------------------------------------------------------- the calendar mirrors Outlook

SARAH = [("Sarah", "sarah@contoso.com")]


@pytest.fixture
def calendar(ws, monkeypatch):
    """Returns a function that exports the given events, and one that lists the events kbmail knows."""

    def export(*events, days=30):
        ns = NS(Folder("Inbox", Items([])), Folder("Sent Items", Items([])), Folder("Calendar", Items(events)))
        monkeypatch.setattr(outlook, "connect", lambda: ns)
        return outlook.export_calendar(ws, days=days, log=quiet)

    def known():
        events = calendar_index(ws).all()
        files = {ws.rel(p) for p in ws.path("data/calendar").rglob("*.md")}
        assert files == {e["path"] for e in events}  # no file is left behind either
        return [e["subject"] for e in events]

    return export, known


def _event(subject, attendees=SARAH, **ahead):
    return Appt(subject, _now() + timedelta(**ahead), attendees)


def test_moved_renamed_and_cancelled_meetings_leave_the_calendar(ws, calendar):
    export, known = calendar
    moved, renamed, cancelled = (_event(s, days=n) for n, s in enumerate(("Budget", "Design", "Weekly"), 1))
    deleted, past = _event("Vendor", hours=30), _event("Kick-off", days=-3)
    export(moved, renamed, cancelled, deleted, past)
    assert known() == ["Kick-off", "Budget", "Vendor", "Design", "Weekly"]
    assert people.build(ws, log=quiet)["sarah@contoso.com"]["meetings"] == 5

    moved.Start += timedelta(hours=5)
    renamed.Subject = "Design review"
    cancelled.Subject, cancelled.MeetingStatus = "Canceled: Weekly", 7  # stays in Outlook until somebody removes it
    assert export(moved, renamed, cancelled, past) == {"events": 3, "removed": 3}
    assert known() == ["Kick-off", "Budget", "Design review"]
    assert [m["subject"] for m in assist.triage(ws, log=quiet)["meetings"]] == ["Budget", "Design review"]
    assert people.build(ws, log=quiet)["sarah@contoso.com"]["meetings"] == 3


def test_events_outside_the_exported_window_are_kept(calendar):
    export, known = calendar
    old, soon = _event("Old", days=-20), _event("Soon", days=1)
    export(old, soon)
    export(soon, days=5)  # says nothing about what was 20 days ago
    assert known() == ["Old", "Soon"]
    export(soon)
    assert known() == ["Soon"]


def test_nothing_is_removed_when_the_calendar_could_not_be_read_completely(calendar, monkeypatch):
    export, known = calendar
    a, b = _event("A", days=1), _event("B", days=2)
    export(a, b)
    export()  # a new profile: not loaded yet
    assert known() == ["A", "B"]
    b.Start = None  # Outlook is busy and doesn't answer
    monkeypatch.setattr(Items, "Sort", quiet)
    export(a, b)
    assert known() == ["A", "B"]


def test_only_files_in_the_calendar_folder_are_deleted(ws, calendar):
    export, _ = calendar
    export(_event("A", days=1), _event("B", days=2))
    outside = ws.root.parent / "outside.md"
    outside.write_text("mine", encoding="utf-8")
    index = calendar_index(ws)
    for e, path in zip(index.all(), (outside.as_posix(), "data/calendar/../../wiki/index.md"), strict=True):
        e["path"] = path  # Copilot can edit the index, and what is in a mail can talk it into that
    index.save()
    export(_event("C", days=3))
    assert [e["subject"] for e in calendar_index(ws).all()] == ["C"]
    assert outside.exists() and ws.path("wiki/index.md").exists()


class BritishItems(Items):
    """Restrict() reads dates as Windows does with British settings: the day first, unless that is no date."""

    def Restrict(self, query):
        def read(text):
            try:
                return datetime.strptime(text, "%d/%m/%Y %I:%M %p")
            except ValueError:
                return datetime.strptime(text, "%m/%d/%Y %I:%M %p")

        start, end = map(read, re.findall("'(.*?)'", query))
        return BritishItems([x for x in self._items if start <= x.Start <= end])


@pytest.mark.parametrize("first", [datetime(2027, 1, 2, 9), datetime(2027, 3, 4, 9), datetime(2026, 12, 25, 9)])
def test_the_calendar_window_does_not_depend_on_regional_settings(first):
    items = BritishItems([Appt(str(n), first + timedelta(days=n), []) for n in range(-60, 90)])
    start, end = first.astimezone(), (first + timedelta(days=44)).astimezone()
    restricted, item = outlook._calendar_window(items, start, end)
    assert restricted is not items  # a calendar can go back many years
    found = []
    while item is not None:
        if start <= outlook.com_dt(item.Start) <= end:
            found.append(int(item.Subject))
        item = restricted.GetNext()
    assert found == list(range(45))
