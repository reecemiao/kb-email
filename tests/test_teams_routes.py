"""Teams chats without any API: pasted chat text, meeting transcripts."""

from datetime import datetime, timedelta

import pytest

from kbmail import teams
from kbmail.convert import file_to_markdown, vtt_to_markdown
from kbmail.importers import import_eml
from kbmail.records import message_index, read_message
from kbmail.workspace import Workspace

quiet = lambda *a, **k: None


def test_parse_pasted_chat_formats():
    fb = datetime(2026, 10, 27, 12, 0).astimezone()
    bracket = (
        "[10/27/2026 9:30 AM] Sarah Tanaka: Freeze starts on 11/14\n"
        "[10/27/2026 9:32 AM] Taro Yamada\nOK.\nRollback at 2%."
    )
    m = teams.parse_pasted_chat(bracket, fb)
    assert [x["name"] for x in m] == ["Sarah Tanaka", "Taro Yamada"]
    assert m[1]["text"] == "OK.\nRollback at 2%." and m[0]["time"].startswith("2026-10-27T09:30")
    new_teams = "Sarah Tanaka\n10/27 9:30 AM\nFreeze starts on 11/14\n\nTaro Yamada\n9:32 AM\nOK"
    m = teams.parse_pasted_chat(new_teams, fb)
    assert [(x["name"], x["text"]) for x in m] == [("Sarah Tanaka", "Freeze starts on 11/14"), ("Taro Yamada", "OK")]
    iso = "[2026/10/27 9:30] Hanako Sato: Checked the billing cutover\n[2026-10-27 1:05 PM] Taro Yamada: Thanks"
    m = teams.parse_pasted_chat(iso, fb)
    assert m[0]["name"] == "Hanako Sato" and m[1]["time"].startswith("2026-10-27T13:05")
    zh = "[2026年10月27日 上午 9:30] Hanako Sato: Checked the cutover\n[2026/10/27 下午1:05] Taro Yamada: Thanks"
    m = teams.parse_pasted_chat(zh, fb)
    assert m[0]["time"].startswith("2026-10-27T09:30") and m[1]["time"].startswith("2026-10-27T13:05")
    plain = teams.parse_pasted_chat("just some notes\nwithout headers", fb)
    assert len(plain) == 1 and plain[0]["name"] == "(unknown)"


def test_import_text_links_speakers_to_mail_contacts(ws, mailbox, tmp_path):
    import_eml(ws, [str(mailbox)], log=quiet)  # Sarah Tanaka <sarah@contoso.com> is known from mail
    f = tmp_path / "Payment cut-over.txt"
    f.write_text("[10/27/2026 9:30 AM] Sarah Tanaka: Freeze starts on 11/14\n", encoding="utf-8")
    r = teams.import_text(ws, [str(f)], log=quiet)
    assert r == {"messages": 1, "new": 1, "records": 1}
    rec = next(x for x in message_index(ws).all() if x["source"] == "teams")
    assert rec["subject"] == "Payment cut-over" and rec["from"]["email"] == "sarah@contoso.com"
    teams.import_text(ws, [str(f)], log=quiet)  # re-importing the same paste is a no-op
    assert read_message(ws, rec)[1].count("Freeze starts") == 1


def test_vtt_transcript_to_markdown(tmp_path):
    vtt = (
        "WEBVTT\n\n1\n00:00:01.000 --> 00:00:04.000\n<v Sarah Tanaka>Let's review the cut-over.</v>\n\n"
        "2\n00:00:04.500 --> 00:00:06.000\n<v Sarah Tanaka>Freeze is 11/14.</v>\n\n"
        "3\n00:00:06.500 --> 00:00:08.000\n<v Taro Yamada>Agreed.</v>\n"
    )
    md = vtt_to_markdown(vtt)
    assert md.count("**Sarah Tanaka**") == 1 and "**Taro Yamada** (00:00:06):" in md and "Freeze is 11/14." in md
    p = tmp_path / "meeting.vtt"
    p.write_text(vtt, encoding="utf-8")
    assert file_to_markdown(p)[0] == md


# The chat list's screen-reader labels: one long line in the copy.
LABELS = (
    "Unread messageLast messageGroup chatMeeting chatChatPersonal at mentionEveryone at mention"
    "ImportantUrgentDraftDraftMutedMeeting in progressMeet now in progressYou can't send messag"
    "es because you are not a member of the chat.You cannot send messages to this botPrivateSha"
    "redHas context menuChannel at mentionTeam at mentionPersonal at mentionUnreadUnreadMeeting"
    " in progressUnreadChannelTeamHas pinned messagesSee moreCommunityTemporarily shownHas cont"
    "ext menuBadged chatBadged chats"
)

# What Ctrl+A, Ctrl+C in a new-Teams chat copies (layout from a real copy; names and text replaced).
WINDOW = """1 chat with new messages
Has context menu
Chat




Unread
Chats
Meeting chats
{labels}
Has context menu
Ken Ito

Chat

Shared

Recap

Has context menu




Message List
but copilot helped to outline the relations... by Taro Yamada
11/24 5:58 PM
Taro Yamada

but copilot helped to outline the relationships

sure. copilot will help you in future. wait... by Ken Ito
Ken Ito
11/24 6:00 PM

sure. copilot will help you in future. wait for that to go live


❤️
1 Heart reaction.

image by Ken Ito
Ken Ito
11/25 11:19 AM

image

Hi Ken, here is the original drawio file. ... by Taro Yamada, has an attachment.
11/25 11:25 AM
Taro Yamada

Hi Ken, here is the original drawio file.
The flow was reviewed by Ken Ito
settlement-flow.drawio
""".replace("{labels}", LABELS)
THU = datetime(2026, 12, 3, 10, 0).astimezone()  # the day of the copy


def test_parse_ctrl_a_copy_of_a_teams_chat():
    title, msgs = teams.parse_teams_window(WINDOW, THU)
    assert title == "Ken Ito"
    assert [(m["name"], m["time"][:16]) for m in msgs] == [
        ("Taro Yamada", "2026-11-24T17:58"),
        ("Ken Ito", "2026-11-24T18:00"),
        ("Ken Ito", "2026-11-25T11:19"),
        ("Taro Yamada", "2026-11-25T11:25"),
    ]
    assert msgs[0]["text"] == "but copilot helped to outline the relationships"
    assert msgs[1]["text"] == "sure. copilot will help you in future. wait for that to go live"  # reaction gone
    assert msgs[2]["text"] == "image"
    # A line ending in "by <someone>" inside a message doesn't start a new one.
    assert msgs[3]["text"].splitlines() == [
        "Hi Ken, here is the original drawio file.",
        "The flow was reviewed by Ken Ito",
        "settlement-flow.drawio",
    ]
    assert teams.parse_teams_window("[10/27/2026 9:30 AM] Ken: hi", THU) == (None, [])  # not this format


def test_relative_teams_timestamps():
    assert teams._parse_ts("Yesterday 9:05 AM", THU).isoformat()[:16] == "2026-12-02T09:05"
    assert teams._parse_ts("Monday 3:15 PM", THU).isoformat()[:16] == "2026-11-30T15:15"
    assert teams._parse_ts("4:40 PM", THU).isoformat()[:16] == "2026-12-03T16:40"
    jan = datetime(2027, 1, 2, 9, 0).astimezone()
    assert teams._parse_ts("12/30 5:00 PM", jan).isoformat()[:16] == "2026-12-30T17:00"  # last year's


def test_copying_a_chat_again_adds_only_new_messages(ws, mailbox):
    import_eml(ws, [str(mailbox)], log=quiet)  # me = Taro Yamada <taro@contoso.com>
    lines = []
    r = teams.import_chat_text(ws, WINDOW, THU, log=lines.append)
    assert (r["title"], r["messages"], r["new"], r["days"]) == ("Ken Ito", 4, 4, 2)
    recs = sorted((x for x in message_index(ws).all() if x["source"] == "teams"), key=lambda x: x["date"])
    assert [x["subject"] for x in recs] == ["Ken Ito", "Ken Ito"] and recs[0]["from"]["name"] == "Ken Ito"

    # Two days later the same chat is copied again: Teams now shows weekday names for those days,
    # and there is one new message. Only that one is added.
    later = WINDOW
    for old, rel in (("11/24 ", "Tuesday "), ("11/25 ", "Wednesday ")):
        later = later.replace(old, rel)
    later += "\nfound it, thanks... by Ken Ito\nKen Ito\nYesterday 9:05 AM\n\nfound it, thanks\n"
    friday = datetime(2026, 11, 27, 10, 0).astimezone()
    r = teams.import_chat_text(ws, later, friday, log=lines.append)
    assert (r["messages"], r["new"]) == (5, 1) and "4 already imported" in lines[-1]
    assert len([x for x in message_index(ws).all() if x["source"] == "teams"]) == 3
    assert teams.import_chat_text(ws, later, friday, log=quiet)["new"] == 0  # copying it a third time: nothing


def test_duplicates_already_stored_are_removed(ws):
    import json

    teams.import_chat_text(ws, WINDOW, THU, log=quiet)
    raw = next(ws.path("data/messages/teams/_raw").rglob("2026-11-24.json"))
    stored = json.loads(raw.read_text(encoding="utf-8"))
    dup = dict(next(iter(stored.values())))
    stored["p-older-import"] = {**dup, "id": "p-older-import", "text": dup["text"] + "  "}  # same message, other id
    raw.write_text(json.dumps(stored), encoding="utf-8")
    lines = []
    r = teams.import_chat_text(ws, WINDOW, THU, log=lines.append)
    assert r["removed"] == 1 and "removed 1 duplicate(s)" in lines[-1]
    assert len(json.loads(raw.read_text(encoding="utf-8"))) == 2


def test_paste_reads_the_clipboard(ws, monkeypatch):
    monkeypatch.setattr(teams, "read_clipboard", lambda: WINDOW)
    r = teams.paste(ws, dry_run=True, log=quiet)
    assert (r["messages"], r["new"]) == (4, 4) and not ws.path("data/messages/teams/_raw").exists()
    assert teams.paste(ws, log=quiet)["new"] == 4
    assert teams.paste(ws, log=quiet)["new"] == 0
    monkeypatch.setattr(teams, "read_clipboard", lambda: "   ")
    with pytest.raises(RuntimeError, match="Ctrl\\+A"):
        teams.paste(ws, log=quiet)


# ---------------------------------------------------------------- 5 November: 11/05 or 05/11

COPIED = datetime(2026, 12, 25, 10, 0).astimezone()


def _window(*stamps):
    rows = [f"message {n} by Ken Ito\nKen Ito\n{ts}\nmessage {n}\n" for n, ts in enumerate(stamps)]
    return "Ken Ito\nChat\nMessage List\n" + "\n".join(rows)


def _import(ws, *stamps, later=0):
    """Import a copy with these timestamps; returns the days that are stored, and the notes printed."""
    lines = []
    teams.import_chat_text(ws, _window(*stamps), COPIED + timedelta(hours=later), log=lines.append)
    return sorted(r["date"][:16] for r in message_index(ws).all()), lines[1:]


@pytest.mark.parametrize(
    "stamps, days",
    [
        (["24/11 17:58"], ["2026-11-24T17:58"]),
        (["24/11/2025 5:58 pm"], ["2025-11-24T17:58"]),
        (["05/11 09:00", "24/11 17:58"], ["2026-11-05T09:00", "2026-11-24T17:58"]),  # 24/11 settles it for both
        (["11/05 9:00 AM", "11/24 5:58 PM"], ["2026-11-05T09:00", "2026-11-24T17:58"]),
        (["11/12 23:00", "Yesterday 09:05"], ["2026-12-11T23:00", "2026-12-24T09:05"]),  # no US English
        (["12/11 11:00 PM"], ["2026-12-11T23:00"]),
        (["29/02 10:00"], ["2024-02-29T10:00"]),
    ],
)
def test_dates_with_the_day_first_and_importing_them_twice(ws, stamps, days):
    assert _import(ws, *stamps)[0] == days
    assert _import(ws, *stamps, later=3)[0] == days  # it used to be the time of the copy, so everything came twice


def test_a_guessed_date_order_is_said_and_can_be_set(ws):
    days, notes = _import(ws, "05/11 09:00")
    assert days == ["2026-11-05T09:00"] and "read as 5 November" in notes[0]
    assert "teams.day_first: false" in notes[0]
    assert _import(ws, "24/11 09:00")[1] == [] == _import(ws, "11/11 09:00")[1]  # nothing to guess

    p = ws.path("kbmail.yaml")
    p.write_text(p.read_text(encoding="utf-8") + "teams:\n  day_first: false\n", encoding="utf-8")
    days, notes = _import(Workspace(ws.root), "06/11 09:00")
    assert "2026-06-11T09:00" in days and notes == []


def test_other_date_forms_in_saved_copies():
    def times(text):
        return [m["time"][:16] for m in teams.parse_pasted_chat(text, COPIED)]

    assert times("[24/11/2026 17:58] Ken: hi\n[25/11/2026 08:01] Mia: ho") == ["2026-11-24T17:58", "2026-11-25T08:01"]
    assert times("Ken\n10月27日 下午 1:05\nhi") == ["2026-10-27T13:05"]
    # Impossible dates are no timestamps: the lines belong to the message.
    (m,) = teams.parse_pasted_chat("[11/24/2026 9:30 AM] Ken: Results\nScore\n45/60 10:00\nfine", COPIED)
    assert m["text"] == "Results\nScore\n45/60 10:00\nfine"


def test_an_earlier_message_renames_the_file_of_the_day(ws):
    whole = _window("11/24 9:00 AM", "11/24 5:58 PM")
    start = whole.index("message 0 by"), whole.index("message 1 by")
    teams.import_chat_text(ws, whole[: start[0]] + whole[start[1] :], COPIED, log=quiet)
    (first,) = ws.path("data/messages/teams").rglob("*_m*.md")
    teams.import_chat_text(ws, whole, COPIED, log=quiet)  # scrolled up before copying
    (rec,) = message_index(ws).all()
    assert [p.name[:13] for p in ws.path("data/messages/teams").rglob("*_m*.md")] == ["20261124-0900"]
    assert not first.exists() and read_message(ws, rec)[1].count("message") == 2
