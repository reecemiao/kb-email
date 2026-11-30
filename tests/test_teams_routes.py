"""Teams chats without Graph sign-in: Power Automate flow files in OneDrive, pasted text, transcripts."""

import json
from datetime import datetime

import pytest

from kbmail import teams
from kbmail.convert import file_to_markdown, vtt_to_markdown
from kbmail.importers import import_eml
from kbmail.records import message_index, read_message

quiet = lambda *a, **k: None

GROUP_ID = "19:abc@thread.v2"


def msg(mid, when, uid, name, html, chat_id=None):
    m = {
        "id": mid,
        "messageType": "message",
        "createdDateTime": when,
        "lastModifiedDateTime": when,
        "from": {"user": {"id": uid, "displayName": name}},
        "body": {"contentType": "html", "content": html},
        "attachments": [],
    }
    if chat_id:
        m["chatId"] = chat_id
    return m


def test_import_given_file_leaves_it_in_place(ws, tmp_path):
    saved = tmp_path / "one-flow-file.json"
    saved.write_text(
        json.dumps(
            {"value": [msg("9", "2026-10-26T05:00:00Z", "u9", "Ken", "<div>Vendor SLA is 99.9%</div>", "19:x")]}
        ),
        encoding="utf-8",
    )
    r = teams.import_graph_json(ws, [str(saved)], log=quiet)
    assert r["messages"] == 1 and saved.exists()  # files outside teams.import_dir are left in place


def write_flow_file(folder, name, chat, messages, members=None):
    """What the Power Automate flow in docs/teams.md writes: one file per active chat per run."""
    folder.mkdir(parents=True, exist_ok=True)
    data = {"chat": chat, "messages": messages}
    if members is not None:
        data["members"] = members
    (folder / name).write_text(json.dumps(data), encoding="utf-8")


def test_power_automate_folder_route(ws, mailbox, tmp_path, monkeypatch):
    import_eml(ws, [str(mailbox)], log=quiet)  # names -> addresses: Sarah Tanaka <sarah@contoso.com>, me = Taro
    onedrive = tmp_path / "OneDrive - Contoso"
    monkeypatch.setenv("KB_ONEDRIVE", str(onedrive))
    ws.config["teams"]["import_dir"] = "$KB_ONEDRIVE/kb-teams"
    folder = onedrive / "kb-teams"
    # "List chats" items carry no chatType and no members; 1:1 chats have no topic either.
    one_on_one = {"id": "19:dm@unq.gbl.spaces", "topic": None, "lastUpdatedDateTime": "2026-10-27T02:00:00Z"}
    group = {"id": GROUP_ID, "topic": "Payment cut-over", "lastUpdatedDateTime": "2026-10-27T03:00:00Z"}
    dm_id = one_on_one["id"]
    dm = [
        msg("d1", "2026-10-27T01:00:00Z", "u1", "Sarah Tanaka", "<p>Can you check the refund job?</p>", dm_id),
        msg("d2", "2026-10-27T01:02:00Z", "u2", "Taro Yamada", "<p>On it</p>", dm_id),
        {**msg("d3", "2026-10-27T01:03:00Z", "u1", "Sarah Tanaka", "x", dm_id), "messageType": "systemEventMessage"},
    ]
    write_flow_file(folder, "20261027-020000-a.json", one_on_one, dm)
    members = {"value": [{"displayName": "Hanako Sato", "email": "hanako@contoso.com", "userId": "u3"}]}
    grp = [msg("g1", "2026-10-27T02:30:00Z", "u3", "Hanako Sato", "<p>Freeze moved to 11/15</p>", GROUP_ID)]
    write_flow_file(folder, "20261027-030000-b.json", group, grp, members)

    r = teams.import_graph_json(ws, log=quiet)  # what `kbmail sync` runs with sync.teams: true
    assert r == {"messages": 3, "records": 2, "chats": 2}  # the system event is skipped
    recs = {x["subject"]: x for x in message_index(ws).all() if x["source"] == "teams"}
    assert set(recs) == {"Chat with Sarah Tanaka", "Payment cut-over"}  # me (Taro) left out of the title
    assert recs["Chat with Sarah Tanaka"]["from"] == {"name": "Sarah Tanaka", "email": "sarah@contoso.com"}
    assert recs["Payment cut-over"]["from"]["email"] == "hanako@contoso.com"  # from the flow's member list
    assert "refund job" in read_message(ws, recs["Chat with Sarah Tanaka"])[1]
    # Imported files move aside inside the OneDrive folder; the next run's overlap merges by message id.
    assert not list(folder.glob("*.json")) and len(list((folder / "_imported").glob("*.json"))) == 2
    write_flow_file(folder, "20261027-040000-c.json", one_on_one, dm)
    teams.import_graph_json(ws, log=quiet)
    assert sum(1 for x in message_index(ws).all() if x["source"] == "teams") == 2
    assert read_message(ws, recs["Chat with Sarah Tanaka"])[1].count("refund job") == 1


def test_missing_folder_says_where_to_point_it(ws, tmp_path):
    ws.config["teams"]["import_dir"] = str(tmp_path / "not-synced-yet")
    with pytest.raises(RuntimeError, match="OneDrive folder"):
        teams.import_graph_json(ws)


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
    assert r == {"messages": 1, "records": 1}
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
