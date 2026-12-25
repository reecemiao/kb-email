"""Microsoft Teams chats -> the same message records as mail (one record per chat per day).

Getting chats out of Teams is up to what your tenant allows (docs/teams.md). kbmail imports
chats copied from the Teams window: `kbmail teams paste` reads what Ctrl+A, Ctrl+C copied from a
chat, and `kbmail teams import-text` reads the same kind of text from files. Messages already
imported are recognised (same speaker, minute and text) and not added again.

Because chat-days become ordinary records (source: teams), labeling, area calibration,
KB selection, people inference and the wiki all work on Teams unchanged.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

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
    stats: dict | None = None,
) -> str:
    """Merge `messages` into the stored chat-day and (re)write its record. Returns record id.

    A message counts as already there when the same speaker wrote the same text in the same
    minute, so overlapping copies of a chat add only what is new. Duplicates already stored
    are dropped. `stats` collects "added" and "removed" counts.
    """
    raw_p = _raw_path(ws, chat_key, day)
    raw_p.parent.mkdir(parents=True, exist_ok=True)
    loaded = json.loads(raw_p.read_text(encoding="utf-8")) if raw_p.exists() else {}
    stored: dict[str, dict] = {}
    seen: set[str] = set()
    for k, m in loaded.items():
        if content_key(m) not in seen:
            seen.add(content_key(m))
            stored[k] = m
    removed = len(loaded) - len(stored)
    before = len(stored)
    for m in messages:
        if m["id"] in stored or content_key(m) not in seen:
            stored[m["id"]] = m
            seen.add(content_key(m))
    added = len(stored) - before
    if stats is not None:
        stats["added"] = stats.get("added", 0) + added
        stats["removed"] = stats.get("removed", 0) + removed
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
    meta["updated_at"] = now_iso() if added or removed or not old else (old or {}).get("updated_at", "")
    write_message(ws, meta, body)
    index.upsert(meta)
    return mid


def _remove_outdated_files(ws: Workspace, rec: dict) -> None:
    """A chat-day's file is named after its first message. A copy that has an earlier one gives it a new name."""
    current = ws.path(rec["path"])
    for p in current.parent.glob(f"*_{rec['id']}.md"):
        if p != current:
            try:
                p.unlink()
            except OSError:
                pass  # open in another program: next time


def _raw_path(ws: Workspace, chat_key: str, day: str):
    return ws.path("data/messages/teams/_raw", short_hash(chat_key, 12), f"{day}.json")


def content_key(m: dict) -> str:
    """Speaker, minute and whitespace-normalised text: the same message copied twice has the same key."""
    name = (m.get("from") or {}).get("name") or m.get("name") or ""
    text = re.sub(r"\s+", " ", m.get("text") or "").strip().lower()
    return f"{name.strip().lower()}|{(m.get('time') or '')[:16]}|{text}"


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
# Any date with "/", "-", "." or 年月日 between its numbers, and a time.
_STAMP_RE = re.compile(
    r"(?:(?P<date>\d{1,4}[/.年月-]\d{1,2}(?:[/.月-]\d{1,4})?)日?,?\s+)?"
    r"(?P<h>\d{1,2}):(?P<min>\d{2})(?::(?P<s>\d{2}))?\s*(?:(?P<half>[ap])\.?m\.?)?",
    re.I,
)


def _norm_ts(text: str) -> str:
    """'下午 1:05' -> '1:05 PM' (Chinese puts AM/PM before the time)."""
    t = re.sub(
        r"(上午|下午|早上|中午|晚上)\s*(\d{1,2}:\d{2}(?::\d{2})?)",
        lambda m: m.group(2) + (" AM" if m.group(1) in ("上午", "早上") else " PM"),
        text,
    )
    return re.sub(r"\s+", " ", t).strip()


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_RELATIVE = re.compile(r"(?i)^(today|yesterday|" + "|".join(_WEEKDAYS) + r")\s+(.+)$")


def _parse_ts(text: str, fallback: datetime, day_first: bool = False) -> datetime | None:
    """A Teams timestamp, or None when the text isn't one. Without a year it is the latest such date not after
    `fallback`; 'Yesterday 9:05 AM' and 'Monday 3:15 PM' count back from `fallback`. `day_first` says how to read
    05/11; in 24/11 the day comes first in any case."""
    t = _norm_ts(text)
    rel = _RELATIVE.match(t)
    if rel:
        word = rel.group(1).lower()
        if word in ("today", "yesterday"):
            back = 0 if word == "today" else 1
        else:  # the last such weekday before today (Teams writes 'Yesterday' and times for today)
            back = (fallback.weekday() - _WEEKDAYS.index(word)) % 7 or 7
        return _parse_ts(rel.group(2), fallback - timedelta(days=back), day_first)
    m = _STAMP_RE.fullmatch(t)
    if not m:
        return None
    hour = int(m["h"]) if not m["half"] else int(m["h"]) % 12 + (12 if m["half"].lower() == "p" else 0)
    years: range | list[int] = range(fallback.year, fallback.year - 5, -1)  # a 29 February may be four years ago
    if not m["date"]:
        month, day = fallback.month, fallback.day
    else:
        parts = re.findall(r"\d+", m["date"])
        if len(parts[0]) > 2:
            parts = [*parts[1:], parts[0]]
        elif int(parts[0]) > 12 or "." in m["date"] or (day_first and int(parts[1]) <= 12 and "月" not in m["date"]):
            parts[:2] = parts[1], parts[0]
        month, day = int(parts[0]), int(parts[1])
        if len(parts) > 2:
            years = [int(parts[2]) + (2000 if len(parts[2]) == 2 else 0)]
    for year in years:
        try:
            dt = datetime(year, month, day, hour, int(m["min"]), int(m["s"] or 0)).astimezone()
        except ValueError:
            continue
        if len(years) == 1 or dt.date() <= fallback.date() + timedelta(days=1):  # 12/30 copied on 1/2 is last year's
            return dt
    return None


def _day_first(text: str) -> tuple[bool, bool]:
    """(whether a copied text writes the day before the month, whether that is certain).

    One number over 12 shows it for all dates of a copy (24/11). When all of them can be read both ways (05/11), the
    clock is a hint: Teams in US English writes 11/05 5:58 PM, in other kinds of English 05/11 17:58 or 5:58 pm."""
    unclear = us_clock = False
    for line in map(str.strip, text.split("\n")):
        header = _BRACKET_HEADER.match(line)
        m = _STAMP_RE.fullmatch(_norm_ts(header["ts"] if header else line))
        if not m:
            continue
        us_clock |= (m["half"] or "").isupper()
        if re.match(r"\d{1,2}[/-]", m["date"] or ""):
            a, b = map(int, re.findall(r"\d+", m["date"])[:2])
            if max(a, b) > 12:
                return a > 12, True
            unclear |= a != b
    return unclear and _LIST_MARK in text and not us_clock, not unclear


def parse_pasted_chat(text: str, fallback: datetime, day_first: bool = False) -> list[dict]:
    """Split text copied from Teams into messages. Handles '[time] Name: text' and 'Name / time / text'."""
    lines = text.replace("\r\n", "\n").split("\n")
    msgs: list[dict] = []
    cur: dict | None = None

    def when(ts: str) -> datetime | None:
        ts = _norm_ts(ts)
        return _parse_ts(ts, fallback, day_first) if _TS_LINE.match(ts) else None

    def start(name, time, first=""):
        nonlocal cur
        cur = {"name": name.strip(), "time": time, "lines": [first] if first else []}
        msgs.append(cur)

    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        m = _BRACKET_HEADER.match(line.strip())
        if m and (time := when(m.group("ts"))):
            start(m.group("name"), time, m.group("text") or "")
        elif (
            line.strip()
            and len(line.strip()) <= 60
            and i + 1 < len(lines)
            and not _TS_LINE.match(line)
            and (time := when(lines[i + 1]))
        ):
            start(line, time)
            i += 1
        elif cur is not None:
            cur["lines"].append(line)
        elif line.strip():
            start("(unknown)", fallback, line)
        i += 1
    out = []
    for n, m in enumerate(msgs):
        body = "\n".join(m["lines"]).strip()
        if not body:
            continue
        key = f"{m['name']}|{m['time'].isoformat()}|{body[:200]}|{n if m['name'] == '(unknown)' else ''}"
        out.append({"id": "p" + short_hash(key, 12), "time": m["time"].isoformat(), "name": m["name"], "text": body})
    return out


# ---------------------------------------------------------------- Ctrl+A, Ctrl+C in the new Teams

# Selecting all in a chat copies the whole window: the chat list and its accessibility labels, the
# chat's name, its tabs, then "Message List" and one block per message:
#
#   <start of the text>... by <Name>[, has an attachment.]   summary line (screen-reader text)
#   <Name> / <time>                                         either order (time first for your own)
#   <the full text>
#   ❤️ / 1 Heart reaction.                                  reactions, dropped
_LIST_MARK = "Message List"
_WINDOW_LABELS = {"chat", "shared", "recap", "files", "photos", "notes", "q&a", "whiteboard", "has context menu"}
_WINDOW_TS = re.compile(
    r"(?i)^(?:(?:today|yesterday|" + "|".join(_WEEKDAYS) + r")\s+)?"
    r"(?:\d{1,2}/\d{1,2}(?:/\d{2,4})?,?\s+)?\d{1,2}:\d{2}(?:\s*[ap]\.?m\.?)?$"
)
_REACTION_COUNT = re.compile(r"(?i)^\d+\s+\S.{0,40}\s+reactions?\.?$")
_DIVIDER = re.compile(
    r"(?i)^(?:today|yesterday|last read|new messages?|" + "|".join(_WEEKDAYS) + r"|"
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december)"
    r"\s+\d{1,2}(?:,\s*\d{4})?)$"
)
_BODY_NOISE = {"has context menu", "edited"}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _header_preview(line: str, name: str) -> str | None:
    """The summary line's text before ' by <name>', or None when the line isn't one for `name`."""
    i = line.rfind(" by " + name)
    if i < 0:
        return None
    rest = line[i + 4 + len(name) :]
    return line[:i] if rest == "" or rest.startswith(",") else None


def _starts_like(text: str, preview: str) -> bool:
    p = _norm(re.sub(r"(\.\.\.|…)\s*$", "", preview))[:40]
    return bool(p) and _norm(text).startswith(p)


def _window_title(head: list[str]) -> str | None:
    """The chat's name: the last line before its tabs (Chat, Shared, Recap, ...) above the message list."""
    for line in reversed(head):
        t = line.strip()
        if t and t.lower() not in _WINDOW_LABELS:
            return t if len(t) <= 120 else None
    return None


def _clean_body(lines: list[str]) -> str:
    out: list[str] = []
    for raw in lines:
        t = raw.strip()
        if t.lower() in _BODY_NOISE or _DIVIDER.match(t):
            continue
        if _REACTION_COUNT.match(t):  # '1 Heart reaction.' and the emoji line(s) above it
            while out and (not out[-1].strip() or not re.search(r"\w", out[-1])):
                out.pop()
            continue
        out.append(raw.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def parse_teams_window(text: str, fallback: datetime, day_first: bool = False) -> tuple[str | None, list[dict]]:
    """(chat name, messages) from a Ctrl+A copy of a chat in the new Teams; (None, []) for other text."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    marks = [i for i, line in enumerate(lines) if line.strip() == _LIST_MARK]
    if not marks:
        return None, []
    title = _window_title(lines[: marks[0]])
    rows = lines[marks[0] + 1 :]
    msgs: list[dict] = []
    speakers: list[str] = []

    def when(ts: str) -> datetime | None:
        return _parse_ts(ts, fallback, day_first) if _WINDOW_TS.match(ts) else None

    def nonblank(start: int, count: int) -> list[tuple[int, str]]:
        found = []
        for j in range(start, min(start + 8, len(rows))):
            if rows[j].strip():
                found.append((j, rows[j].strip()))
                if len(found) == count:
                    break
        return found

    def header_at(i: int):
        line = rows[i].strip()
        if " by " not in line:
            return None
        nxt = nonblank(i + 1, 3)
        if len(nxt) >= 2:  # summary line, then name and time in either order
            (_, a), (j2, b) = nxt[:2]
            for ts, name in ((a, b), (b, a)):
                if (time := when(ts)) and not when(name) and len(name) <= 80:
                    preview = _header_preview(line, name)
                    if preview is not None:
                        return name, time, j2 + 1, preview
        # A follow-up message by someone already seen may come without name and time: accept it only
        # when its summary is the start of the text below it.
        for name in speakers:
            preview = _header_preview(line, name)
            if preview is None:
                continue
            time = when(nxt[0][1]) if nxt else None
            rest = nxt[1:] if time else nxt
            if rest and _starts_like(rest[0][1], preview):
                return name, time, rest[0][0], preview
        return None

    cur: dict | None = None
    i = 0
    while i < len(rows):
        hit = header_at(i)
        if hit:
            name, time, nxt_i, preview = hit
            cur = {"name": name, "time": time or (cur["time"] if cur else fallback), "lines": [], "preview": preview}
            msgs.append(cur)
            if name not in speakers:
                speakers.append(name)
            i = nxt_i
            continue
        if cur is not None:
            cur["lines"].append(rows[i])
        i += 1
    out = []
    for m in msgs:
        body = _clean_body(m["lines"]) or re.sub(r"\s*(\.\.\.|…)\s*$", "", m["preview"]).strip()
        if not body:
            continue
        rec = {"time": m["time"].isoformat(), "name": m["name"], "text": body}
        out.append({"id": "w" + short_hash(content_key(rec), 12), **rec})
    return title, out


# ---------------------------------------------------------------- importing


def read_clipboard() -> str:
    """Text on the clipboard: pywin32 on Windows; pbpaste, wl-paste or xclip elsewhere."""
    try:
        import win32clipboard  # type: ignore
    except ImportError:
        win32clipboard = None
    if win32clipboard is not None:
        import time

        for _ in range(10):  # another program may hold the clipboard for a moment
            try:
                win32clipboard.OpenClipboard()
            except Exception:
                time.sleep(0.2)
                continue
            try:
                fmt = getattr(win32clipboard, "CF_UNICODETEXT", 13)
                return win32clipboard.GetClipboardData(fmt) if win32clipboard.IsClipboardFormatAvailable(fmt) else ""
            finally:
                win32clipboard.CloseClipboard()
        raise RuntimeError("another program is using the clipboard; try again")
    import shutil
    import subprocess

    for cmd in (["pbpaste"], ["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"]):
        if shutil.which(cmd[0]):
            return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    raise RuntimeError("can't read the clipboard here; save the text to a file and use `kbmail teams import-text`")


def import_chat_text(
    ws: Workspace,
    text: str,
    fallback: datetime,
    title: str | None = None,
    default_title: str | None = None,
    dry_run: bool = False,
    log=print,
) -> dict:
    """Import one chat's copied text. The chat's name comes from --title, the copied window, or `default_title`."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    day_first, certain = _day_first(text)
    if not certain and (setting := ws.cfg("teams.day_first")) is not None:
        day_first, certain = setting, True
    detected, parsed = parse_teams_window(text, fallback, day_first)
    if not parsed:
        parsed = parse_pasted_chat(text, fallback, day_first)
    chat_title = title or detected or default_title
    if not chat_title:
        raise RuntimeError("couldn't find the chat's name in the copied text; give it with --title")
    known = known_names(ws)  # display names -> addresses seen in mail, so people inference links them up
    people: dict[str, dict] = {}
    days_map: dict[str, list[dict]] = {}
    for m in parsed:
        person = people.setdefault(m["name"], {"name": m["name"], "email": known.get(m["name"].lower(), "")})
        day = parse_dt(m["time"]).strftime("%Y-%m-%d")
        days_map.setdefault(day, []).append({"id": m["id"], "time": m["time"], "from": person, "text": m["text"]})
    chat_key = "paste:" + chat_title.lower()
    stats = {"added": 0, "removed": 0}
    if dry_run:
        for day, msgs in days_map.items():
            p = _raw_path(ws, chat_key, day)
            have = {content_key(m) for m in (json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}).values()}
            stats["added"] += len({content_key(m) for m in msgs} - have)
    else:
        index = message_index(ws)
        members = list(people.values())
        written = [
            write_chat_day(ws, index, chat_key, chat_title, "pasted", members, day, msgs, "paste", stats)
            for day, msgs in days_map.items()
        ]
        index.save()
        for mid in written:
            _remove_outdated_files(ws, index.get(mid))
    days = sorted(days_map)
    span = f", {days[0]} to {days[-1]}" if days else ""
    log(
        f"  {chat_title}: {len(parsed)} message(s) copied, {stats['added']} new, "
        f"{len(parsed) - stats['added']} already imported{span}"
        + (f"; removed {stats['removed']} duplicate(s) stored earlier" if stats["removed"] else "")
        + (" (dry run: nothing written)" if dry_run else "")
    )
    if not certain:
        log(
            f"  Dates like 05/11 were read as {'5 November' if day_first else 'May 11'}. If that is wrong, set "
            f"`teams.day_first: {str(not day_first).lower()}` in kbmail.yaml and import the chat again."
        )
    return {"title": chat_title, "messages": len(parsed), "new": stats["added"], "days": len(days_map), **stats}


def paste(ws: Workspace, title: str | None = None, dry_run: bool = False, log=print) -> dict:
    """Import the chat on the clipboard: in Teams, click into the chat, press Ctrl+A, then Ctrl+C."""
    text = read_clipboard()
    if not text.strip():
        raise RuntimeError(
            "the clipboard is empty: in Teams, click into the chat's messages, press Ctrl+A, then Ctrl+C"
        )
    r = import_chat_text(ws, text, datetime.now().astimezone(), title=title, dry_run=dry_run, log=log)
    if not r["messages"]:
        raise RuntimeError(
            "no messages found on the clipboard: in Teams, click into the chat's messages, press Ctrl+A, then Ctrl+C"
        )
    if not dry_run:
        ws.record_run("export_teams", messages=r["new"], records=r["days"], route="paste")
    return r


def import_text(ws: Workspace, paths: list[str], title: str | None = None, dry_run: bool = False, log=print) -> dict:
    """Import chats copied from the Teams window and saved as text files (one file per chat)."""
    from pathlib import Path

    n_msgs = n_new = n_days = 0
    for f in [Path(x) for x in paths]:
        text = f.read_text(encoding="utf-8-sig", errors="replace")
        fallback = datetime.fromtimestamp(f.stat().st_mtime).astimezone()
        r = import_chat_text(
            ws, text, fallback, title=title, default_title=f.stem.replace("_", " "), dry_run=dry_run, log=log
        )
        n_msgs += r["messages"]
        n_new += r["new"]
        n_days += r["days"]
    if not dry_run:
        ws.record_run("export_teams", messages=n_new, records=n_days, route="paste")
    log(f"Teams (pasted text): {n_msgs} message(s), {n_new} new, in {n_days} chat-day(s).")
    return {"messages": n_msgs, "new": n_new, "records": n_days}
