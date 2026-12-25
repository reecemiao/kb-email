"""Quoted history in replies and forwards.

A reply or forward carries older messages below its own text ("From: ... Sent: ... To: ...",
"-----Original Message-----", "On ... wrote:"). Dropping that history loses information when the
older message is not in the export ("FYI" + a forwarded mail from someone outside the mailbox);
keeping it everywhere repeats the same text in every reply. So:

- `split()` cuts a body into its own text and the quoted messages (sender, date, recipients, text).
  Quoted lines (`>`) that it can't attribute to a message, or that have answers between them, stay in the text.
- `History` keeps a small fingerprint of every exported message (`state/history.json`) and checks
  whether a quoted message is one of them: same sender, a date that differs only by a time zone,
  and the exported message's text found inside the quote.
- `History.render()` gives a message's own text plus only the quoted messages that are NOT already
  exported (in the given scope), with a one-line pointer for the others, and who was added to the
  conversation compared with the quoted message it replies to.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from kbmail.noise import strip_boilerplate, strip_join_blocks
from kbmail.records import fmt_people, fmt_person, message_index, read_body
from kbmail.textutil import normalize_subject, parse_dt, short_hash
from kbmail.workspace import Workspace, WorkspaceError

STATE = "state/history.json"
_VERSION = 4  # 2: text without signatures and disclaimers; 3: cleanup keeps text around a footer; 4: `>` quotes

# ---------------------------------------------------------------- parsing

# Header names as English and Simplified Chinese Outlook write them (发件人: / 发送时间: / 收件人: ...).
# Chinese clients often use the full-width colon (U+FF1A) and comma (U+FF0C).
_COLON = "[:\uff1a]"
_COMMA = "[,\uff0c]"
_FIELDS = {
    "from": "from|发件人",
    "sent": "sent|date|发送时间|发送日期|日期|时间",
    "to": "to|收件人",
    "cc": "cc|bcc|抄送|密送",
    "subject": "subject|主题",
    "other": "importance|attachments|重要性|附件",
}
_FIELD_RE = re.compile(
    r"^[\s>*_]*(?P<k>"
    + "|".join(f"(?P<{k}>{v})" for k, v in _FIELDS.items())
    + rf")\s*[*_]*\s*{_COLON}\s*[*_]*\s*(?P<v>.*)$",
    re.I,
)
_INLINE_FIELD_RE = re.compile(
    r"(?<!\s)\s+(?=[*_]*(?:" + "|".join(_FIELDS[k] for k in ("sent", "to", "cc", "subject")) + rf")[*_]*\s*{_COLON})",
    re.I,
)
_SEPARATOR_RE = re.compile(
    r"^[\s>*_]*(?:-{2,}\s*(?:original message|forwarded message|original appointment|"
    r"原始邮件|转发的邮件|原始约会)\s*-{2,}|_{20,})\s*$",
    re.I,
)
# "On ... wrote:", and the dated forms of Gmail and Apple Mail: "2026-07-30 15:48 Dan <d@x> wrote:",
# "2026年7月30日周四 15:48, Dan <d@x> 写道:", "Dan <d@x> 于2026年7月30日周四 15:48写道:", "在 2026年7月30日, 15:48, Dan
# <d@x> 写道:" (often with the full-width comma and colon).
_DAY = r"\d{4}[年/-]\d{1,2}[月/-]\d{1,2}"
_ADDRESS = r"<[^<>]{1,200}@[^<>]{1,200}>"
_WROTE_RE = re.compile(
    rf"^[\s>*_]*(?:on .{{4,200}}wrote:|(?:在\s*)?{_DAY}.{{0,80}}(?:wrote|写道){_COLON}?|"
    rf"{_DAY}.{{0,80}}{_ADDRESS}\s*{_COLON}|.{{0,100}}{_ADDRESS}\s*于\s*{_DAY}.{{0,40}}写道{_COLON}?)\s*$",
    re.I,
)
# Mail programs wrap such a line at about 78 characters. The first part has the time, or in the 于 form the address.
_WROTE_START_RE = re.compile(rf"^(?:[\s>*_]*(?:on\s|在|{_DAY}).*\d:\d\d|[^<]*<)", re.I)
_MARKS_RE = re.compile(r"(?:\s*>)*")
EMAIL_RE = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


@dataclass
class Segment:
    """One quoted message inside a reply or forward."""

    sender: dict = field(default_factory=dict)
    sent: str = ""
    to: list[dict] = field(default_factory=list)
    cc: list[dict] = field(default_factory=list)
    subject: str = ""
    text: str = ""

    @property
    def dates(self) -> list[datetime]:
        return parse_loose_dt(self.sent)


def _person(value: str) -> dict:
    value = re.sub(r"\[([^\]]*)\]\((?:mailto:)?[^)]*\)", r"\1", value or "")  # markdown links
    m = EMAIL_RE.search(value)
    email = m.group(0).lower() if m else ""
    name = EMAIL_RE.sub("", value)
    name = re.sub(r"(?i)\bmailto:|[<>\[\]()\"'*_\\]", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" ;,")
    return {"name": name, "email": email}


def _people(value: str) -> list[dict]:
    value = (value or "").strip()
    if not value:
        return []
    parts = [p for p in re.split(r";", value) if p.strip()]
    if len(parts) == 1 and len(EMAIL_RE.findall(value)) > 1:
        parts = re.findall(r"[^,<]*<[^>]+>|[^,\s]+@[^,\s]+", value)
    return [p for p in (_person(x) for x in parts) if p["name"] or p["email"]]


def _parse_header(lines: list[str], i: int) -> tuple[dict, int] | None:
    """Read 'From/Sent/To/Cc/Subject' lines from line i. Returns (fields, next line) or None."""
    fields: dict[str, str] = {}
    last, blanks, j = None, 0, i
    while j < len(lines):
        line = lines[j]
        if not line.strip():
            blanks += 1
            if blanks > 3 or (blanks > 1 and "subject" in fields):
                break
            j += 1
            continue
        m = _FIELD_RE.match(line)
        if m:
            key = next(k for k in _FIELDS if m.group(k))
            if key == "from" and "from" in fields:
                break  # the next quoted message
            if key != "other":
                fields.setdefault(key, m.group("v").strip())
            last, blanks = key, 0
        elif last in ("to", "cc") and blanks == 0 and not fields.get("subject"):
            fields[last] += " " + line.strip()  # wrapped recipient list
        else:
            break
        j += 1
    if "from" in fields and fields.keys() & {"sent", "to", "subject"}:
        return fields, j
    return None


def _split_inline_header(line: str) -> list[str]:
    """'**From:** A **Sent:** B **To:** C' on one line (HTML headers) -> one field per line."""
    if _FIELD_RE.match(line) and len(_INLINE_FIELD_RE.findall(line)) >= 1:
        m = _FIELD_RE.match(line)
        if m and m.group("from"):
            return _INLINE_FIELD_RE.split(line)
    return [line]


def _wrote_header(line: str) -> dict:
    p = _person(line)
    m = re.search(rf"{_COMMA}\s*([^,\uff0c<]+?)\s*(?:<[^>]*>)?\s*(?:wrote|写道)?\s*{_COLON}?\s*$", line)
    name = "" if p["email"] or not m else m.group(1).strip()
    return {"from": "", "sender": {"name": name, "email": p["email"]}, "sent": line}


def _header(lines: list[str], i: int) -> tuple[dict, int] | None:
    """The header of a quoted message that starts at line i, and the line after it."""
    line = lines[i]
    if _SEPARATOR_RE.match(line):  # a separator without a header we can read still starts a quote
        return _parse_header(lines, i + 1) or ({"from": ""}, i + 1)
    if (m := _FIELD_RE.match(line)) and m.group("from"):
        return _parse_header(lines, i)
    if _WROTE_RE.match(line):
        return _wrote_header(line), i + 1
    if _WROTE_START_RE.match(line):
        for j in range(i + 1, min(i + 3, len(lines))):
            more = lines[j][_MARKS_RE.match(lines[j]).end() :].strip()
            if not more:
                break
            line = line.rstrip() + ("" if line.rstrip().endswith("<") else " ") + more
            if _WROTE_RE.match(line):
                return _wrote_header(line), j + 1
    return None


def _level(line: str) -> int:
    """How deep a line is quoted: the number of `>` in front of it."""
    return _MARKS_RE.match(line).group().count(">")


def _blank(line: str) -> bool:
    return not line.replace(">", "").strip()


def _unquote(line: str, level: int) -> str:
    return re.sub(rf"^(?:\s*>){{0,{level}}} ?", "", line) if level else line


def _read(lines: list[str], level: int = 0) -> tuple[list[str], list[tuple[dict, list[str]]]]:
    """What the author at one quoting level wrote, and the messages quoted there as (header, lines), newest first.

    A quote that is marked with `>` ends where the marks end: what follows is the author's answer. One without marks
    (Outlook) runs to the end. Lines with answers between them stay where they are, marks included."""
    own: list[str] = []
    segs: list[tuple[dict, list[str]]] = []
    text = own  # where the lines of this level go: to the author, or to the last quote without marks
    i = 0
    while i < len(lines):
        marked = _level(lines[i]) > level
        hdr = None if marked else _header(lines, i)
        if not marked and not hdr:
            text.append(_unquote(lines[i], level))
            i += 1
            continue
        header, start = hdr or ({}, i)
        end = start  # of the marked lines
        for j in range(start, len(lines)):
            if _level(lines[j]) > level:
                end = j + 1
            elif not _blank(lines[j]):
                break
        if end == start:
            text = []
            segs.append((header, text))
            i = start
            continue
        stop = end
        if hdr:  # up to the next header: more marked lines mean that there are answers in between
            while stop < len(lines) and (_level(lines[stop]) > level or not _header(lines, stop)):
                stop += 1
            in_place = any(_level(ln) > level for ln in lines[end:stop])
        else:  # nobody says whose text it is; at the end of a mail it is the mail that was answered
            in_place = level > 0 or not all(map(_blank, lines[end:]))
        if in_place or level >= 20:
            text += [_unquote(ln, level) for ln in lines[i:stop]]
            i = stop
            continue
        author, inner = _read(lines[start:end], min(n for ln in lines[start:end] if (n := _level(ln)) > level))
        segs += [(header, author), *inner]
        i = end
    return own, segs


def split(body: str) -> tuple[str, list[Segment]]:
    """Own text of a message and the messages quoted in it (newest first)."""
    if not body:
        return "", []
    lines: list[str] = []
    for ln in body.replace("\r\n", "\n").split("\n"):
        lines.extend(_split_inline_header(ln))
    own, segs = _read(lines)
    return _tidy("\n".join(own)), [
        Segment(
            sender=hdr.get("sender") or _person(hdr.get("from", "")),
            sent=hdr.get("sent", ""),
            to=_people(hdr.get("to", "")),
            cc=_people(hdr.get("cc", "")),
            subject=re.sub(r"[*_\\]+", "", hdr.get("subject", "")).strip(),
            text=_tidy("\n".join(text)),
        )
        for hdr, text in segs
    ]


def own_text(body: str) -> str:
    """Only what the sender wrote: no quoted messages, and no quoted lines between the answers either."""
    return _tidy("\n".join(ln for ln in split(body)[0].split("\n") if not _level(ln)))


def _tidy(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", "\n".join(ln.rstrip() for ln in text.split("\n"))).strip()


# ---------------------------------------------------------------- dates

_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_WEEKDAY_RE = re.compile(r"(?i)\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?|\(?(?:星期|礼拜|周)[一二三四五六日天]\)?")


def parse_loose_dt(text: str) -> list[datetime]:
    """Dates as shown in quoted headers ('Thursday, July 30, 2026 3:48 PM', '30 July 2026 15:48',
    '2026年7月30日 星期四 下午3:48').

    Returns naive local times; two candidates when day and month are ambiguous (07/08/2026)."""
    s = unicodedata.normalize("NFKC", text or "")
    s = re.sub(  # 上午/下午 (AM/PM) come before the time in Chinese
        r"(上午|下午|早上|中午|晚上)\s*(\d{1,2}:\d{2})",
        lambda m: f"{m.group(2)} " + ("AM" if m.group(1) in ("上午", "早上") else "PM"),
        s,
    )
    s = _WEEKDAY_RE.sub(" ", s)
    s = re.sub(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", r"\1-\2-\3 ", s)
    s = re.sub(r"\bat\b|,", " ", s, flags=re.I)
    tm = re.search(r"(\d{1,2}):(\d{2})(?::\d{2})?\s*([ap])?\.?\s*m?\.?", s, re.I)
    if not tm:
        return []
    hour, minute = int(tm.group(1)), int(tm.group(2))
    if tm.group(3):
        hour = hour % 12 + (12 if tm.group(3).lower() == "p" else 0)
    s = s[: tm.start()] + " " + s[tm.end() :]
    days: list[tuple[int, int, int]] = []
    if m := re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s):
        days.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    elif m := re.search(r"(\d{1,2})\s+([a-z]{3,})\.?\s+(\d{4})", s, re.I):
        if mon := _MONTHS.get(m.group(2)[:3].lower()):
            days.append((int(m.group(3)), mon, int(m.group(1))))
    elif m := re.search(r"([a-z]{3,})\.?\s+(\d{1,2})\s+(\d{4})", s, re.I):
        if mon := _MONTHS.get(m.group(1)[:3].lower()):
            days.append((int(m.group(3)), mon, int(m.group(2))))
    elif m := re.search(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", s):
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        days += [(y, b, a)] if a > 12 else [(y, a, b)] if b > 12 else [(y, b, a), (y, a, b)]
    out = []
    for y, mo, d in days:
        try:
            out.append(datetime(y, mo, d, hour, minute))
        except ValueError:
            pass
    return out


# How far a local time can be behind and ahead of UTC, with some minutes' tolerance for clocks
_BEHIND, _AHEAD = timedelta(hours=12, minutes=5), timedelta(hours=14, minutes=5)


def _utc(date: str | None) -> datetime | None:
    dt = parse_dt(date)
    return dt.astimezone(UTC).replace(tzinfo=None) if dt else None


def same_moment(quoted: list[datetime], actual: str | None) -> bool | None:
    """Could a quoted local time be this message's time in some time zone? None = unknown."""
    utc = _utc(actual)
    if not quoted or not utc:
        return None
    for q in quoted:
        if -_BEHIND <= q - utc <= _AHEAD:
            off = (q - utc).total_seconds() / 60 % 30
            if min(off, 30 - off) <= 4:  # time zones are whole or half hours; clocks round to the minute
                return True
    return False


# ---------------------------------------------------------------- fingerprints and matching


def normalize(text: str) -> str:
    """Letters and digits only, so line wrapping, markdown and link formatting don't matter."""
    t = unicodedata.normalize("NFKC", text or "")
    t = re.sub(r"\]\([^)]*\)", "]", t)  # markdown link targets
    t = re.sub(r"<[^<>\n]{1,300}>", " ", t)  # <mailto:..> / <https://..> added by plain-text bodies
    t = re.sub(r"(?i)\b(?:https?://|mailto:|www\.)\S+", " ", t)
    return re.sub(r"[\W_]+", "", t.lower())


def name_key(name: str) -> str:
    """'MORGAN, Alex' and 'Alex MORGAN' -> 'alex morgan'."""
    toks = re.findall(r"\w+", unicodedata.normalize("NFKC", name or "").casefold())
    return " ".join(sorted(toks))


PROBE = 40


def fingerprint(own: str) -> dict:
    n = normalize(own)
    head = n[:1500]
    if len(head) < 60:
        return {"n": len(n), "short": head}
    probes = [head[:PROBE], head[len(head) // 2 - PROBE // 2 :][:PROBE], head[-PROBE:]]
    return {"n": len(n), "probes": probes}


def _text_match(fp: dict, seg_norm: str, strong: bool) -> bool:
    if "probes" in fp:
        hits = sum(p in seg_norm for p in fp["probes"])
        return hits >= (2 if strong else 3)
    short = fp.get("short", "")
    return bool(short) and strong and short in seg_norm[: len(short) + 200]


class History:
    """Fingerprints of exported messages and quoted-history matching against them."""

    def __init__(self, ws: Workspace, index=None, save: bool = True):
        self.ws = ws
        self.index = index or message_index(ws)
        state = ws.load_json(STATE, {})
        cache = state.get("messages", {}) if state.get("v") == _VERSION else {}
        self.fps: dict[str, dict] = {}
        changed = False
        for rec in self.index.all():
            if rec.get("source") == "teams" or rec.get("kind") == "chat":
                continue
            sig = f"{rec.get('path')}|{rec.get('updated_at') or rec.get('exported_at') or ''}"
            fp = cache.get(rec["id"])
            if not fp or fp.get("sig") != sig:
                try:
                    body = read_body(ws, rec)
                except FileNotFoundError:
                    continue
                own, _ = split(strip_join_blocks(body))
                # Probe content, not the signature and disclaimer every mail of this sender ends with:
                # those would match quotes of the sender's other mail.
                fp = {"sig": sig, **fingerprint(strip_boilerplate(own))}
                changed = True
            self.fps[rec["id"]] = fp
        changed |= set(cache) != set(self.fps)
        # (time in UTC, id), sorted, so that _around() finds the few that a quoted date can mean
        self.by_email: dict[str, list[tuple[datetime, str]]] = {}
        self.by_name: dict[str, list[tuple[datetime, str]]] = {}
        self.by_subject: dict[str, list[tuple[datetime, str]]] = {}
        for sent, mid in sorted((_utc(self.index.get(mid).get("date")) or datetime.min, mid) for mid in self.fps):
            rec = self.index.get(mid)
            frm = rec.get("from") or {}
            if frm.get("email"):
                self.by_email.setdefault(frm["email"].lower(), []).append((sent, mid))
            if frm.get("name"):
                self.by_name.setdefault(name_key(frm["name"]), []).append((sent, mid))
            self.by_subject.setdefault(normalize_subject(rec.get("subject", "")), []).append((sent, mid))
        if changed and save:
            try:
                ws.save_json(STATE, {"v": _VERSION, "messages": self.fps})
            except (OSError, WorkspaceError):
                pass  # it only saves time: `kbmail mail` and `kbmail show` must not fail because of it

    @classmethod
    def of(cls, ws: Workspace) -> History:
        """One History per workspace object, rebuilt when the message index file changes."""
        p = ws.path("state/index.jsonl")
        stamp = p.stat().st_mtime_ns if p.exists() else 0
        cached = getattr(ws, "_history", None)
        if not cached or cached[0] != stamp:
            cached = (stamp, cls(ws))
            ws._history = cached
        return cached[1]

    def context(self, rec: dict, body: str) -> str:
        """Own text + quoted text not exported elsewhere, without notes (for searching)."""
        return self.render(rec, body, pointers=False)

    # -- matching

    @staticmethod
    def _around(sent: list[tuple[datetime, str]], dates: list[datetime]) -> set[str]:
        """The messages that can have been sent at one of these local times. Without dates it can be any of them."""
        if not dates:
            return {mid for _, mid in sent}
        found = sent[: bisect_right(sent, (datetime.min, "~"))]  # messages without a date
        for d in dates:
            if 1900 < d.year < 9999:  # anything else is no date of a mail, and close to the limits of datetime
                found += sent[bisect_left(sent, (d - _AHEAD,)) : bisect_right(sent, (d + _BEHIND, "~"))]
        return {mid for _, mid in found}

    def match(self, seg: Segment, exclude: str | None = None, scope=None) -> str | None:
        """Id of the exported message this quoted message is a copy of, if any."""
        seg_norm = normalize(seg.text)
        if not seg_norm:
            return None
        dates = seg.dates
        email, key = (seg.sender.get("email") or "").lower(), name_key(seg.sender.get("name", ""))
        by_sender = self._around(self.by_email.get(email, []), dates)
        by_sender |= self._around(self.by_name.get(key, []) if key else [], dates)
        subject = seg.subject
        if not (email or key or seg.sent) and exclude:  # a quote without a header: of a mail in the same conversation
            subject = (self.index.get(exclude) or {}).get("subject", "")
        others = self._around(self.by_subject.get(normalize_subject(subject), []) if subject else [], dates) - by_sender
        best = None
        for mid in sorted(by_sender | others, key=lambda m: self.index.get(m).get("date", ""), reverse=True):
            if mid == exclude or (scope is not None and mid not in scope):
                continue
            when = same_moment(dates, self.index.get(mid).get("date"))
            if when is False:
                continue
            strong = mid in by_sender and (when is True or "probes" in self.fps[mid])
            if _text_match(self.fps[mid], seg_norm, strong):
                if when is True:
                    return mid
                best = best or mid
        return best

    # -- rendering

    def render(
        self,
        rec: dict,
        body: str,
        scope=None,
        seen: dict | None = None,
        labels: dict | None = None,
        pointers: bool = True,
    ) -> str:
        """Own text + quoted messages not already exported (in `scope`; None = anywhere).

        `seen` (shared across the messages of one thread) prints quoted text only once.
        `pointers=False` leaves out the one-line notes (for searching)."""
        own, segs = split(body)
        out = [own] if own else []
        added = self.added(rec, segs)
        if added and pointers:
            out.append(f"[added to the conversation here: {fmt_people(added, 8)}]")
        for seg in segs:
            head = " | ".join(x for x in (fmt_person(seg.sender), seg.sent, seg.subject) if x) or "unknown sender"
            mid = self.match(seg, exclude=rec.get("id"), scope=scope)
            if mid:
                if pointers:
                    lab = (labels or {}).get(mid)
                    tag = f", labels: {', '.join(lab['labels'])}" if lab else ""
                    out.append(f"[quoted: {head} = message {mid}, exported separately{tag}]")
                continue
            if seen is not None:
                norm = normalize(seg.text)
                h = short_hash(norm[:1500], 12)
                if h in seen or any(len(norm) > 80 and norm[:1500] in s for s in seen.get("_texts", [])):
                    if pointers:
                        out.append(f"[quoted: {head}, same text as in message {seen.get(h, 'above')}]")
                    continue
                seen[h] = rec.get("id")
                seen.setdefault("_texts", []).append(norm[:5000])
            if seg.text:
                out.append((f"--- quoted: {head} ---\n" if pointers else "") + seg.text)
        return "\n\n".join(out).strip()

    @staticmethod
    def added(rec: dict, segs: list[Segment]) -> list[dict]:
        """People on this message who were not on the quoted message it answers or forwards."""
        if not segs or not (segs[0].to or segs[0].cc):
            return []
        prev = [segs[0].sender, *segs[0].to, *segs[0].cc]
        emails = {p["email"] for p in prev if p.get("email")}
        names = {name_key(p["name"]) for p in prev if p.get("name")}
        out = []
        for p in [rec.get("from") or {}, *(rec.get("to") or []), *(rec.get("cc") or [])]:
            if not p or (p.get("email") or "").lower() in emails or name_key(p.get("name", "")) in names:
                continue
            if p not in out:
                out.append(p)
        return out


# ---------------------------------------------------------------- reports


def explain(ws: Workspace, mid: str) -> str:
    """`kbmail history show <id>`: the quoted messages in one message and what they match."""
    h = History(ws)
    rec = h.index.get(mid)
    if not rec:
        raise KeyError(mid)
    body = read_body(ws, rec)
    own, segs = split(body)
    lines = [
        f"{mid}  {rec.get('date', '')[:16]}  {fmt_person(rec.get('from'))}  {rec.get('subject', '')}",
        f"own text: {len(own)} chars, quoted messages: {len(segs)}",
    ]
    added = h.added(rec, segs)
    if added:
        lines.append(f"added to the conversation: {fmt_people(added, 20)}")
    for n, seg in enumerate(segs, 1):
        m = h.match(seg, exclude=mid)
        when = ", ".join(d.strftime("%Y-%m-%d %H:%M") for d in seg.dates) or "?"
        lines += [
            "",
            f"[{n}] from {fmt_person(seg.sender) or '?'} | sent {seg.sent or '?'} ({when}) | {seg.subject}",
            f"    to: {fmt_people(seg.to, 6) or '-'}" + (f" | cc: {fmt_people(seg.cc, 6)}" if seg.cc else ""),
            f"    {len(seg.text)} chars -> "
            + (f"already exported as {m} ({h.index.get(m).get('date', '')[:16]})" if m else "NOT exported: kept"),
        ]
    return "\n".join(lines)


def status(ws: Workspace) -> dict:
    """Counts over the whole export (reads every message)."""
    h = History(ws)
    stats = {"messages": 0, "with_history": 0, "quoted": 0, "already_exported": 0, "kept": 0}
    contained: set[str] = set()
    for mid in h.fps:
        rec = h.index.get(mid)
        try:
            body = read_body(ws, rec)
        except FileNotFoundError:
            continue
        _, segs = split(body)
        stats["messages"] += 1
        stats["with_history"] += bool(segs)
        for seg in segs:
            stats["quoted"] += 1
            m = h.match(seg, exclude=mid)
            if m:
                stats["already_exported"] += 1
                contained.add(m)
            else:
                stats["kept"] += 1
    stats["messages_quoted_elsewhere"] = len(contained)
    return stats
