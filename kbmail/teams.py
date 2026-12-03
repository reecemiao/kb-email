"""Microsoft Teams chats -> the same message records as mail (one record per chat per day).

Getting chats out of Teams is up to what your tenant allows (docs/teams.md). kbmail imports
chats copied from the Teams window: `kbmail teams import-text` parses the pasted text.

Because chat-days become ordinary records (source: teams), labeling, rules,
KB selection, people inference and the wiki all work on Teams unchanged.
"""

from __future__ import annotations

import json
import re
from datetime import datetime

from kbmail.records import message_id_for, message_index, write_message
from kbmail.textutil import now_iso, parse_dt, short_hash
from kbmail.workspace import Workspace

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
    raw_p.write_text(json.dumps(stored, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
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
        "attachments": [],
    }
    old = index.get(mid)
    meta["exported_at"] = (old or {}).get("exported_at") or now_iso()
    meta["updated_at"] = now_iso() if len(stored) != before or not old else (old or {}).get("updated_at", "")
    write_message(ws, meta, body)
    index.upsert(meta)
    return mid


def known_names(ws: Workspace) -> dict[str, str]:
    """Display name (lower case) -> e-mail address, from people already seen in exported mail."""
    known: dict[str, str] = {}
    for rec in message_index(ws).all():
        for p in [rec.get("from") or {}, *(rec.get("to") or []), *(rec.get("cc") or [])]:
            if p.get("name") and p.get("email"):
                known.setdefault(p["name"].strip().lower(), p["email"].lower())
    return known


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
