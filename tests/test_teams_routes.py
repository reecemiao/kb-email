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
    assert r == {"messages": 3, "records": 2, "chats": 2, "skipped_chats": 0}  # the system event is skipped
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


def shared_file(att_id, name):
    """A file shared in a chat, as Graph (and the Teams connector) lists it on the message."""
    url = f"https://contoso-my.sharepoint.com/personal/sarah_contoso_com/Documents/Microsoft Teams Chat Files/{name}"
    return {"id": att_id, "contentType": "reference", "contentUrl": url, "name": name}


def test_chat_files_downloaded_by_the_flow_become_attachments(ws, tmp_path):
    folder = tmp_path / "kb-teams"
    ws.config["teams"]["import_dir"] = str(folder)
    m = msg("f1", "2026-10-27T01:00:00Z", "u1", "Sarah Tanaka", "<p>Plan attached</p>", GROUP_ID)
    m["attachments"] = [
        shared_file("att-1", "plan.docx"),
        shared_file("att-2", "notes.json"),
        {"id": "1700000000", "contentType": "messageReference", "content": "{}"},  # a quoted reply, not a file
    ]
    write_flow_file(folder, "20261027-020000-a.json", {"id": GROUP_ID, "topic": "Payment cut-over"}, [m])
    (folder / "files").mkdir()
    (folder / "files" / "att-1_plan.docx").write_bytes(b"x" * 100)
    # A shared .json file must not be read as chat data.
    (folder / "files" / "att-2_notes.json").write_text(
        json.dumps({"value": [msg("z", "2026-10-27T01:00:00Z", "u9", "X", "no", "19:z")]})
    )

    r = teams.import_graph_json(ws, log=quiet)
    assert r["messages"] == 1
    rec = next(x for x in message_index(ws).all() if x["source"] == "teams")
    atts = {a["name"]: a for a in rec["attachments"]}
    assert set(atts) == {"plan.docx", "notes.json"}
    assert atts["plan.docx"]["bytes"] == 100 and ws.path(atts["plan.docx"]["file"]).read_bytes() == b"x" * 100
    assert "sharepoint.com" in atts["plan.docx"]["url"] and not atts["plan.docx"]["inline"]
    assert "[file: plan.docx]" in read_message(ws, rec)[1]  # the link stays in the chat text
    assert not list((folder / "files").iterdir()) and len(list((folder / "_imported" / "files").iterdir())) == 2
    # The next run's overlapping file keeps the attachments linked.
    write_flow_file(folder, "20261027-050000-b.json", {"id": GROUP_ID, "topic": "Payment cut-over"}, [m])
    teams.import_graph_json(ws, log=quiet)
    rec = message_index(ws).get(rec["id"])
    assert all(a.get("file") for a in rec["attachments"])


def test_chat_file_that_syncs_after_its_chat_is_linked_later(ws, tmp_path):
    folder = tmp_path / "kb-teams"
    ws.config["teams"]["import_dir"] = str(folder)
    m = msg("f2", "2026-10-27T01:00:00Z", "u1", "Sarah Tanaka", "<p>Slides</p>", GROUP_ID)
    m["attachments"] = [shared_file("att-3", "deck.pptx")]
    write_flow_file(folder, "20261027-020000-a.json", {"id": GROUP_ID, "topic": "Payment cut-over"}, [m])
    lines = []
    teams.import_graph_json(ws, log=lines.append)
    rec = next(x for x in message_index(ws).all() if x["source"] == "teams")
    assert rec["attachments"][0]["skipped"] == teams.NOT_DOWNLOADED and "1 shared file(s) not downloaded" in lines[-1]
    first_update = rec["updated_at"]

    (folder / "files").mkdir()
    (folder / "files" / "att-3_deck.pptx").write_bytes(b"p" * 10)
    lines.clear()
    teams.import_graph_json(ws, log=lines.append)  # no new chat files, only the late download
    rec = message_index(ws).get(rec["id"])
    assert rec["attachments"][0]["bytes"] == 10 and "skipped" not in rec["attachments"][0]
    assert "1 chat file(s) linked that synced late" in lines[-1] and rec["updated_at"] >= first_update
    assert read_message(ws, rec)[0]["attachments"][0]["file"] == rec["attachments"][0]["file"]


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


def test_chat_file_is_converted_into_the_kb_like_a_mail_attachment(ws, tmp_path):
    from kbmail import kb, labels

    from .conftest import docx_bytes

    folder = tmp_path / "kb-teams"
    ws.config["teams"]["import_dir"] = str(folder)
    m = msg("f3", "2026-10-27T01:00:00Z", "u1", "Sarah Tanaka", "<p>Final payment spec attached</p>", GROUP_ID)
    m["attachments"] = [shared_file("att-4", "spec.docx")]
    write_flow_file(folder, "20261027-020000-a.json", {"id": GROUP_ID, "topic": "Payment cut-over"}, [m])
    (folder / "files").mkdir()
    (folder / "files" / "att-4_spec.docx").write_bytes(docx_bytes("Settlement runs at 02:00 JST."))
    teams.import_graph_json(ws, log=quiet)
    rec = next(x for x in message_index(ws).all() if x["source"] == "teams")
    lab = labels.load_labels(ws)
    labels.set_label(lab, rec["id"], ["payments"], "confirmed", "user")
    labels.save_labels(ws, lab)

    kb.prepare_select(ws, log=quiet)
    for b in ws.load_json(kb.SELECT_BATCHES)["open"].values():
        ws.path(b["result"]).write_text(
            json.dumps(
                {"thread": rec["thread_id"], "decision": "select", "title": "Payment spec", "attachments": "all"}
            ),
            encoding="utf-8",
        )
    kb.import_select(ws, log=quiet)
    assert kb.convert(ws, log=quiet)["converted"] == 1
    src = ws.path(kb.CONVERT_DIR, rec["thread_id"], "thread.md").read_text(encoding="utf-8")
    assert "### Attachment: spec.docx" in src and "Settlement runs at 02:00 JST." in src


def test_only_chosen_chats_are_imported(ws, mailbox, tmp_path):
    import_eml(ws, [str(mailbox)], log=quiet)  # Sarah Tanaka <sarah@contoso.com> known from mail; me = Taro Yamada
    folder = tmp_path / "kb-teams"
    ws.config["teams"]["import_dir"] = str(folder)
    ws.config["teams"]["chats"] = ["payment*", "sarah@contoso.com"]
    sarah, ken = "19:me_sarah@unq.gbl.spaces", "19:me_ken@unq.gbl.spaces"
    chats = {
        GROUP_ID: ({"id": GROUP_ID, "topic": "Payment cut-over"}, "u3", "Hanako Sato", "Freeze moved"),
        "19:lunch@thread.v2": ({"id": "19:lunch@thread.v2", "topic": "Lunch club"}, "u4", "Ken Ito", "Ramen?"),
        sarah: ({"id": sarah, "topic": None}, "u1", "Sarah Tanaka", "Refund job failed"),
        ken: ({"id": ken, "topic": None}, "u4", "Ken Ito", "Weekend plans"),
    }
    for n, (cid, (chat, uid, name, text)) in enumerate(chats.items()):
        m = msg(f"c{n}", "2026-10-27T01:00:00Z", uid, name, f"<p>{text}</p>", cid)
        if cid == ken:
            m["attachments"] = [shared_file("att-k", "photo.jpg")]
        write_flow_file(folder, f"20261027-010000-{n}.json", chat, [m])
    (folder / "files").mkdir()
    (folder / "files" / "att-k_photo.jpg").write_bytes(b"j")

    # Choosing comes first: the listing reads the files still waiting, and imports nothing.
    waiting = {r["title"]: r["import"] for r in teams.list_chats(ws, out=quiet)}
    assert waiting == {
        "Payment cut-over": True,
        "Lunch club": False,
        "Chat with Sarah Tanaka": True,
        "Chat with Ken Ito": False,
    }
    assert not [x for x in message_index(ws).all() if x["source"] == "teams"] and len(list(folder.glob("*.json"))) == 4

    r = teams.import_graph_json(ws, log=quiet)
    assert r == {"messages": 2, "records": 2, "chats": 2, "skipped_chats": 2}
    assert {x["subject"] for x in message_index(ws).all() if x["source"] == "teams"} == {
        "Payment cut-over",
        "Chat with Sarah Tanaka",
    }
    assert not (folder / "files" / "att-k_photo.jpg").exists()  # a skipped chat's download is retired too

    # Next run: only I wrote in Sarah's chat. It still matches, because its people are remembered.
    write_flow_file(
        folder,
        "20261027-040000-x.json",
        {"id": sarah, "topic": None},
        [msg("c9", "2026-10-27T03:00:00Z", "u2", "Taro Yamada", "<p>Fixed</p>", sarah)],
    )
    assert teams.import_graph_json(ws, log=quiet)["messages"] == 1

    rows = {r["title"]: r for r in teams.list_chats(ws, out=quiet)}
    assert {t for t, r in rows.items() if r["import"]} == {"Payment cut-over", "Chat with Sarah Tanaka"}
    assert rows["Chat with Ken Ito"]["id"] == ken and rows["Chat with Sarah Tanaka"]["last"].startswith("2026-10-27T03")

    # skip_chats wins; adding a chat later backfills it from the files kept in _imported.
    ws.config["teams"]["skip_chats"] = ["Payment cut-over"]
    ws.config["teams"]["chats"] = ["payment*", "sarah@contoso.com", "Ken Ito"]
    assert not teams.chat_wanted(ws, {**rows["Payment cut-over"], "people": []})
    r = teams.import_graph_json(ws, [str(folder / "_imported")], log=quiet)
    subjects = [x["subject"] for x in message_index(ws).all() if x["source"] == "teams"]
    assert sorted(subjects) == ["Chat with Ken Ito", "Chat with Sarah Tanaka", "Payment cut-over"]
    ken_rec = next(x for x in message_index(ws).all() if x["subject"] == "Chat with Ken Ito")
    assert ken_rec["attachments"][0]["bytes"] == 1  # its file is found in _imported/files
