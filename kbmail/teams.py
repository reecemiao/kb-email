"""Microsoft Teams chats -> the same message records as mail (one record per chat per day).

Two routes, both without Graph sign-in on this PC or an Exchange Online mailbox (docs/teams.md):

1. Folder: a Power Automate flow saves each active chat's recent messages as JSON in a
   OneDrive folder; `kbmail teams import` (and `kbmail sync` with sync.teams) imports what
   OneDrive syncs down to teams.import_dir.
2. Pasted text: `kbmail teams import-text` parses chats copied from the Teams window.

Because chat-days become ordinary records (source: teams), labeling, rules,
KB selection, people inference and the wiki all work on Teams unchanged.
"""

from __future__ import annotations

import fnmatch
import html as _html
import json
import re
from datetime import datetime

from kbmail.records import message_id_for, message_index, message_paths, read_message, write_message
from kbmail.textutil import now_iso, parse_dt, short_hash
from kbmail.workspace import Workspace


def html_to_text(s: str) -> str:
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", s or "")
    s = re.sub(r"(?is)<attachment[^>]*>.*?</attachment>", "[attachment]", s)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\n{3,}", "\n\n", _html.unescape(s)).strip()


# ---------------------------------------------------------------- shared writer


def write_chat_day(
    ws: Workspace,
    index,
    chat_key: str,
    title: str,
    chat_type: str,
    members: list[dict],
    day: str,
    messages: list[dict],
    origin: str,
) -> str:
    """Merge `messages` into the stored chat-day and (re)write its record. Returns record id."""
    raw_dir = ws.path("data/messages/teams/_raw", short_hash(chat_key, 12))
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_p = raw_dir / f"{day}.json"
    stored = json.loads(raw_p.read_text(encoding="utf-8")) if raw_p.exists() else {}
    before = len(stored)
    for m in messages:
        stored[m["id"]] = m
    raw_p.write_text(json.dumps(stored, ensure_ascii=False, indent=1), encoding="utf-8")
    msgs = sorted(stored.values(), key=lambda m: m["time"])
    me = ws.me_emails
    speakers = [m["from"] for m in msgs if m["from"].get("email", "").lower() not in me]
    lead = max(speakers, key=lambda p: sum(1 for s in speakers if s == p)) if speakers else msgs[0]["from"]
    mid = message_id_for(f"teams|{chat_key}|{day}")
    body = "\n\n".join(
        f"**{parse_dt(m['time']).strftime('%H:%M')} {m['from'].get('name') or m['from'].get('email')}**: {m['text']}"
        for m in msgs
    )
    meta = {
        "id": mid,
        "source": "teams",
        "kind": "chat",
        "folder": chat_type,
        "origin": origin,
        "direction": "sent" if not speakers else "received",
        "date": parse_dt(msgs[0]["time"]).astimezone().replace(microsecond=0).isoformat(),
        "subject": title,
        "from": lead,
        "to": [p for p in members if p != lead],
        "cc": [],
        "conversation_id": chat_key,
        "conversation_topic": title,
        "messages": len(msgs),
    }
    refs = list({f["id"]: f for m in msgs for f in m.get("files") or []}.values())
    meta["attachments"] = link_files(ws, meta, refs)
    old = index.get(mid)
    changed = len(stored) != before or not old or _linked(old) != _linked(meta)
    meta["exported_at"] = (old or {}).get("exported_at") or now_iso()
    meta["updated_at"] = now_iso() if changed else (old or {}).get("updated_at", "")
    write_message(ws, meta, body)
    index.upsert(meta)
    return mid


# ---------------------------------------------------------------- files shared in chats

NOT_DOWNLOADED = "not downloaded yet (chat files: docs/teams.md)"


def file_refs(message: dict) -> list[dict]:
    """Files shared in a Graph chat message: 'reference' attachments that point into OneDrive or SharePoint."""
    return [
        {"id": a["id"], "name": a["name"], "url": a.get("contentUrl") or ""}
        for a in message.get("attachments") or []
        if a.get("contentType") == "reference" and a.get("id") and a.get("name")
    ]


def _linked(meta: dict) -> list[str]:
    return sorted(a.get("file", "") for a in meta.get("attachments") or [])


def _downloaded(ws: Workspace, att_id: str):
    """The copy the flow saved as files/<attachment id>_<name>, waiting or already imported."""
    import glob

    root = import_dir(ws)
    for d in (root / "files", root / "_imported" / "files"):
        hits = sorted(d.glob(glob.escape(att_id) + "_*")) if d.is_dir() else []
        if hits:
            return hits[0]
    return None


def _retire_download(ws: Workspace, src) -> None:
    """Move a downloaded chat file out of files/ once it is read; later references find it in _imported."""
    import shutil

    if src.parent == import_dir(ws) / "files":
        done = src.parent.parent / "_imported" / "files"
        done.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), done / src.name)


def link_files(ws: Workspace, meta: dict, refs: list[dict]) -> list[dict]:
    """Attachment entries for the files shared in a chat-day, in the shape mail attachments use.

    The flow downloads each file into teams.import_dir/files/; it is copied next to the record,
    so `kb convert` and the wiki treat it like a mail attachment. A file that hasn't synced yet
    is listed as not downloaded and linked by a later import.
    """
    import shutil

    files_dir = message_paths(ws, meta)[1]
    max_bytes = int(ws.cfg("outlook.attachment_max_mb", 25) * 1_000_000)
    out = []
    for r in refs:
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", r["name"])[:150] or "file"
        dst = files_dir / f"{short_hash(r['id'], 6)}_{safe}"
        rec = {"name": r["name"], "inline": False, "id": r["id"], "url": r["url"]}
        src = None if dst.exists() else _downloaded(ws, r["id"])
        if src is not None and src.stat().st_size > max_bytes:
            rec["skipped"] = f"larger than {max_bytes // 1_000_000} MB"
        elif src is not None:
            files_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            _retire_download(ws, src)
        if dst.exists():
            rec.update(bytes=dst.stat().st_size, file=ws.rel(dst))
        elif "skipped" not in rec:
            rec["skipped"] = NOT_DOWNLOADED
        out.append(rec)
    return out


def link_late_files(ws: Workspace, index) -> int:
    """Attach files that synced after their chat's messages were imported. Returns how many were linked."""
    if not (import_dir(ws) / "files").is_dir():
        return 0
    linked = 0
    for rec in list(index.all()):
        atts = rec.get("attachments") or []
        if rec.get("source") != "teams" or not any(a.get("skipped") == NOT_DOWNLOADED for a in atts):
            continue
        meta, body = read_message(ws, rec)
        refs = [{"id": a["id"], "name": a["name"], "url": a.get("url", "")} for a in atts if a.get("id")]
        new = link_files(ws, meta, refs)
        gained = sum(1 for a in new if a.get("file")) - sum(1 for a in atts if a.get("file"))
        if gained:
            meta["attachments"] = new
            meta["updated_at"] = now_iso()
            write_message(ws, meta, body)
            index.upsert(meta)
            linked += gained
    return linked


def known_names(ws: Workspace) -> dict[str, str]:
    """Display name (lower case) -> e-mail address, from people already seen in exported mail."""
    known: dict[str, str] = {}
    for rec in message_index(ws).all():
        for p in [rec.get("from") or {}, *(rec.get("to") or []), *(rec.get("cc") or [])]:
            if p.get("name") and p.get("email"):
                known.setdefault(p["name"].strip().lower(), p["email"].lower())
    return known


def ingest_graph_chat(ws: Workspace, index, chat: dict, messages: list[dict], known: dict | None = None):
    """Graph chat + chatMessage objects -> chat-day records. Returns (messages, records).

    `known` maps display names to e-mail addresses (see known_names); it fills in addresses
    when the chat comes without its member list, as from the Power Automate connector.
    """
    known = known or {}
    members = [
        {"name": m.get("displayName", ""), "email": (m.get("email") or "").lower(), "uid": m.get("userId", "")}
        for m in chat.get("members") or []
        if isinstance(m, dict)
    ]
    for m in members:
        m["email"] = m["email"] or known.get(m["name"].strip().lower(), "")
    by_uid = {m["uid"]: m for m in members if m["uid"]}
    days_map: dict[str, list[dict]] = {}
    senders: dict[str, dict] = {}
    for m in messages:
        if m.get("messageType", "message") != "message" or m.get("deletedDateTime"):
            continue
        user = (m.get("from") or {}).get("user") or {}
        name = user.get("displayName") or "?"
        who = by_uid.get(user.get("id")) or {"name": name, "email": known.get(name.strip().lower(), "")}
        senders.setdefault(who["name"], who)
        text = html_to_text((m.get("body") or {}).get("content", ""))
        for a in m.get("attachments") or []:
            if a.get("name"):
                text += f"\n[file: {a['name']}]({a.get('contentUrl', '')})"
        created = parse_dt(m["createdDateTime"]).astimezone()
        days_map.setdefault(created.strftime("%Y-%m-%d"), []).append(
            {
                "id": m["id"],
                "time": created.isoformat(),
                "from": {"name": who["name"], "email": who["email"]},
                "text": text,
                "files": file_refs(m),
            }
        )
    # Without a member list (Power Automate's "List chats" has none), the people who spoke stand in.
    plain = [{"name": m["name"], "email": m["email"]} for m in members or senders.values()]
    others = [p["name"] for p in plain if not _is_me(ws, p) and p["name"] != "?"]
    title = chat.get("topic") or ("Chat with " + ", ".join(others[:5]) if others else "Teams chat")
    for day, msgs in days_map.items():
        write_chat_day(ws, index, chat["id"], title, chat.get("chatType", "chat"), plain, day, msgs, "flow")
    return sum(len(v) for v in days_map.values()), len(days_map)


# ---------------------------------------------------------------- which chats to import

CHATS_STATE = "state/teams_chats.json"  # every chat seen: name, people, last message (for `kbmail teams chats`)


def _is_me(ws: Workspace, p: dict) -> bool:
    me_name = (ws.cfg("me.name") or "").strip().lower()
    email, name = (p.get("email") or "").lower(), (p.get("name") or "").strip().lower()
    return email in ws.me_emails or (bool(me_name) and name == me_name)


def _as_list(v) -> list[str]:
    return [v] if isinstance(v, str) else [str(x) for x in v or []]


def chat_info(ws: Workspace, chat: dict, messages: list[dict], known: dict, seen: dict) -> dict:
    """A chat's id, name (group chats), title and the other people in it (remembered across imports)."""
    people = {p["name"]: p for p in seen.get("people") or []}
    for m in chat.get("members") or []:
        if isinstance(m, dict) and m.get("displayName"):
            n = m["displayName"]
            people[n] = {"name": n, "email": (m.get("email") or known.get(n.strip().lower(), "")).lower()}
    for m in messages:
        n = ((m.get("from") or {}).get("user") or {}).get("displayName")
        if n and n not in people:
            people[n] = {"name": n, "email": known.get(n.strip().lower(), "")}
    others = [p for p in people.values() if not _is_me(ws, p)]
    name = chat.get("topic") or ""
    title = name or ("Chat with " + ", ".join(p["name"] for p in others[:5]) if others else "Teams chat")
    return {"id": chat["id"], "name": name, "title": title, "people": others}


def _matches(entry: str, info: dict) -> bool:
    e = entry.strip().lower()
    if not e:
        return False
    if e == info["id"].lower():
        return True
    p = info["people"]
    if not info["name"] and len(p) == 1 and e in {p[0]["name"].lower(), p[0]["email"]}:
        return True  # a person: your 1:1 chat with them
    return fnmatch.fnmatchcase(info["title"].lower(), e)  # a chat's name; * and ? are wildcards


def chat_wanted(ws: Workspace, info: dict) -> bool:
    """teams.skip_chats wins; otherwise an empty teams.chats means every chat."""
    if any(_matches(e, info) for e in _as_list(ws.cfg("teams.skip_chats"))):
        return False
    wanted = _as_list(ws.cfg("teams.chats"))
    return not wanted or any(_matches(e, info) for e in wanted)


def list_chats(ws: Workspace, out=print) -> list[dict]:
    """Every chat the flow has delivered so far, newest first, and whether teams.chats imports it.

    Chats still waiting in teams.import_dir are included, so you can choose before importing anything.
    """
    seen = ws.load_json(CHATS_STATE, {})
    if import_dir(ws).is_dir():
        _, chats, msgs = _scan(ws, None, out)
        if msgs:
            known = known_names(ws)
            for cid, by_id in msgs.items():
                _remember(ws, seen, chats.get(cid) or {"id": cid}, list(by_id.values()), known)
            ws.save_json(CHATS_STATE, seen)
    if not seen:
        out("No Teams chats seen yet. Run `kbmail teams import` once the flow has saved some.")
        return []
    rows = []
    for cid, s in sorted(seen.items(), key=lambda kv: kv[1].get("last", ""), reverse=True):
        info = {"id": cid, "name": s.get("name", ""), "title": s.get("title", ""), "people": s.get("people", [])}
        rows.append({**info, "last": s.get("last", ""), "import": chat_wanted(ws, info)})
    out(f"{'':6}  {'last msg':10}  {'chat':40}  {'people':40}  id")
    for r in rows:
        people = ", ".join(p["email"] or p["name"] for p in r["people"][:4])
        mark = "import" if r["import"] else "skip"
        out(f"{mark:6}  {r['last'][:10]:10}  {r['title'][:40]:40}  {people[:40]:40}  {r['id']}")
    out(
        "\nTo import only some chats, list them under teams.chats in kbmail.yaml: a chat's name (* wildcards), "
        "a person's name or e-mail (your 1:1 chat with them), or an id. teams.skip_chats excludes chats."
    )
    return rows


# ---------------------------------------------------------------- Power Automate flow files (OneDrive folder)

DEFAULT_IMPORT_DIR = "%OneDriveCommercial%/kb-teams"  # the flow's /kb-teams folder, synced by OneDrive


def _graph_objects(data, chat_id: str | None = None):
    """Yield (kind, obj, chat_id) for the chats and chat messages in a flow file (Graph-shaped JSON)."""
    if isinstance(data, list):
        for item in data:
            yield from _graph_objects(item, chat_id)
    elif isinstance(data, dict):
        if "chatType" in data and "id" in data:
            yield "chat", data, data["id"]
        elif "createdDateTime" in data and ("messageType" in data or "body" in data):
            yield "message", data, data.get("chatId") or chat_id
        else:
            chat = data.get("chat")
            if isinstance(chat, dict) and chat.get("id"):
                # Power Automate flow file: {"chat": <List chats item>, "members": [...], "messages": [...]}.
                # The connector's chat objects carry no chatType, so the wrapper key is what marks them.
                members = data.get("members")
                members = members.get("value") if isinstance(members, dict) else members
                if isinstance(members, list) and not chat.get("members"):
                    chat = {**chat, "members": members}
                chat_id = chat["id"]
                yield "chat", chat, chat_id
            chat_id = data.get("chatId", chat_id)
            for key in ("value", "messages"):
                if key in data:
                    yield from _graph_objects(data[key], chat_id)


def import_dir(ws: Workspace):
    """teams.import_dir as a path: relative to the workspace, or absolute; ~ and %VAR% / $VAR expand."""
    import os

    raw = str(ws.cfg("teams.import_dir") or DEFAULT_IMPORT_DIR)
    return ws.path(os.path.expanduser(os.path.expandvars(raw)))


def _scan(ws: Workspace, paths: list[str] | None, log=print):
    """Read flow files (default: those waiting in teams.import_dir). Returns (files, chats, messages by chat)."""
    from pathlib import Path

    folder = import_dir(ws)
    files: list[Path] = []
    for p in [Path(x) for x in paths] if paths else [folder]:
        p = p if p.is_absolute() else ws.path(str(p)) if not p.exists() else p
        # files/ holds the chat files the flow downloaded (a shared .json among them), not chat data.
        files += (
            sorted(f for f in p.rglob("*.json") if not {"_imported", "files"} & set(f.relative_to(p).parts[:-1]))
            if p.is_dir()
            else [p]
        )
    chats: dict[str, dict] = {}
    msgs: dict[str, dict[str, dict]] = {}
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            log(f"  skipped {f.name}: {e}")
            continue
        for kind, obj, cid in _graph_objects(data):
            if kind == "chat":
                chats[cid] = {**chats.get(cid, {}), **obj}
            elif cid:
                msgs.setdefault(cid, {})[obj["id"]] = obj
    return files, chats, msgs


def _remember(ws: Workspace, seen: dict, chat: dict, messages: list[dict], known: dict) -> dict:
    """Update the seen-chats record for `kbmail teams chats` and return the chat's info."""
    cid = chat["id"]
    info = chat_info(ws, chat, messages, known, seen.get(cid, {}))
    last = max([seen.get(cid, {}).get("last", ""), *(m.get("createdDateTime", "") for m in messages)])
    seen[cid] = {"name": info["name"], "title": info["title"], "people": info["people"], "last": last}
    return info


def import_graph_json(ws: Workspace, paths: list[str] | None = None, move: bool = True, log=print) -> dict:
    """Import the chat files the Power Automate flow saved (teams.import_dir), or the given files/folders."""
    import shutil

    folder = import_dir(ws)
    if not paths and not folder.is_dir():
        raise RuntimeError(
            f"teams.import_dir {folder} does not exist. Point it at the OneDrive folder the Power Automate "
            "flow writes to, synced to this PC - see docs/teams.md"
        )
    files, chats, msgs = _scan(ws, paths, log)
    index = message_index(ws)
    known = known_names(ws) if msgs else {}
    seen = ws.load_json(CHATS_STATE, {})
    n_msgs = n_records = skipped = 0
    for cid, by_id in msgs.items():
        chat = chats.get(cid) or {"id": cid, "chatType": "chat"}
        info = _remember(ws, seen, chat, list(by_id.values()), known)
        if not chat_wanted(ws, info):
            skipped += 1
            for m in by_id.values():  # its downloaded files are not needed either
                for r in file_refs(m):
                    src = _downloaded(ws, r["id"])
                    if src is not None:
                        _retire_download(ws, src)
            continue
        got, recs = ingest_graph_chat(ws, index, chat, list(by_id.values()), known=known)
        n_msgs += got
        n_records += recs
    if msgs:
        ws.save_json(CHATS_STATE, seen)
    late = link_late_files(ws, index)
    index.save()
    if move:
        for f in files:
            if f.parent == folder or folder in f.parents:
                done = f.parent / "_imported"
                done.mkdir(exist_ok=True)
                shutil.move(str(f), done / f.name)
    ws.record_run("export_teams", messages=n_msgs, records=n_records, route="folder")
    waiting = sum(
        1
        for r in index.all()
        if r.get("source") == "teams"
        for a in r.get("attachments") or []
        if a.get("skipped") == NOT_DOWNLOADED
    )
    log(
        f"Teams: {n_msgs} message(s) from {len(msgs) - skipped} chat(s) -> {n_records} chat-day record(s)"
        + (f"; {skipped} chat(s) skipped by teams.chats / teams.skip_chats" if skipped else "")
        + (f"; {late} chat file(s) linked that synced late" if late else "")
        + (f"; {waiting} shared file(s) not downloaded yet" if waiting else "")
        + "."
    )
    return {"messages": n_msgs, "records": n_records, "chats": len(msgs) - skipped, "skipped_chats": skipped}


# ---------------------------------------------------------------- pasted chat text

_BRACKET_HEADER = re.compile(r"^\[(?P<ts>[^\]]{3,40})\]\s*(?P<name>[^:\n\]]{1,80}?)\s*(?::\s*(?P<text>.*))?$")
_TS_LINE = re.compile(
    r"^\s*(?:(?:\d{4}[/.-]|\d{4}年)?\d{1,2}[/.月-]\d{1,4}日?(?:[/.-]\d{2,4})?,?\s+)?\d{1,2}:\d{2}(?::\d{2})?\s*(?:[AaPp]\.?[Mm]\.?)?\s*$"
)
_TS_FORMATS = [
    "%m/%d/%Y %I:%M %p",
    "%m/%d/%Y %H:%M",
    "%m/%d/%y %I:%M %p",
    "%m/%d/%y %H:%M",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%d %H:%M",
    "%Y年%m月%d日 %H:%M",
    "%d.%m.%Y %H:%M",
    "%m/%d %I:%M %p",
    "%m/%d %H:%M",
    "%I:%M %p",
    "%H:%M",
    "%m/%d/%Y, %I:%M %p",
    "%m/%d/%Y %I:%M:%S %p",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %I:%M %p",
    "%Y-%m-%d %I:%M %p",
    "%Y年%m月%d日 %I:%M %p",
]


def _norm_ts(text: str) -> str:
    """'下午 1:05' -> '1:05 PM' (Chinese puts AM/PM before the time)."""
    t = re.sub(
        r"(上午|下午|早上|中午|晚上)\s*(\d{1,2}:\d{2}(?::\d{2})?)",
        lambda m: m.group(2) + (" AM" if m.group(1) in ("上午", "早上") else " PM"),
        text,
    )
    return re.sub(r"\s+", " ", t).strip()


def _parse_ts(text: str, fallback: datetime) -> datetime:
    t = _norm_ts(text)
    t = re.sub(r"(?i)\b([ap])\.?m\.?$", lambda m: m.group(1).upper() + "M", t)
    for fmt in _TS_FORMATS:
        try:
            dt = datetime.strptime(t, fmt)
        except ValueError:
            continue
        if "%Y" not in fmt and "%y" not in fmt:
            dt = dt.replace(year=fallback.year)
        if "%d" not in fmt:
            dt = dt.replace(year=fallback.year, month=fallback.month, day=fallback.day)
        return dt.astimezone()
    return fallback


def parse_pasted_chat(text: str, fallback: datetime) -> list[dict]:
    """Split text copied from Teams into messages. Handles '[time] Name: text' and 'Name / time / text'."""
    lines = text.replace("\r\n", "\n").split("\n")
    msgs: list[dict] = []
    cur: dict | None = None

    def start(name, ts, first=""):
        nonlocal cur
        cur = {"name": name.strip(), "time": _parse_ts(ts, fallback), "lines": [first] if first else []}
        msgs.append(cur)

    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        m = _BRACKET_HEADER.match(line.strip())
        if m and _TS_LINE.match(_norm_ts(m.group("ts"))):
            start(m.group("name"), m.group("ts"), m.group("text") or "")
        elif (
            line.strip()
            and len(line.strip()) <= 60
            and i + 1 < len(lines)
            and _TS_LINE.match(_norm_ts(lines[i + 1]))
            and not _TS_LINE.match(line)
        ):
            start(line, lines[i + 1].strip())
            i += 1
        elif cur is not None:
            cur["lines"].append(line)
        elif line.strip():
            start("(unknown)", "", line)
            cur["time"] = fallback
        i += 1
    out = []
    for n, m in enumerate(msgs):
        body = "\n".join(m["lines"]).strip()
        if not body:
            continue
        key = f"{m['name']}|{m['time'].isoformat()}|{body[:200]}|{n if m['name'] == '(unknown)' else ''}"
        out.append({"id": "p" + short_hash(key, 12), "time": m["time"].isoformat(), "name": m["name"], "text": body})
    return out


def import_text(ws: Workspace, paths: list[str], title: str | None = None, log=print) -> dict:
    """Import chats copied from the Teams window (one file per chat) as chat-day records."""
    from pathlib import Path

    # Map display names to e-mail addresses seen in mail, so people inference links them up.
    known = known_names(ws)
    index = message_index(ws)
    n_msgs = n_records = 0
    for f in [Path(x) for x in paths]:
        text = f.read_text(encoding="utf-8-sig", errors="replace")
        fallback = datetime.fromtimestamp(f.stat().st_mtime).astimezone()
        parsed = parse_pasted_chat(text, fallback)
        chat_title = title or f.stem.replace("_", " ")
        people = {}
        days_map: dict[str, list[dict]] = {}
        for m in parsed:
            person = {"name": m["name"], "email": known.get(m["name"].lower(), "")}
            people[m["name"]] = person
            day = parse_dt(m["time"]).strftime("%Y-%m-%d")
            days_map.setdefault(day, []).append({"id": m["id"], "time": m["time"], "from": person, "text": m["text"]})
        for day, msgs in days_map.items():
            write_chat_day(
                ws,
                index,
                "paste:" + chat_title.lower(),
                chat_title,
                "pasted",
                list(people.values()),
                day,
                msgs,
                "paste",
            )
            n_records += 1
        n_msgs += len(parsed)
        log(f"  {f.name}: {len(parsed)} message(s), {len(people)} speaker(s), {len(days_map)} day(s)")
    index.save()
    ws.record_run("export_teams", messages=n_msgs, records=n_records, route="paste")
    log(f"Teams (pasted text): {n_msgs} message(s) -> {n_records} chat-day record(s).")
    return {"messages": n_msgs, "records": n_records}
