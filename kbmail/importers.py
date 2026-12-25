"""Import saved .eml files (any OS). Useful for testing, archives, or mail saved by hand."""

from __future__ import annotations

import email
import email.policy
import re
import shutil
from datetime import datetime
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

from kbmail.noise import is_empty_notice, strip_join_blocks
from kbmail.records import JsonlIndex, message_id_for, message_index, message_paths, write_message
from kbmail.workspace import Workspace


def _people(values) -> list[dict]:
    return [{"name": n, "email": a.lower()} for n, a in getaddresses(values or []) if a]


def _text(part) -> str:
    """The text of a mail part, also when its character set is missing, wrong, or a name Python doesn't know."""
    data = part.get_payload(decode=True) or b""
    declared = (part.get_content_charset() or "utf-8").removeprefix("x-")  # x-gbk, x-sjis
    for charset in (declared, "utf-8"):
        try:
            return data.decode(charset)
        except (LookupError, UnicodeDecodeError):
            pass
    try:
        return data.decode(declared, "replace")
    except LookupError:
        return data.decode("cp1252", "replace")


class _HtmlText(HTMLParser):
    """The readable text of an HTML body: a line for each paragraph, row and list item, with `>` where it is quoted."""

    LINES = frozenset(("body", "br", "div", "li", "tr"))
    PARAGRAPHS = frozenset("blockquote h1 h2 h3 h4 h5 h6 hr ol p pre table ul".split())  # with an empty line around
    HIDDEN = frozenset(("script", "style", "title"))

    def __init__(self, html: str):
        super().__init__()  # decodes &nbsp; and the like
        self.lines: list[str] = []
        self.parts: list[str] = []  # of the current line
        self.hidden = self.quoted = self.pre = 0
        self.feed(html)
        self.close()
        self._end_line()

    def _end_line(self, tag: str = "") -> None:
        line = "".join(self.parts)
        line = line.rstrip() if self.pre else " ".join(line.split())
        if line:
            self.lines.append("> " * min(self.quoted, 20) + line)
        if (tag in self.PARAGRAPHS or (tag == "br" and not line)) and self.lines and self.lines[-1]:
            self.lines.append("")
        self.parts.clear()

    def handle_starttag(self, tag, attrs):
        if tag in self.LINES or tag in self.PARAGRAPHS:
            self._end_line(tag)
        if tag in ("td", "th"):
            self.parts.append(" ")
        self.quoted += tag == "blockquote"
        self.pre += tag == "pre"
        self.hidden = 0 if tag == "body" else self.hidden + (tag in self.HIDDEN)

    def handle_endtag(self, tag):
        if tag in self.LINES or tag in self.PARAGRAPHS:
            self._end_line(tag)
        self.quoted = max(self.quoted - (tag == "blockquote"), 0)
        self.pre = max(self.pre - (tag == "pre"), 0)
        self.hidden = max(self.hidden - (tag in self.HIDDEN), 0)

    def handle_data(self, data):
        if self.hidden:
            return
        *full, rest = data.split("\n") if self.pre else [data]
        for line in full:
            self.parts.append(line)
            self._end_line("br")
        self.parts.append(rest)

    def __str__(self) -> str:
        return "\n".join(self.lines).strip("\n")


def import_eml(ws: Workspace, paths: list[str], force: bool = False, log=print) -> dict:
    """Import files, and the .eml files in folders. Returns {"imported": count, "failed": [what and why]}."""
    index = message_index(ws)
    files: list[Path] = []
    for p in paths:
        p = Path(p)
        files.extend(sorted(p.rglob("*.eml")) if p.is_dir() else [p])
    counts = {"imported": 0, "skipped": 0, "known": 0}
    failed: list[str] = []
    for f in files:
        try:
            counts[_import_file(ws, index, f, force)] += 1
        except Exception as e:  # one damaged file must not keep the others out
            failed.append(f"{f}: {type(e).__name__}: {e}")
            log(f"  not imported: {failed[-1]}")
    index.save()
    n, skipped = counts["imported"], counts["skipped"]
    ws.record_run("import_eml", imported=n, skipped_notices=skipped, failed=len(failed))
    note = f" Skipped {skipped} meeting response(s)/cancellation(s) without a comment." if skipped else ""
    note += f" {len(failed)} file(s) FAILED." if failed else ""
    log(f"Imported {n} message(s).{note}")
    return {"imported": n, "failed": failed}


def _import_file(ws: Workspace, index: JsonlIndex, f: Path, force: bool) -> str:
    """Import one file: "imported", "known" (imported before) or "skipped" (a meeting notice without a comment)."""
    msg = email.message_from_bytes(f.read_bytes(), policy=email.policy.default)
    key = (msg.get("Message-ID") or "").strip() or f"file:{f.resolve()}"
    mid = message_id_for(key)
    if mid in index and not force:
        return "known"
    try:
        dt = parsedate_to_datetime(msg.get("Date")).astimezone()
    except Exception:
        dt = datetime.fromtimestamp(f.stat().st_mtime).astimezone()
    sender = (_people([msg.get("From", "")]) or [{"name": "", "email": ""}])[0]
    direction = "sent" if sender["email"] in ws.me_emails else "received"
    refs = (msg.get("References") or "").split()
    # Thread root = first References entry (or the message itself), like Outlook's ConversationID.
    conv = refs[0] if refs else (msg.get("In-Reply-To") or "").strip() or (msg.get("Message-ID") or "").strip()
    meta = {
        "id": mid,
        "source": "outlook",
        "kind": "email",
        "folder": "Sent Items" if direction == "sent" else "Inbox",
        "direction": direction,
        "date": dt.replace(microsecond=0).isoformat(),
        "subject": str(msg.get("Subject", "")),
        "from": sender,
        "to": _people(msg.get_all("To")),
        "cc": _people(msg.get_all("Cc")),
        "conversation_id": conv or "",
        "internet_message_id": key,
        "imported_from": str(f),
    }
    cal = next((pt for pt in msg.walk() if pt.get_content_type() == "text/calendar"), None)
    method = _text(cal).upper() if cal is not None else ""
    if "METHOD:REPLY" in method:
        meta["message_class"] = "IPM.Schedule.Meeting.Resp"
    elif "METHOD:CANCEL" in method:
        meta["message_class"] = "IPM.Schedule.Meeting.Canceled"
    _, files_dir = message_paths(ws, meta)
    body_part = msg.get_body(preferencelist=("plain", "html"))
    body = _text(body_part) if body_part else ""
    html_part = msg.get_body(preferencelist=("html",))
    html_text = _text(html_part) if html_part is not None else ""
    if html_part is not None:
        files_dir.mkdir(parents=True, exist_ok=True)
        (files_dir / "body.html").write_text(html_text, encoding="utf-8", newline="\n")
        meta["html_file"] = ws.rel(files_dir / "body.html")
        if body_part is html_part:
            body = str(_HtmlText(html_text))
    atts = []
    # walk() rather than iter_attachments(): inline images live inside multipart/related.
    parts = [
        pt
        for pt in msg.walk()
        if not pt.is_multipart()
        and pt is not body_part
        and pt is not html_part
        and (pt.get_filename() or pt.get("Content-ID"))
    ]
    for i, part in enumerate(parts, 1):
        name = part.get_filename() or f"inline{i}.{part.get_content_subtype()}"
        data = part.get_payload(decode=True) or b""
        files_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w.\-]+", "_", name)
        dst = files_dir / f"{i:02d}_{safe}"
        dst.write_bytes(data)
        cid = (part.get("Content-ID") or "").strip("<> ")
        rec = {
            "name": name,
            "bytes": len(data),
            "file": ws.rel(dst),
            "inline": bool(cid) and f"cid:{cid}" in html_text,
        }
        if cid:
            rec["content_id"] = cid
        atts.append(rec)
    meta["attachments"] = atts
    if ws.cfg("outlook.strip_join_info", True):
        body = strip_join_blocks(body)
    if ws.cfg("outlook.skip_meeting_responses", True) and is_empty_notice(ws, meta, body):
        if files_dir.exists():
            shutil.rmtree(files_dir)
        return "skipped"
    write_message(ws, meta, body)
    index.upsert(meta)
    return "imported"
