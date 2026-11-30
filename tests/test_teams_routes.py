"""Teams without an own Entra app: saved Graph JSON (PowerShell / Graph Explorer), pasted text, transcripts."""

import json
from datetime import datetime

import pytest

from kbmail import teams
from kbmail.convert import file_to_markdown, vtt_to_markdown
from kbmail.importers import import_eml
from kbmail.records import message_index, read_message

quiet = lambda *a, **k: None

CHAT = {
    "id": "19:abc@thread.v2",
    "chatType": "group",
    "topic": "Payment cut-over",
    "lastUpdatedDateTime": "2026-10-27T03:00:00Z",
    "members": [
        {"displayName": "Sarah Tanaka", "email": "sarah@contoso.com", "userId": "u1"},
        {"displayName": "Taro Yamada", "email": "taro@contoso.com", "userId": "u2"},
    ],
}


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


def write_ps_output(folder, stamp="20261027-090000"):
    """What scripts/teams-export.ps1 writes: raw Graph pages, untouched."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"chats-{stamp}.json").write_text(json.dumps([{"value": [CHAT]}]), encoding="utf-8")
    pages = [
        {
            "value": [
                msg("1", "2026-10-27T01:00:00Z", "u1", "Sarah Tanaka", "<p>Freeze starts <b>11/14</b></p>"),
                msg("2", "2026-10-27T01:05:00Z", "u2", "Taro Yamada", "<p>OK, rollback at 2% errors</p>"),
            ]
        },
        {
            "value": [
                {**msg("3", "2026-10-27T01:06:00Z", "u1", "Sarah Tanaka", "x"), "messageType": "systemEventMessage"}
            ]
        },
    ]
    (folder / f"messages-{stamp}-1.json").write_text(
        json.dumps({"chatId": CHAT["id"], "pages": pages}), encoding="utf-8-sig"
    )


def test_import_powershell_output_and_rerun(ws):
    folder = ws.path("data/teams-graph")
    write_ps_output(folder)
    r = teams.import_graph_json(ws, log=quiet)
    assert r == {"messages": 2, "records": 1, "chats": 1}  # system event skipped
    rec = next(x for x in message_index(ws).all() if x["source"] == "teams")
    assert rec["subject"] == "Payment cut-over" and rec["from"]["email"] in {"sarah@contoso.com", "taro@contoso.com"}
    body = read_message(ws, rec)[1]
    assert "Freeze starts 11/14" in body and "Taro Yamada" in body
    assert not list(folder.glob("*.json")) and len(list((folder / "_imported").glob("*.json"))) == 2
    # Next export overlaps by an hour: same message ids merge instead of duplicating.
    write_ps_output(folder, stamp="20261028-090000")
    teams.import_graph_json(ws, log=quiet)
    assert sum(1 for x in message_index(ws).all() if x["source"] == "teams") == 1
    assert read_message(ws, rec)[1].count("Freeze starts") == 1


def test_import_graph_explorer_response_without_chat_metadata(ws, tmp_path):
    saved = tmp_path / "graph-explorer.json"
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
    group = {"id": CHAT["id"], "topic": "Payment cut-over", "lastUpdatedDateTime": "2026-10-27T03:00:00Z"}
    dm_id = one_on_one["id"]
    dm = [
        msg("d1", "2026-10-27T01:00:00Z", "u1", "Sarah Tanaka", "<p>Can you check the refund job?</p>", dm_id),
        msg("d2", "2026-10-27T01:02:00Z", "u2", "Taro Yamada", "<p>On it</p>", dm_id),
    ]
    write_flow_file(folder, "20261027-020000-a.json", one_on_one, dm)
    members = {"value": [{"displayName": "Hanako Sato", "email": "hanako@contoso.com", "userId": "u3"}]}
    grp = [msg("g1", "2026-10-27T02:30:00Z", "u3", "Hanako Sato", "<p>Freeze moved to 11/15</p>", CHAT["id"])]
    write_flow_file(folder, "20261027-030000-b.json", group, grp, members)

    r = teams.export(ws, "folder", log=quiet)  # what `kbmail sync` runs with teams.via: folder
    assert r == {"messages": 3, "records": 2, "chats": 2}
    recs = {x["subject"]: x for x in message_index(ws).all() if x["source"] == "teams"}
    assert set(recs) == {"Chat with Sarah Tanaka", "Payment cut-over"}  # me (Taro) left out of the title
    assert recs["Chat with Sarah Tanaka"]["from"] == {"name": "Sarah Tanaka", "email": "sarah@contoso.com"}
    assert recs["Payment cut-over"]["from"]["email"] == "hanako@contoso.com"  # from the flow's member list
    assert "refund job" in read_message(ws, recs["Chat with Sarah Tanaka"])[1]
    # Imported files move aside inside the OneDrive folder; the next run's overlap merges by message id.
    assert not list(folder.glob("*.json")) and len(list((folder / "_imported").glob("*.json"))) == 2
    write_flow_file(folder, "20261027-040000-c.json", one_on_one, dm)
    teams.export(ws, "folder", log=quiet)
    assert sum(1 for x in message_index(ws).all() if x["source"] == "teams") == 2
    assert read_message(ws, recs["Chat with Sarah Tanaka"])[1].count("refund job") == 1


def test_folder_route_without_the_folder_says_where_to_point_it(ws, tmp_path):
    ws.config["teams"]["import_dir"] = str(tmp_path / "not-synced-yet")
    with pytest.raises(RuntimeError, match="OneDrive folder"):
        teams.export(ws, "folder")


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


def test_graph_route_without_client_id_points_to_alternatives(ws):
    with pytest.raises(RuntimeError, match=r"teams\.via: powershell"):
        teams.export(ws, "graph")


def test_workspace_ships_the_powershell_script(ws):
    script = ws.path("scripts/teams-export.ps1").read_text(encoding="utf-8")
    assert "Connect-MgGraph" in script and "Chat.Read" in script and "-OutputType Json" in script
    # lastUpdatedDateTime moves on renames and member changes only, so it must not skip chats.
    assert "$chat.lastUpdatedDateTime" not in script


def test_constrained_language_mode_is_explained(ws, monkeypatch):
    import subprocess

    script = ws.path("scripts/teams-export.ps1").read_text(encoding="utf-8")
    assert script.index("LanguageMode") < script.index("Get-Module")  # checked before anything that fails in CLM
    monkeypatch.setattr("shutil.which", lambda name: "C:/Windows/powershell.exe" if name == "powershell" else None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 5))
    with pytest.raises(RuntimeError, match="Constrained Language Mode") as e:
        teams.export(ws, "powershell")
    assert "probe-outlook" in str(e.value) and "import-text" in str(e.value)


class _Folders:
    def __init__(self, hidden=None):
        self.hidden = hidden or {}
        self.Count = 0  # hidden folders are not enumerated

    def Item(self, key):
        if key in self.hidden:
            return self.hidden[key]
        raise KeyError(key)


class _Folder:
    def __init__(self, name, folders=None, items=0):
        self.Name, self.FolderPath, self.Folders = name, "\\\\me\\" + name, folders or _Folders()
        self.Items = type("Items", (), {"Count": items})()


def test_probe_finds_hidden_teams_folder_by_name(ws, monkeypatch):
    from kbmail import outlook

    teams_folder = _Folder("TeamsMessagesData", items=42)
    root = _Folder("me", _Folders({"TeamsMessagesData": teams_folder}))
    store = type(
        "Store", (), {"DisplayName": "me@corp", "IsCachedExchange": True, "GetRootFolder": lambda self: root}
    )()
    stores = type("Stores", (), {"Count": 1, "Item": lambda self, i: store})()
    inbox = type("Inbox", (), {"Parent": root})()
    ns = type("NS", (), {"GetDefaultFolder": lambda self, n: inbox, "Stores": stores})()
    monkeypatch.setattr(outlook, "connect", lambda: ns)
    lines = []
    assert teams.probe_outlook(ws, log=lines.append) is True
    assert any("cached Exchange mode" in x for x in lines) and any("42 item(s)" in x for x in lines)
    # Not there at all -> the no-API routes are suggested.
    root.Folders = _Folders()
    lines.clear()
    assert teams.probe_outlook(ws, log=lines.append) is False
    assert "import-text" in lines[-1] and "teams.via: folder" in lines[-1]


class _ListFolders:
    """Folders that enumerate (PST folders do), and don't open by name."""

    def __init__(self, *folders):
        self.folders, self.Count = list(folders), len(folders)

    def Item(self, key):
        if isinstance(key, int):
            return self.folders[key - 1]
        raise KeyError(key)


def test_teams_folder_found_inside_an_opened_pst(ws, monkeypatch):
    """An eDiscovery PST from IT, opened in Outlook: the Teams folder sits under the PST's top folder."""
    from kbmail import outlook

    teams_folder = _Folder("TeamsMessagesData", _ListFolders(), items=7)
    pst_root = _Folder("Teams export", _ListFolders(_Folder("Taro Yamada", _ListFolders(teams_folder))))
    mailbox_root = _Folder("me", _ListFolders(_Folder("Inbox", _ListFolders())))
    stores = [
        type("Store", (), {"DisplayName": d, "GetRootFolder": lambda self, r=r: r})()
        for d, r in [("me@corp", mailbox_root), ("Teams export", pst_root)]
    ]
    stores_obj = type("Stores", (), {"Count": 2, "Item": lambda self, i: stores[i - 1]})()
    inbox = type("Inbox", (), {"Parent": mailbox_root})()
    ns = type("NS", (), {"GetDefaultFolder": lambda self, n: inbox, "Stores": stores_obj})()
    monkeypatch.setattr(outlook, "connect", lambda: ns)
    lines = []
    assert teams.probe_outlook(ws, log=lines.append) is True
    assert any("7 item(s)" in x for x in lines)
