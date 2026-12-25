"""Outlook export via pywin32 (Windows + classic Outlook desktop only).

Design notes
------------
* Delta: per-folder watermark (newest ReceivedTime exported) in
  state/export_state.json; the next run starts at watermark - overlap_hours and
  de-duplicates against state/index.jsonl, so nothing is exported twice.
* Folder iteration sorts by ReceivedTime descending and stops at the cut-off
  instead of using Items.Restrict, which avoids locale-dependent date strings.
* pywin32 returns Outlook local times tagged as UTC; `com_dt` re-reads the
  wall-clock value as local time.
* The calendar needs Restrict (recurring series expand to unbounded lists),
  but results are still range-checked in Python. The calendar files mirror
  Outlook: an event that is no longer in the exported window (moved, cancelled,
  deleted) is removed.
* New Outlook (the WebView-based "new Outlook for Windows") has no COM API.
  Use classic Outlook, or import saved mail with `kbmail import-eml`.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from kbmail.noise import is_empty_notice, strip_join_blocks, strip_meeting_links
from kbmail.records import calendar_index, message_id_for, message_index, message_paths, write_message
from kbmail.textutil import dump_frontmatter, now_iso, parse_dt, short_hash, slugify
from kbmail.workspace import Workspace, WorkspaceError

OL_DEFAULT_FOLDERS = {"inbox": 6, "sent": 5, "deleted": 3, "outbox": 4, "drafts": 16, "junk": 23, "calendar": 9}
OL_MAIL = 43
OL_MEETING_CLASSES = {53, 54, 55, 56, 57}
OL_MEETING_CANCELED = {5, 7}  # MeetingStatus of a meeting that is cancelled, but still in the calendar
OL_ATT_OLE = 6
PR_SMTP_ADDRESS = "http://schemas.microsoft.com/mapi/proptag/0x39FE001E"
PR_SENDER_SMTP = "http://schemas.microsoft.com/mapi/proptag/0x5D01001F"
PR_INTERNET_MESSAGE_ID = "http://schemas.microsoft.com/mapi/proptag/0x1035001F"
PR_ATTACH_CONTENT_ID = "http://schemas.microsoft.com/mapi/proptag/0x3712001F"
PR_MESSAGE_CLASS = "http://schemas.microsoft.com/mapi/proptag/0x001A001F"  # item.MessageClass can hide S/MIME
PR_SECURITY_FLAGS = "http://schemas.microsoft.com/mapi/proptag/0x6E010003"  # 1: encrypted, 2: signed
SKIP_FOLDER_NAMES = {
    "deleted items",
    "junk email",
    "outbox",
    "drafts",
    "sync issues",
    "conversation history",
    "rss feeds",
    "rss subscriptions",
    # Simplified Chinese Outlook
    "已删除邮件",
    "垃圾邮件",
    "发件箱",
    "草稿",
    "同步问题",
    "对话历史记录",
    "rss 源",
    "rss 订阅",
}

EXPORT_STATE = "state/export_state.json"
# {"set": message id -> kbmail's category on it, "gone": message id -> category that could not be set on it}
TAGS = "state/outlook_tags.json"
CATEGORY_COLORS = {"ingested": 5, "selected": 4}  # green and yellow in Outlook's list of categories


class OutlookUnavailable(RuntimeError):
    pass


def connect():
    try:
        import win32com.client  # type: ignore
    except ImportError as e:  # pragma: no cover - Windows only
        raise OutlookUnavailable(
            "pywin32 is not installed or this is not Windows. Install with `pip install pywin32` on Windows "
            "with classic Outlook. On other machines use `kbmail import-eml`."
        ) from e
    app = win32com.client.Dispatch("Outlook.Application")
    return app.GetNamespace("MAPI")


def com_dt(value) -> datetime | None:
    """Convert a COM date to an aware local datetime (see module notes)."""
    if value is None:
        return None
    try:
        if value.year >= 4500:  # Outlook's "None" date (1/1/4501)
            return None
        naive = datetime(value.year, value.month, value.day, value.hour, value.minute, value.second)
    except (AttributeError, ValueError):
        return None
    return naive.astimezone()


# Outlook hands out UTF-16; half an emoji (cut in two by some mail system) can't be saved as UTF-8.
_HALF_CHARACTER_RE = re.compile("[\ud800-\udfff]")


def _safe(fn, default=None):
    try:
        v = fn()
    except Exception:  # COM raises pywintypes.com_error for missing properties
        return default
    if isinstance(v, str):
        return _HALF_CHARACTER_RE.sub("\ufffd", v)
    return default if v is None else v


def _message_key(item) -> tuple[str, str, str]:
    """(kbmail's id, Internet Message-ID, EntryID) of a mail. The EntryID changes when the mail is moved."""
    imid = _safe(lambda: item.PropertyAccessor.GetProperty(PR_INTERNET_MESSAGE_ID), "")
    entry_id = _safe(lambda: item.EntryID, "")
    return message_id_for(imid or entry_id), imid, entry_id


def _list_separator() -> str:
    """Outlook writes the categories of an item one after the other, with the list separator of Windows in between."""
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\International") as key:
            return winreg.QueryValueEx(key, "sList")[0].strip() or ","
    except (ImportError, OSError):
        return ","


def _categories(value: str | None) -> list[str]:
    return [c.strip() for c in (value or "").split(_list_separator()) if c.strip()]


def _category_names(ws: Workspace) -> dict[str, str]:
    """kbmail's own category for each state of a mail in the knowledge base; an empty setting switches one off."""
    names = {state: ws.cfg(f"outlook.category_{state}").strip() for state in CATEGORY_COLORS}
    for state, name in names.items():
        if _list_separator() in name:
            raise WorkspaceError(f"outlook.category_{state}: a category can't have a {_list_separator()!r} in its name")
    return {state: name for state, name in names.items() if name}


# ---------------------------------------------------------------- addresses


def sender_of(item) -> dict:
    name = _safe(lambda: item.SenderName, "")
    addr = _safe(lambda: item.SenderEmailAddress, "")
    if _safe(lambda: item.SenderEmailType, "") == "EX":
        smtp = _safe(lambda: item.PropertyAccessor.GetProperty(PR_SENDER_SMTP), "")
        if not smtp:
            smtp = _safe(lambda: item.Sender.GetExchangeUser().PrimarySmtpAddress, "")
        addr = smtp or addr
    return {"name": name, "email": (addr or "").lower()}


def recipient_smtp(r) -> str:
    smtp = _safe(lambda: r.PropertyAccessor.GetProperty(PR_SMTP_ADDRESS), "")
    if not smtp:
        smtp = _safe(lambda: r.AddressEntry.GetExchangeUser().PrimarySmtpAddress, "")
    if not smtp:
        smtp = _safe(lambda: r.Address, "")
    return (smtp or "").lower() if "@" in (smtp or "") else ""


def recipients_of(item) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {"to": [], "cc": [], "bcc": []}
    kinds = {1: "to", 2: "cc", 3: "bcc"}
    recips = _safe(lambda: item.Recipients)
    if recips is None:
        return out
    for i in range(1, _safe(lambda: recips.Count, 0) + 1):
        r = _safe(lambda: recips.Item(i))
        if r is None:
            continue
        kind = kinds.get(_safe(lambda: r.Type, 1), "to")
        out[kind].append({"name": _safe(lambda: r.Name, ""), "email": recipient_smtp(r)})
    return out


# ---------------------------------------------------------------- folders


def _walk(folder, include_subfolders: bool):
    yield folder
    if include_subfolders:
        for i in range(1, _safe(lambda: folder.Folders.Count, 0) + 1):
            sub = folder.Folders.Item(i)
            if _safe(lambda: sub.DefaultItemType, 0) == 0:  # mail; a calendar or contacts folder can't be exported
                yield from _walk(sub, True)


def folder_by_path(ns, path: str):
    """Resolve 'Inbox/Projects/X' (relative to the default store) or '\\\\Store Name\\Folder\\Sub'."""
    path = path.strip()
    if path.startswith("\\\\"):
        parts = [p for p in path.split("\\") if p]
        folder = ns.Folders.Item(parts[0])
        rest = parts[1:]
    else:
        parts = [p for p in re.split(r"[\\/]", path) if p]
        first = parts[0].lower()
        if first in OL_DEFAULT_FOLDERS:
            folder = ns.GetDefaultFolder(OL_DEFAULT_FOLDERS[first])
        else:
            root = ns.GetDefaultFolder(6).Parent
            folder = root.Folders.Item(parts[0])
        rest = parts[1:]
    for name in rest:
        folder = folder.Folders.Item(name)
    return folder


def resolve_folders(
    ns, folders: list[str], include_subfolders: bool, all_folders: bool, extra: list[str]
) -> list[tuple[object, bool]]:
    """Return [(folder, is_sent)] to export."""
    sent_path = _safe(lambda: ns.GetDefaultFolder(5).FolderPath, "")
    chosen = []
    if all_folders:
        root = ns.GetDefaultFolder(6).Parent
        for i in range(1, root.Folders.Count + 1):
            f = root.Folders.Item(i)
            if _safe(lambda: f.DefaultItemType, 0) != 0:  # 0 = olMailItem
                continue
            if f.Name.lower() in SKIP_FOLDER_NAMES:
                continue
            chosen.extend(_walk(f, True))  # "all" includes subfolders such as Inbox/Projects
    else:
        for name in folders:
            key = name.lower()
            f = ns.GetDefaultFolder(OL_DEFAULT_FOLDERS[key]) if key in OL_DEFAULT_FOLDERS else folder_by_path(ns, name)
            chosen.extend(_walk(f, include_subfolders))
    for p in extra or []:
        chosen.extend(_walk(folder_by_path(ns, p), include_subfolders))
    seen, out = set(), []
    for f in chosen:
        fp = f.FolderPath
        if fp in seen:
            continue
        seen.add(fp)
        out.append((f, fp == sent_path or fp.startswith(sent_path + "\\")))
    return out


def folder_label(folder, kind: str) -> str:
    """`email folder "Inbox\\Projects" [me@contoso.com]` for progress logs.

    FolderPath is `\\\\<store>\\<path>`; show the path inside the store (Name alone is ambiguous
    for subfolders like "Archive") and the store, which tells shared/secondary mailboxes apart.
    """
    fpath = _safe(lambda: folder.FolderPath, "") or ""
    store, _, inner = fpath.lstrip("\\").partition("\\")
    name = inner or _safe(lambda: folder.Name, "") or fpath
    return f'{kind} folder "{name}"' + (f" [{store}]" if store else "")


# ---------------------------------------------------------------- mail export


def _save_attachments(ws: Workspace, item, files_dir: Path, html: str, max_bytes: int) -> list[dict]:
    atts = []
    coll = _safe(lambda: item.Attachments)
    for i in range(1, _safe(lambda: coll.Count, 0) + 1):
        a = _safe(lambda: coll.Item(i))
        if a is None or _safe(lambda: a.Type, 1) == OL_ATT_OLE:
            continue
        name = _safe(lambda: a.FileName, "") or _safe(lambda: a.DisplayName, f"attachment{i}")
        size = _safe(lambda: a.Size, 0)
        cid = _safe(lambda: a.PropertyAccessor.GetProperty(PR_ATTACH_CONTENT_ID), "") or ""
        inline = bool(cid) and f"cid:{cid}" in (html or "")
        rec = {"name": name, "bytes": size, "inline": inline}
        if cid:
            rec["content_id"] = cid
        if size > max_bytes:
            rec["skipped"] = f"larger than {max_bytes // 1_000_000} MB"
        else:
            files_dir.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:150] or f"attachment{i}"
            dst = files_dir / f"{i:02d}_{safe}"
            try:
                a.SaveAsFile(str(dst))
                rec["file"] = ws.rel(dst)
            except Exception as e:  # pragma: no cover
                rec["skipped"] = f"save failed: {e}"
        atts.append(rec)
    return atts


def export_item(
    ws: Workspace, item, folder, is_sent: bool, index, force: bool, stats: dict | None = None
) -> str | None:
    """Export one mail/meeting item. Returns the message id, or None when skipped."""
    cls = _safe(lambda: item.Class, 0)
    if cls != OL_MAIL and cls not in OL_MEETING_CLASSES:
        return None
    mid, imid, entry_id = _message_key(item)
    if mid in index and not force:
        return None
    received = (
        com_dt(_safe(lambda: item.ReceivedTime)) or com_dt(_safe(lambda: item.SentOn)) or datetime.now().astimezone()
    )
    sender = sender_of(item)
    recips = recipients_of(item)
    me = ws.me_emails
    direction = "sent" if is_sent or (sender["email"] and sender["email"] in me) else "received"
    meta = {
        "id": mid,
        "source": "outlook",
        "kind": "email" if cls == OL_MAIL else "meeting_item",
        "folder": _safe(lambda: folder.Name, ""),
        "folder_path": _safe(lambda: folder.FolderPath, ""),
        "direction": direction,
        "date": received.replace(microsecond=0).isoformat(),
        "subject": _safe(lambda: item.Subject, "") or "",
        "from": sender,
        "to": recips["to"],
        "cc": recips["cc"],
        "bcc": recips["bcc"],
        "conversation_id": _safe(lambda: item.ConversationID, ""),
        "conversation_topic": _safe(lambda: item.ConversationTopic, ""),
        "internet_message_id": imid,
        "entry_id": entry_id,
        "store_id": _safe(lambda: folder.StoreID, ""),
        "importance": {0: "low", 1: "normal", 2: "high"}.get(_safe(lambda: item.Importance, 1), "normal"),
        # without kbmail's own: area calibration looks for categories that say something about the area
        "categories": [
            c for c in _categories(_safe(lambda: item.Categories, "")) if c not in _category_names(ws).values()
        ],
        "message_class": _safe(lambda: item.MessageClass, ""),
    }
    o = ws.config["outlook"]
    body = _safe(lambda: item.Body, "") or ""
    if o.get("strip_join_info", True):
        body = strip_join_blocks(body)
    if o.get("skip_meeting_responses", True) and is_empty_notice(ws, meta, body):
        if stats is not None:
            stats["skipped_notices"] = stats.get("skipped_notices", 0) + 1
        return None
    if len(body) > o["max_body_chars"]:
        body = body[: o["max_body_chars"]] + "\n\n[… truncated by kbmail]"
    _, files_dir = message_paths(ws, meta)
    html = ""
    if o["save_html"] and _safe(lambda: item.BodyFormat, 1) == 2:
        html = _safe(lambda: item.HTMLBody, "") or ""
        if html:
            files_dir.mkdir(parents=True, exist_ok=True)
            (files_dir / "body.html").write_text(html, encoding="utf-8", newline="\n")
            meta["html_file"] = ws.rel(files_dir / "body.html")
    meta["attachments"] = (
        _save_attachments(ws, item, files_dir, html, int(o["attachment_max_mb"] * 1_000_000))
        if o["save_attachments"]
        else []
    )
    write_message(ws, meta, body)
    index.upsert(meta)
    return mid


def export_mail(
    ws: Workspace,
    days: int | None = None,
    include_subfolders: bool | None = None,
    all_folders: bool | None = None,
    folders: list[str] | None = None,
    force: bool = False,
    log=print,
) -> dict:
    ns = connect()
    o = ws.config["outlook"]
    include_subfolders = o["include_subfolders"] if include_subfolders is None else include_subfolders
    if all_folders is None:
        all_folders = o["all_folders"] and not folders  # `--folder` beats the setting
    state = ws.load_json(EXPORT_STATE, {"folders": {}})
    index = message_index(ws)
    now = datetime.now().astimezone()
    summary = {"exported": 0, "skipped_existing": 0, "skipped_notices": 0, "failed": [], "folders": {}}
    for folder, is_sent in resolve_folders(
        ns, folders or o["folders"], include_subfolders, all_folders, o.get("extra_folders") or []
    ):
        fpath = folder.FolderPath
        fstate = state["folders"].get(fpath, {})
        if days is not None:
            since = now - timedelta(days=days)
        elif fstate.get("last_received"):
            since = parse_dt(fstate["last_received"]) - timedelta(hours=o["overlap_hours"])
        else:
            since = now - timedelta(days=o["days"])
        label = folder_label(folder, "email")
        log(f"Exporting {label} (since {since:%Y-%m-%d %H:%M}) …")
        items = folder.Items
        items.Sort("[ReceivedTime]", True)
        item = items.GetFirst()
        newest = parse_dt(fstate.get("last_received")) if fstate.get("last_received") else None
        n_new = n_seen = 0
        failed_at: list[datetime] = []
        skipped_before = summary["skipped_notices"]
        while item is not None:
            rt = com_dt(_safe(lambda: item.ReceivedTime))
            if rt is not None and rt < since:
                break
            n_seen += 1
            try:
                mid = export_item(ws, item, folder, is_sent, index, force, summary)
            except Exception as e:  # one damaged item must not keep all other mail out of the export
                mid = None
                failed_at.append(rt or now)
                subject = _safe(lambda: item.Subject, "")
                error = f"{type(e).__name__}: {e}"
                summary["failed"].append(f"mail '{subject}' ({rt or now:%Y-%m-%d %H:%M}) in {label}: {error}")
                if len(failed_at) <= 10:  # a full disk makes every item fail
                    log(f"  not exported: {summary['failed'][-1]}")
            if mid:
                n_new += 1
            if rt and (newest is None or rt > newest):
                newest = rt
            if n_new and n_new % 100 == 0:
                index.save()
                log(f"  … {n_new} emails exported from {label}")
            item = items.GetNext()
        if failed_at and newest:
            # The next runs start before the item that failed, so it is tried again while a first export would
            # still look that far back.
            newest = max(min(newest, *failed_at), now - timedelta(days=o["days"]))
        state["folders"][fpath] = {
            "last_received": newest.isoformat() if newest else fstate.get("last_received"),
            "last_run": now_iso(),
            "since_used": since.isoformat(),
        }
        summary["folders"][fpath] = {"new": n_new, "seen": n_seen, "since": since.isoformat()}
        n_notices = summary["skipped_notices"] - skipped_before
        summary["exported"] += n_new
        summary["skipped_existing"] += n_seen - n_new - n_notices - len(failed_at)
        skipped = f", {n_notices} meeting response(s)/cancellation(s) without a comment skipped" if n_notices else ""
        skipped += f", {len(failed_at)} FAILED (tried again next time)" if failed_at else ""
        log(f"Done {label}: {n_new} new email(s) / {n_seen} in window{skipped}")
    index.save()
    ws.save_json(EXPORT_STATE, state)
    ws.record_run(
        "export_mail",
        exported=summary["exported"],
        skipped_notices=summary["skipped_notices"],
        failed=len(summary["failed"]),
    )
    return summary


# ---------------------------------------------------------------- calendar


def _clear_day(day: datetime, step: int) -> datetime:
    """`day`, or the nearest one (backwards or forwards) that can't be taken for a month: with British, German and
    many other regional settings, Windows reads 01/02/2027 as 1 February."""
    while day.day <= 12:
        day += timedelta(days=step)
    return day


def _calendar_window(items, start: datetime, end: datetime):
    """Restrict the (sorted, recurrence-expanded) calendar to [start, end], or a few days more.

    Jet date strings are parsed with the Windows locale, so only unmistakable dates are used and the restriction
    is sanity-checked; if it fails or looks wrong, fall back to walking the sorted items. The caller skips < start
    and stops at > end, so it gets the whole window either way.
    """
    fmt = "%m/%d/%Y %I:%M %p"
    start, end = _clear_day(start, -1), _clear_day(end, 1)
    try:
        r = items.Restrict(f"[Start] >= '{start.strftime(fmt)}' AND [Start] <= '{end.strftime(fmt)}'")
        first = r.GetFirst()
        st = com_dt(_safe(lambda: first.Start)) if first is not None else None
        if st is not None and start - timedelta(days=2) <= st <= end:
            return r, first
    except Exception:
        pass
    return items, items.GetFirst()


def _attendees(item) -> list[dict]:
    out = []
    recips = _safe(lambda: item.Recipients)
    kinds = {1: "required", 2: "optional", 3: "resource"}
    # Recipient.MeetingResponseStatus: what each attendee answered (meetings I organize).
    responses = {1: "organizer", 2: "tentative", 3: "accepted", 4: "declined"}
    for i in range(1, _safe(lambda: recips.Count, 0) + 1):
        r = _safe(lambda: recips.Item(i))
        if r is None:
            continue
        a = {
            "name": _safe(lambda: r.Name, ""),
            "email": recipient_smtp(r),
            "type": kinds.get(_safe(lambda: r.Type, 1), "required"),
        }
        resp = responses.get(_safe(lambda: r.MeetingResponseStatus, 0))
        if resp:
            a["response"] = resp
        out.append(a)
    return out


JOIN_INFO_REMOVED = "[online meeting join info removed]"


def _delete_event_file(ws: Workspace, rec: dict) -> None:
    folder, p = ws.path("data/calendar").resolve(), ws.path(rec.get("path") or "").resolve()
    if folder in p.parents:  # whatever the index says: Copilot can edit it
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass  # open in another program; without its index entry nobody reads it


def export_calendar(ws: Workspace, days: int | None = None, future_days: int | None = None, log=print) -> dict:
    ns = connect()
    o = ws.config["outlook"]
    future_days = o["calendar_future_days"] if future_days is None else future_days
    now = datetime.now().astimezone()
    last = ws.last_run("export_calendar")
    if days is None and last:
        # Delta: re-scan from the previous run (events get edited); future events are always re-scanned.
        start = max(parse_dt(last["last_run"]) - timedelta(days=1), now - timedelta(days=o["days"]))
    else:
        start = now - timedelta(days=o["days"] if days is None else days)
    end = now + timedelta(days=future_days)
    cal = ns.GetDefaultFolder(9)
    label = folder_label(cal, "calendar")
    log(f"Exporting {label} (events {start:%Y-%m-%d} to {end:%Y-%m-%d}) …")
    items = cal.Items
    items.Sort("[Start]")
    items.IncludeRecurrences = True
    restricted, item = _calendar_window(items, start, end)
    index = calendar_index(ws)
    exported: set[str] = set()
    outdated: list[dict] = []  # index entries whose file has to go
    # Whether this run gets to see every event of the window. A calendar without a single item isn't loaded yet.
    complete = item is not None
    guard = 0
    while item is not None:
        guard += 1
        st = com_dt(_safe(lambda: item.Start))
        if st is None or guard > 500_000:
            complete = False
        if guard > 500_000 or (st is not None and st > end):
            break
        if st is None or st < start or _safe(lambda: item.MeetingStatus, 0) in OL_MEETING_CANCELED:
            item = restricted.GetNext()
            continue
        gid = _safe(lambda: item.GlobalAppointmentID, "") or _safe(lambda: item.EntryID, "")
        eid = "c" + short_hash(f"{gid}|{st.isoformat()}", 11)
        body = _safe(lambda: item.Body, "") or ""
        location = _safe(lambda: item.Location, "") or ""
        online = bool(re.search(r"teams\.microsoft\.com|zoom\.us|webex", body + location, re.I))
        if o.get("strip_join_info", True):
            body = strip_join_blocks(body, JOIN_INFO_REMOVED)
            location = strip_meeting_links(location)
        body = body[:8000]
        org = _safe(lambda: item.GetOrganizer(), None)
        meta = {
            "id": eid,
            "source": "outlook-calendar",
            "subject": _safe(lambda: item.Subject, "") or "",
            "start": st.isoformat(),
            "end": (com_dt(_safe(lambda: item.End)) or st).isoformat(),
            "location": location,
            "organizer": {
                "name": _safe(lambda: org.Name, "") if org else _safe(lambda: item.Organizer, ""),
                "email": (_safe(lambda: org.GetExchangeUser().PrimarySmtpAddress, "") if org else "").lower(),
            },
            "attendees": _attendees(item),
            "is_recurring": bool(_safe(lambda: item.IsRecurring, False)),
            "is_online": online,
            "response_status": _safe(lambda: item.ResponseStatus, 0),
            "categories": _categories(_safe(lambda: item.Categories, "")),
            "global_id": gid,
        }
        d = ws.path("data", "calendar", st.strftime("%Y-%m"))
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{st.strftime('%Y%m%d-%H%M')}_{eid}_{slugify(meta['subject'], 40)}.md"
        meta["path"] = ws.rel(p)
        meta["date"] = meta["start"]
        p.write_text(dump_frontmatter(meta, body), encoding="utf-8", newline="\n")
        old = index.get(eid)
        if old and old.get("path") != meta["path"]:  # the subject changed, and with it the file name
            outdated.append(old)
        index.upsert(meta)
        exported.add(eid)
        item = restricted.GetNext()
    # Moved, cancelled or deleted since an earlier export (the id includes the start, so a moved event has a new one).
    gone = [
        e
        for e in index.all()
        if complete and e["id"] not in exported and (st := parse_dt(e.get("start"))) and start <= st <= end
    ]
    for e in gone:
        index.remove(e["id"])
    index.save()
    for e in outdated + gone:
        _delete_event_file(ws, e)
    n = len(exported)
    ws.record_run(
        "export_calendar", events=n, removed=len(gone), window_start=start.isoformat(), window_end=end.isoformat()
    )
    removed = f"; {len(gone)} moved or cancelled one(s) removed" if gone else ""
    log(f"Done {label}: {n} event(s) between {start:%Y-%m-%d} and {end:%Y-%m-%d}{removed}")
    return {"events": n, "removed": len(gone)}


# ---------------------------------------------------------------- the knowledge base, seen from Outlook


def _is_protected(item) -> bool:
    """Signed, encrypted or with restricted permissions. Saving such a mail from a program can damage it."""
    cls = _safe(lambda: item.PropertyAccessor.GetProperty(PR_MESSAGE_CLASS), "") or _safe(lambda: item.MessageClass, "")
    flags = _safe(lambda: item.PropertyAccessor.GetProperty(PR_SECURITY_FLAGS), 0)
    return "smime" in cls.lower() or bool(flags) or bool(_safe(lambda: item.Permission, 0))


def _set_category(item, name: str | None, own: set[str]) -> None:
    """Give an item kbmail's category `name` in place of any other of its `own`. The user's categories stay."""
    now = _categories(item.Categories)  # not _safe(): "can't be read just now" must not become "has none"
    new = [c for c in now if c not in own or c == name]
    if name and name not in new:
        new.append(name)
    if new != now:
        item.Categories = f"{_list_separator()} ".join(new)
        item.Save()


def _find_moved(ns, ws: Workspace, wanted: dict[str, datetime], log) -> dict[str, tuple[object, object]]:
    """{id: (item, folder)} of mail that isn't where it was exported from any more: a mail that is moved gets a new
    EntryID. Goes through all mail folders, back to the date of the oldest of it."""
    log(f"Looking for {len(wanted)} mail(s) that were moved or deleted after the export ...")
    oldest = min(wanted.values()) - timedelta(days=1)
    found: dict[str, tuple[object, object]] = {}
    for folder, _ in resolve_folders(ns, [], True, True, ws.config["outlook"].get("extra_folders") or []):
        items = folder.Items
        items.Sort("[ReceivedTime]", True)
        item = items.GetFirst()
        while item is not None and len(found) < len(wanted):
            received = com_dt(_safe(lambda: item.ReceivedTime))
            if received is not None and received < oldest:
                break
            mid = _message_key(item)[0]
            if mid in wanted:
                found.setdefault(mid, (item, folder))
            item = items.GetNext()
    return found


def tag(ws: Workspace, remove: bool = False, limit: int | None = None, dry_run: bool = False, log=print) -> dict:
    """Show in Outlook which mail is in the knowledge base: one category for mail that the wiki has, one for mail that
    is selected and waiting. Only opens mail whose state has changed since the last time, the newest first.
    `remove` takes kbmail's categories off all mail again."""
    from kbmail.kb import where

    index, names = message_index(ws), _category_names(ws)
    state = {"set": {}, "gone": {}} | ws.load_json(TAGS, {})
    done, gone = state["set"], state["gone"]
    states = {mid: s for mid, s in where(ws).items() if (index.get(mid) or {}).get("entry_id")}  # no .eml, no chats
    want = {} if remove else {mid: names[s] for mid, s in states.items() if s in names}
    if remove:
        gone.clear()
        todo = states.keys() | done.keys()
    else:
        todo = {m for m in want.keys() | done.keys() if want.get(m) != done.get(m) and gone.get(m) != want.get(m, "")}
    todo = sorted((m for m in todo if m in index), key=lambda m: index.get(m).get("date", ""), reverse=True)[:limit]

    def line(mid: str) -> str:
        return f"{index.get(mid).get('date', '')[:10]}  {index.get(mid).get('subject', '')}"

    if dry_run:
        for mid in todo[:50]:
            log(f"  {want.get(mid) or '(none)':<12}  {line(mid)}")
        more = f", {len(todo) - 50} more than listed" if len(todo) > 50 else ""
        log(f"{len(todo)} mail(s) to change in Outlook{more}. Nothing has been changed (dry run).")
        return {"changed": 0, "missing": 0, "failed": []}
    changed: Counter = Counter()
    failed: list[str] = []
    protected = 0
    moved: dict[str, datetime] = {}

    def apply(mid: str, item) -> None:
        nonlocal protected
        if _is_protected(item):
            protected += 1
            gone[mid] = want.get(mid, "")
            return
        try:
            _set_category(item, want.get(mid), {*names.values(), done.get(mid)})
        except Exception as e:  # e.g. somebody else's mailbox, or an archive that can't be changed
            failed.append(f"{line(mid)}: {e}")
            gone[mid] = want.get(mid, "")  # not again, until its state changes
            return
        gone.pop(mid, None)
        done.pop(mid, None)
        if mid in want:
            done[mid] = want[mid]
        changed[want.get(mid, "")] += 1

    if todo:
        ns = connect()
        existing = {_safe(lambda: c.Name, "") for c in _safe(lambda: list(ns.Categories), [])}
        for s in names.keys() if want else ():
            if names[s] not in existing:  # it would work without, but have no colour
                _safe(lambda: ns.Categories.Add(names[s], CATEGORY_COLORS[s]))
        try:
            for n, mid in enumerate(todo, 1):
                rec = index.get(mid)
                item = _safe(lambda: ns.GetItemFromID(rec["entry_id"], rec["store_id"]))
                if item is None:
                    moved[mid] = parse_dt(rec["date"])
                else:
                    apply(mid, item)
                if n % 100 == 0:
                    log(f"  … {n} of {len(todo)} mails")
            for mid, (item, folder) in (_find_moved(ns, ws, moved, log) if moved else {}).items():
                index.items[mid] |= {"entry_id": _message_key(item)[2], "store_id": _safe(lambda: folder.StoreID, "")}
                del moved[mid]
                apply(mid, item)
            for mid in moved:
                done.pop(mid, None)
                gone[mid] = want.get(mid, "")
        finally:  # what is done is done, even if Outlook is closed in the middle
            index.save()
            ws.save_json(TAGS, {"set": done, "gone": gone})
    parts = [f"{n} mail(s) now have {c!r}" if c else f"{n} without a category of kbmail" for c, n in changed.items()]
    parts += [f"{len(moved)} not found (deleted, or in another mailbox)"] if moved else []
    parts += [f"{protected} signed or encrypted, left as they are"] if protected else []
    parts += [f"{len(failed)} can't be changed"] if failed else []
    log("Outlook: " + ("; ".join(parts) or "nothing to change") + ".")
    for f in failed[:10]:
        log(f"  {f}")
    if remove and ws.cfg("outlook.tag"):
        log("outlook.tag is on: switch it off in kbmail.yaml, or the next `kbmail sync` sets the categories again.")
    return {"changed": changed.total(), "missing": len(moved), "failed": failed}


def selected_mail(ws: Workspace, log=print) -> list[str]:
    """Ids of the mails that are selected in Outlook's window. What isn't exported yet is exported now."""
    ns = connect()
    selection = _safe(lambda: ns.Application.ActiveExplorer().Selection)
    count = _safe(lambda: selection.Count, 0)
    if not count:
        raise OutlookUnavailable(
            "No mail is selected in Outlook. Click on one or more in the list (not on the header of a conversation) "
            "and run the command again, or give the id that `kbmail mail <words>` shows."
        )
    index = message_index(ws)
    ids = []
    for i in range(1, count + 1):
        item = selection.Item(i)
        mid = _message_key(item)[0]
        try:
            known = mid in index or export_item(ws, item, item.Parent, False, index, False)
            why = "not a mail, or a meeting response without a comment"
        except Exception as e:
            known, why = False, f"{type(e).__name__}: {e}"
        if known:
            ids.append(mid)
        else:
            log(f"  left out: {_safe(lambda: item.Subject, '')} ({why})")
    index.save()
    return ids


# ---------------------------------------------------------------- drafts (never sends)


def md_to_html(md: str) -> str:
    """Tiny Markdown -> HTML for email drafts (paragraphs, bullets, bold)."""
    import html as _html

    bullet = re.compile(r"^\s*[-*]\s+")
    out = []
    for block in re.split(r"\n\s*\n", md.strip()):
        lines = block.splitlines()
        if all(bullet.match(ln) for ln in lines):
            items = "".join(f"<li>{_inline(_html.escape(bullet.sub('', ln)))}</li>" for ln in lines)
            out.append(f"<ul>{items}</ul>")
        else:
            out.append("<p>" + "<br>".join(_inline(_html.escape(ln)) for ln in lines) + "</p>")
    return '<div style="font-family:Calibri,Meiryo,sans-serif;font-size:11pt">' + "".join(out) + "</div>"


def _inline(s: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)


def create_outlook_draft(ws: Workspace, draft_path: str, log=print) -> None:
    from kbmail.textutil import parse_frontmatter

    meta, body = parse_frontmatter(ws.path(draft_path).read_text(encoding="utf-8"))
    ns = connect()
    app = ns.Application
    reply_to = meta.get("reply_to")
    if reply_to:
        rec = message_index(ws).get(reply_to)
        if not rec or not rec.get("entry_id"):
            raise ValueError(f"reply_to {reply_to} not found in index (or has no entry_id)")
        orig = (
            ns.GetItemFromID(rec["entry_id"], rec["store_id"])
            if rec.get("store_id")
            else ns.GetItemFromID(rec["entry_id"])
        )
        mail = orig.ReplyAll() if meta.get("reply_all", True) else orig.Reply()
        mail.HTMLBody = md_to_html(body) + mail.HTMLBody
    else:
        mail = app.CreateItem(0)
        mail.HTMLBody = md_to_html(body)
    if meta.get("subject"):
        mail.Subject = meta["subject"]
    for field, attr in (("to", "To"), ("cc", "CC")):
        if meta.get(field):
            val = meta[field]
            setattr(mail, attr, "; ".join(val) if isinstance(val, list) else str(val))
    mail.Save()  # stays in Drafts; kbmail never sends mail
    log(f"Draft saved to Outlook Drafts: {mail.Subject}")
