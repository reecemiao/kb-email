"""Knowledge-base candidate selection and conversion (steps 5-7).

Unit of work = thread (Outlook conversation / Teams chat). A thread is
(re)assessed when it gains messages, so later runs only look at deltas.

  kbmail kb prepare  -> work/kb_select/batch_NNN.md       (Copilot: /kb-select)
  kbmail kb import   -> state/kb_selection.json
  kbmail kb convert  -> work/convert/<thread>/thread.md   (markitdown + images + cleanup + redaction)
  kbmail kb assemble -> raw/...                           (front matter + the conversation; run by convert)
  kbmail kb add      -> the user selects a mail that Copilot has skipped or not seen yet

Raw files are built by kbmail alone: no Copilot step between selection and the wiki. Copilot reads a
thread once, in /kb-wiki-ingest, where its episode page carries the summary, key points, action items
and open questions. A summary written into raw/ as well would have the thread read twice.
"""

from __future__ import annotations

import json
import re
from itertools import batched
from pathlib import Path

from kbmail import batches
from kbmail import images as imgs
from kbmail.convert import (
    ANY_IMG_RE,
    CID_IMG_RE,
    CONVERTIBLE_EXT,
    DATA_IMG_RE,
    file_to_markdown,
    html_to_markdown,
    office_media,
)
from kbmail.convert import session as convert_session
from kbmail.history import History
from kbmail.labels import load_labels
from kbmail.noise import render_clean
from kbmail.records import fmt_people, fmt_person, message_index, read_body, read_message, threads
from kbmail.redact import redact, redact_for_copilot
from kbmail.textutil import compact, dump_frontmatter, now_iso, parse_frontmatter, short_hash, slugify
from kbmail.wiki import ingested_messages, redact_sources
from kbmail.workspace import OTHERS, Workspace

SELECTION = "state/kb_selection.json"
SELECT_BATCHES = "state/kb_select_batches.json"
CONVERTED = "state/kb_convert.json"
SELECT_DIR = "work/kb_select"
CONVERT_DIR = "work/convert"
IMG_MARK = "[[IMAGE:{}]]"
# The lines that give thread.md its structure. In the text of a mail or attachment they get a backslash, so that only
# kbmail can write one.
_OWN_LINE_RE = re.compile(r"^(?:## Message |### Attachment: )", re.M)
LAYOUT = "2"  # of raw files: a new value has them all built once more. 2: code blocks can't hide messages
GENERATED_MARK = "<!-- kbmail: generated from the mail by `kbmail kb assemble`; do not edit, it is rebuilt -->"
# Left in work/convert/ by earlier versions (the /kb-format step); removed when a thread is assembled.
OBSOLETE_WORK_FILES = ("summary.md",)


def _thread_areas(ws: Workspace, msgs: list[dict], labels: dict) -> list[str]:
    ok = {"confirmed", "auto"} if ws.cfg("kb.include_auto_labels", True) else {"confirmed"}
    areas: list[str] = []
    for m in msgs:
        lab = labels.get(m["id"])
        if lab and lab.get("status") in ok:
            areas += [a for a in lab["labels"] if a != OTHERS and a not in areas]
    return areas


def eligible_threads(ws: Workspace) -> dict[str, dict]:
    labels = load_labels(ws)
    out = {}
    for tid, msgs in threads(ws).items():
        # without empty meeting responses and cancellations
        msgs = [m for m in msgs if labels.get(m["id"], {}).get("source") != "noise"]
        areas = _thread_areas(ws, msgs, labels)
        if areas:
            out[tid] = {"messages": msgs, "areas": areas}
    return out


# ---------------------------------------------------------------- selection


def _unassessed(eligible: dict[str, dict], sel: dict) -> list[str]:
    """Threads Copilot hasn't assessed as they are now: new ones, and those with new messages."""
    known = {tid: set(s.get("assessed_ids", [])) for tid, s in sel.items()}
    return [tid for tid, t in eligible.items() if not {m["id"] for m in t["messages"]} <= known.get(tid, set())]


def prepare_select(ws: Workspace, batch_threads: int | None = None, log=print) -> list[str]:
    batch_threads = batch_threads or ws.cfg("kb.select_batch_threads", 8)
    sel = ws.load_json(SELECTION, {})
    state = batches.load(ws, SELECT_BATCHES)
    batches.recycle(ws, SELECT_BATCHES, state)
    in_open = {t for b in state["open"].values() for t in b["threads"]}
    eligible = eligible_threads(ws)
    todo = [(tid, eligible[tid], sel.get(tid)) for tid in _unassessed(eligible, sel) if tid not in in_open]
    if not todo:
        n = len(state["open"])
        log(
            f"No new threads to assess; {n} open batch(es) in {SELECT_DIR}/." if n else "No threads need KB assessment."
        )
        return []
    chars = ws.cfg("kb.message_chars", 6000)
    hist = History.of(ws)
    written = []
    for chunk in batched(todo, batch_threads):
        name = f"batch_{state['next']:03d}"
        state["next"] += 1
        result = f"{SELECT_DIR}/{name}.result.jsonl"
        lines = [
            f"# KB selection {name} ({len(chunk)} threads)",
            "",
            "Decide which threads contain durable knowledge worth adding to the knowledge base",
            "(decisions, specifications, how-tos, explanations, status of projects, who owns what, numbers, dates).",
            "Skip pure logistics, thanks, scheduling ping-pong, newsletters, and duplicates.",
            "",
            f"Write **`{result}`**, one JSON object per thread:",
            "",
            '```json\n{"thread": "t0123456789a", "decision": "select", "title": "Short descriptive title", '
            '"reason": "why", "topics": ["..."], "messages": "all", "attachments": "all", '
            '"questions": ["What is system XYZ? (need a link to its docs)"]}\n```',
            "",
            "- `decision`: `select` or `skip`.",
            "- `messages`: `all` or a list of message ids to keep (drop pure 'thanks' replies).",
            "- `attachments`: `all`, `none`, or a list of attachment file names worth converting.",
            "- `questions`: things you could not understand (acronyms, systems, missing context, links the user "
            "should provide). They are copied to review/questions.yaml for the user.",
            "",
            "## Threads",
            "",
        ]
        for tid, t, prev in chunk:
            msgs = t["messages"]
            lines += [
                f"## Thread {tid}",
                f"- areas: {', '.join(t['areas'])}",
                f"- subject: {redact_for_copilot(ws, msgs[-1].get('subject') or '')}",
                f"- {len(msgs)} message(s), {msgs[0].get('date', '')[:10]} .. {msgs[-1].get('date', '')[:10]}",
            ]
            if prev:
                lines.append(
                    f"- previously: **{prev['decision']}** ({prev.get('reason', '')}); "
                    f"new messages arrived since - reassess the whole thread"
                )
            lines.append("")
            scope, seen = {m["id"] for m in msgs}, {}
            for m in msgs:
                try:
                    body = read_body(ws, m)
                except FileNotFoundError:
                    body = ""
                text = render_clean(ws, hist, m, body, scope=scope, seen=seen)
                atts = [a["name"] for a in m.get("attachments") or [] if not a.get("inline")]
                lines += [
                    f"### {m['id']} | {m.get('date', '')[:16]} | {fmt_person(m.get('from'))}",
                    f"to: {fmt_people(m.get('to'), 5)}",
                ]
                if atts:
                    lines.append(f"attachments: {', '.join(atts)}")
                lines += ["", redact_for_copilot(ws, compact(text, chars)), ""]
        p = ws.path(SELECT_DIR, f"{name}.md")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines), encoding="utf-8", newline="\n")
        state["open"][name] = {
            "threads": [t[0] for t in chunk],
            "file": ws.rel(p),
            "result": result,
            "created": now_iso(),
            "ids": {tid: [m["id"] for m in t["messages"]] for tid, t, _ in chunk},
        }
        written.append(ws.rel(p))
    ws.save_json(SELECT_BATCHES, state)
    ws.record_run("kb_prepare", batches=len(written), threads=len(todo))
    log(f"Wrote {len(written)} KB selection batch(es) for {len(todo)} thread(s). Next: /kb-select in Copilot Chat.")
    return written


def _texts(value, what: str) -> list[str]:
    """A list of strings in Copilot's JSON; null means none, and a single string means one."""
    items = [value] if isinstance(value, str) else value or []
    if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
        raise ValueError(f"`{what}` must be a list of strings")
    return [x.strip() for x in items if x.strip()]


def _choice(obj: dict, what: str, words: tuple[str, ...]) -> str | list[str]:
    """`"all"` / `"none"` or a list of ids or names."""
    items = _texts(obj.get(what, "all"), what)
    return items[0].lower() if len(items) == 1 and items[0].lower() in words else items


def _selection(obj: dict, ids: list[str]) -> tuple[dict, list[str]]:
    """Copilot's decision on one thread in the form `kb convert` relies on, and its questions for the user."""
    if obj.get("decision") not in ("select", "skip"):
        raise ValueError(f"bad decision: {obj.get('decision')!r}")
    messages: str | list[str] = "all"
    if obj["decision"] == "select" and obj.get("messages") is not None:
        messages = _choice(obj, "messages", ("all",))
        if not messages:
            raise ValueError('`messages` is empty: list the ids to keep, or use "all"')
        if messages != "all" and (unknown := [m for m in messages if m not in ids]):
            raise ValueError(f"`messages`: {', '.join(unknown)} not in this thread")
    entry = {
        "decision": obj["decision"],
        "title": str(obj.get("title") or "").strip(),
        "reason": str(obj.get("reason") or "").strip(),
        "topics": _texts(obj.get("topics"), "topics"),
        "messages": messages,
        "attachments": _choice(obj, "attachments", ("all", "none")) or "none",
    }
    return entry, _texts(obj.get("questions"), "questions")


def import_select(ws: Workspace, log=print) -> dict:
    from kbmail.questions import add_question

    sel = ws.load_json(SELECTION, {})
    state = batches.load(ws, SELECT_BATCHES)
    stats = {"select": 0, "skip": 0, "errors": 0, "missing": 0, "questions": 0}
    for name, b in list(state["open"].items()):
        rp = ws.path(b["result"])
        if not rp.exists():
            continue
        try:
            lines = batches.read_answer(rp).splitlines()
        except (OSError, ValueError) as e:
            lines = []
            stats["errors"] += 1
            log(f"  {name}: {e}")
        for n, line in enumerate(lines, 1):
            line = line.strip().rstrip(",")
            if not line or line.startswith(("```", "#", "//")):
                continue
            try:
                obj = json.loads(line)
                tid = obj["thread"]
                if tid not in b["ids"]:
                    raise ValueError(f"unknown thread: {tid}")
                entry, asked = _selection(obj, b["ids"][tid])
            except (ValueError, KeyError, TypeError) as e:
                stats["errors"] += 1
                log(f"  {name} line {n}: {e}")
                continue
            entry["assessed_ids"] = b["ids"][tid]
            if added := sel.get(tid, {}).get("added"):  # by the user: Copilot can leave out other messages, not these
                entry |= {"decision": "select", "added": added}
                if entry["messages"] != "all":
                    entry["messages"] = list(dict.fromkeys([*entry["messages"], *added]))
            if all(sel.get(tid, {}).get(k) == v for k, v in entry.items()):
                continue  # imported before; the file came back because of other lines
            sel[tid] = {**entry, "assessed_at": now_iso()}
            stats[entry["decision"]] += 1
            for q in asked:
                add_question(ws, q, context=f"thread {tid}: {entry['title']}", step="kb-select")
                stats["questions"] += 1
        ws.save_json(SELECTION, sel)
        if missing := [t for t in b["threads"] if sel.get(t, {}).get("assessed_ids") != b["ids"][t]]:
            stats["missing"] += len(missing)
            log(
                f"  {name}: no valid line for {len(missing)} thread(s): {', '.join(missing)}. Correct {b['result']} "
                "(or write it again with only these) and import again. If nobody does, the next `kbmail kb prepare` "
                "queues them again."
            )
            batches.reject(ws, SELECT_BATCHES, state, name)
            continue
        batches.close(ws, SELECT_BATCHES, state, name)
    ws.record_run("kb_import", **stats)
    then = "correct the lines above and import again" if stats["missing"] else "`kbmail kb convert`"
    log(f"KB selection imported: {stats}. Next: {then}.")
    return stats


def where(ws: Workspace) -> dict[str, str]:
    """The messages that are in the knowledge base ("ingested") or on their way there ("selected")."""
    sel, conv = ws.load_json(SELECTION, {}), ws.load_json(CONVERTED, {})
    states: dict[str, str] = {}
    for tid, s in sel.items():
        if s["decision"] == "select":
            keep = s.get("messages") or "all"
            ids = [i for i in s["assessed_ids"] if keep == "all" or i in keep]
            states |= dict.fromkeys([*ids, *conv.get(tid, {}).get("message_ids", [])], "selected")
    return states | dict.fromkeys(ingested_messages(ws), "ingested")


def add(ws: Workspace, ids: list[str], log=print) -> list[str]:
    """Select mail because the user says so, whatever Copilot decided about it. Takes ids of messages and threads. A
    message comes with its whole conversation, unless Copilot has selected only parts of that. Returns unknown ids."""
    sel, labels, states = ws.load_json(SELECTION, {}), load_labels(ws), where(ws)
    by_thread = threads(ws)
    thread_of = {m["id"]: tid for tid, msgs in by_thread.items() for m in msgs}
    wanted: dict[str, list[str]] = {}
    unknown = []
    for i in dict.fromkeys(ids):
        if i in thread_of:
            wanted.setdefault(thread_of[i], []).append(i)
        elif i in by_thread:
            wanted[i] = [m["id"] for m in by_thread[i]]
        else:
            unknown.append(i)
    for tid, mine in wanted.items():
        msgs = [m for m in by_thread[tid] if m["id"] in mine or labels.get(m["id"], {}).get("source") != "noise"]
        last = next(m for m in reversed(msgs) if m["id"] in mine)
        what = f"{last.get('date', '')[:10]}  {last.get('subject', '')}"
        if all(m in states for m in mine):
            log(f"  {what}: already {'in the wiki' if states[last['id']] == 'ingested' else 'selected'}")
            continue
        e = {"title": "", "topics": [], **sel.get(tid, {})}
        if e.get("decision") != "select":
            # The area only decides about the folder in raw/, so labels that nobody has confirmed yet will do.
            areas = [a for m in msgs for a in labels.get(m["id"], {}).get("labels", []) if a != OTHERS]
            e |= {"decision": "select", "reason": "added by the user", "areas": list(dict.fromkeys(areas))}
            e |= {"messages": "all", "attachments": "all"}
        elif e["messages"] != "all":
            e["messages"] = [*e["messages"], *mine]
        seen = [m["id"] for m in msgs] if e["messages"] == "all" else mine
        e["assessed_ids"] = list(dict.fromkeys([*e.get("assessed_ids", []), *seen]))
        e["added"] = sorted({*e.get("added", []), *mine})  # see import_select()
        sel[tid] = {**e, "assessed_at": now_iso()}
        others = sum(m not in states for m in seen) - len(mine)
        log(f"  {what}: added" + (f", with {others} more message(s) of the conversation" if others > 0 else ""))
    ws.save_json(SELECTION, sel)
    return unknown


# ---------------------------------------------------------------- conversion


def _signature(msgs: list[dict], kept: list[str] | tuple = ()) -> str:
    return short_hash("|".join([*kept, *(f"{m['id']}:{m.get('updated_at', '')}" for m in msgs)]), 10)


_ENTRY_RE = re.compile(r"^### \d{4}-\d\d-\d\d.* \(\w+\)$", re.M)  # a message in a raw file, see _conversation()


def _kept_in_raw(ws: Workspace, prev: dict | None, index) -> dict:
    """What to take over from a thread's raw file as it is: {"ids": messages, "entries": their number of entries}.

    Empty when this machine's export has every message of the thread. After a restore from git and an export of the
    last 30 days it doesn't, and building the file from the exported part alone would drop the older messages."""
    ids = (prev or {}).get("message_ids", [])
    if all(i in index for i in ids):
        return {}
    raw = ws.path(prev["raw_target"])
    if prev.get("kept") or not raw.exists():
        return prev.get("kept") or {}
    # A mail never changes, so the exported ones are taken over too. A chat-day may have got more messages since:
    # it is added again as it is now.
    kept = [i for i in ids if i not in index or index.get(i).get("kind") != "chat"]
    return {"ids": kept, "entries": len(_ENTRY_RE.findall(raw.read_text(encoding="utf-8")))}


def _add_to_raw(ws: Workspace, e: dict, front: dict, conversation: str) -> tuple[dict, str]:
    """Front matter and conversation for a raw file whose first entries are kept (see _kept_in_raw)."""
    raw = ws.path(e["raw_target"])
    if not raw.exists():
        return front, conversation
    old, body = parse_frontmatter(raw.read_text(encoding="utf-8"))
    text = body.split("\n## Conversation\n", 1)[-1]
    starts = [m.start() for m in _ENTRY_RE.finditer(text)]
    if len(starts) > e["kept"]["entries"]:
        text = text[: starts[e["kept"]["entries"]]]  # what an earlier run added below is rendered again
    people = dict.fromkeys([*(old.get("participants") or []), *front["participants"]])
    period = [str(d.get("period") or "").split(" .. ") for d in (old, front)]
    front = {**front, "participants": list(people), "period": f"{period[0][0]} .. {period[1][-1]}"}
    return front, f"{text.strip()}\n\n{conversation}"


def _subject(ws: Workspace, msgs: list[dict]) -> str:
    """The thread's subject for raw/, where Copilot gave no title."""
    subject = (msgs[-1].get("subject") or "") if msgs else ""
    return redact_for_copilot(ws, subject) if ws.cfg("privacy.redact", True) else subject


def _raw_target(ws: Workspace, tid: str, msgs: list[dict], areas: list[str], title: str) -> str:
    src = msgs[0].get("source", "outlook")
    base = "raw/teams" if src == "teams" else "raw/email"
    area = slugify(areas[0] if areas else "general", 30)
    date = msgs[0].get("date", "")[:10]
    return f"{base}/{area}/{date}_{slugify(title or _subject(ws, msgs), 50)}_{tid}.md"


def _convert_message(ws: Workspace, reg: dict, tid: str, m: dict, quoting: dict, att_choice) -> list[str]:
    """`quoting`: {"history", "scope", "seen"} - quoted messages are kept unless converted in this thread."""
    meta, body = read_message(ws, m)
    ctx = f"{m.get('date', '')[:10]} '{m.get('subject', '')}' from {fmt_person(m.get('from'))}"
    cid_files = {
        a["content_id"]: ws.path(a["file"])
        for a in meta.get("attachments") or []
        if a.get("content_id") and a.get("file") and ws.path(a["file"]).exists()
    }
    if meta.get("html_file") and ws.path(meta["html_file"]).exists():
        text = html_to_markdown(ws.path(meta["html_file"]))
        text = CID_IMG_RE.sub(lambda mm: f"[[CID:{mm.group(1)}]]" if mm.group(1) in cid_files else "", text)
        text = DATA_IMG_RE.sub("", text)
        text = ANY_IMG_RE.sub("", text)  # remote images (tracking pixels, logos)
    else:
        text = body
    text = render_clean(ws, quoting["history"], m, text, scope=quoting["scope"], seen=quoting["seen"])

    def _inline(mm):  # register only inline images that survive (own text, quoted text not exported)
        f = cid_files[mm.group(1)]
        iid = imgs.register(
            ws, reg, f.read_bytes(), f.suffix, {"thread": tid, "message": m["id"], "origin": "inline", "context": ctx}
        )
        return IMG_MARK.format(iid) if iid else ""

    text = re.sub(r"\[\[CID:([^\]]+)\]\]", _inline, text)
    out = [
        f"## Message {m['id']}",
        "",
        f"- date: {m.get('date', '')}",
        f"- from: {fmt_person(m.get('from'))}",
        f"- to: {fmt_people(m.get('to'), 20)}",
    ]
    if m.get("cc"):
        out.append(f"- cc: {fmt_people(m.get('cc'), 20)}")
    out += [f"- subject: {m.get('subject', '')}", "", _OWN_LINE_RE.sub(r"\\\g<0>", text.strip()), ""]
    for a in meta.get("attachments") or []:
        if a.get("inline") and a.get("content_id") in cid_files and meta.get("html_file"):
            continue  # inline image, already placed in the body
        if att_choice != "all" and (att_choice == "none" or a["name"] not in (att_choice or [])):
            continue
        if not a.get("file") or not ws.path(a["file"]).exists():
            out += [f"### Attachment: {a['name']}", "", f"(not exported: {a.get('skipped', 'missing')})", ""]
            continue
        f = ws.path(a["file"])
        ext = f.suffix.lower()
        src = {"thread": tid, "message": m["id"], "origin": a["name"], "context": f"{ctx}; attachment {a['name']}"}
        out += [f"### Attachment: {a['name']}", ""]
        if ext in imgs.IMAGE_EXT | imgs.SVG_EXT:
            iid = imgs.register(ws, reg, f.read_bytes(), ext, src)
            out += [IMG_MARK.format(iid) if iid else "(small image ignored)", ""]
            continue
        if ext in CONVERTIBLE_EXT or ext in {".txt", ".md", ".csv"}:
            md, err = file_to_markdown(f)
            md = ANY_IMG_RE.sub("", md)
            out += [_OWN_LINE_RE.sub(r"\\\g<0>", md.strip()) if not err else f"(conversion failed: {err})", ""]
            media = [
                imgs.register(ws, reg, data, Path(n).suffix, {**src, "origin": f"{a['name']}:{n}"})
                for n, data in office_media(f)
            ]
            media = [x for x in media if x]
            if media:
                out += [f"Images inside {a['name']}:", "", *[IMG_MARK.format(x) for x in media], ""]
        else:
            out += [f"(binary attachment {ext} not converted)", ""]
    return out


def convert(ws: Workspace, force: bool = False, log=print) -> dict:
    with convert_session(ws, log):
        return _convert(ws, force, log)


def _mail_for_raw(ws: Workspace, s: dict, thread: dict | None, prev: dict | None, index) -> tuple[list[dict], dict]:
    """The mail of a selected thread its raw file is built from, and what to take over from that file as it is."""
    msgs = thread["messages"] if thread else [index.get(i) for i in s["assessed_ids"] if index.get(i)]
    keep = s.get("messages") or "all"
    if keep != "all":
        msgs = [m for m in msgs if m["id"] in keep or m["id"] not in s["assessed_ids"]]
    kept = _kept_in_raw(ws, prev, index)
    return [m for m in msgs if m["id"] not in kept.get("ids", [])], kept


def _thread_source(ws: Workspace, reg: dict, tid: str, s: dict, msgs: list[dict], areas: list[str]) -> tuple[str, int]:
    """thread.src.md of one selected thread, and the number of redactions in it."""
    parts = [
        f"# {s.get('title') or msgs[-1].get('subject', '')}",
        "",
        f"- thread: {tid}",
        f"- areas: {', '.join(areas)}",
        f"- topics: {', '.join(_texts(s.get('topics'), 'topics'))}",
        f"- messages: {len(msgs)} ({msgs[0].get('date', '')[:10]} .. {msgs[-1].get('date', '')[:10]})",
        "",
    ]
    quoting = {"history": History.of(ws), "scope": {m["id"] for m in msgs}, "seen": {}}
    for m in msgs:
        parts += _convert_message(ws, reg, tid, m, quoting, s.get("attachments", "all"))
    text = "\n".join(parts)
    return redact(text, ws.cfg("privacy.extra_patterns", [])) if ws.cfg("privacy.redact", True) else (text, 0)


def _convert(ws: Workspace, force: bool, log) -> dict:
    sel = ws.load_json(SELECTION, {})
    conv = ws.load_json(CONVERTED, {})
    reg = imgs.load(ws)
    all_threads = eligible_threads(ws)
    index = message_index(ws)
    stats = {"converted": 0, "unchanged": 0, "redactions": 0}
    failed: list[str] = []
    for tid, s in sel.items():
        if s["decision"] != "select":
            continue
        t, prev = all_threads.get(tid), conv.get(tid)
        msgs, kept = _mail_for_raw(ws, s, t, prev, index)
        if not msgs:
            stats["unchanged"] += bool(kept)
            continue
        sig = _signature(msgs, kept.get("ids", ()))
        unchanged = bool(prev) and prev.get("signature") == sig and not force
        if unchanged and (ws.path(CONVERT_DIR, tid, "thread.src.md").exists() or is_assembled(ws, prev)):
            stats["unchanged"] += 1
            continue  # (work/ is not in git: a fresh clone rebuilds unassembled threads here)
        areas = (t or {}).get("areas") or (prev or {}).get("areas") or s.get("areas") or []
        target = (prev or {}).get("raw_target") or _raw_target(ws, tid, msgs, areas, s.get("title", ""))
        try:
            text, n = _thread_source(ws, reg, tid, s, msgs, areas)
        except Exception as e:  # a damaged mail or attachment must not keep every other thread out of raw/
            failed.append(f"thread {tid} ({s.get('title') or msgs[-1].get('subject', '')}): {type(e).__name__}: {e}")
            log(f"  not converted: {failed[-1]}")
            continue
        stats["redactions"] += n
        d = ws.path(CONVERT_DIR, tid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "thread.src.md").write_text(text, encoding="utf-8", newline="\n")
        conv[tid] = {
            "signature": sig,
            "converted_at": now_iso(),
            "raw_target": target,
            "areas": areas,
            "title": s.get("title", ""),
            "message_ids": [*kept.get("ids", []), *(m["id"] for m in msgs)],
            **({"kept": kept} if kept else {}),
            "images": sorted(set(_markers(text))),
        }
        stats["converted"] += 1
        # Save after every thread: a native crash in a converter kills the process without cleanup, and
        # the next run should resume here instead of starting over.
        imgs.save(ws, reg)
        ws.save_json(CONVERTED, conv)
    imgs.process_svgs(ws, reg, log=log)
    imgs.save(ws, reg)
    imgs.write_review_files(ws, reg)
    ws.save_json(CONVERTED, conv)
    ws.record_run("kb_convert", **stats, failed=len(failed))
    log(
        f"Converted {stats['converted']} thread(s) "
        f"({stats['unchanged']} unchanged, {stats['redactions']} redaction(s))"
        + (f"; {len(failed)} failed and will be tried again next time." if failed else ".")
    )
    assemble(ws, force=force, log=log)
    if force and ws.cfg("privacy.redact", True):
        redact_sources(ws, log=log)
    return {**stats, "failed": failed}


def _markers(text: str) -> list[str]:
    return re.findall(r"\[\[IMAGE:(img_[0-9a-f]+)\]\]", text)


def is_assembled(ws: Workspace, entry: dict) -> bool:
    p = ws.path(entry["raw_target"])
    if not p.exists():
        return False
    meta, _ = parse_frontmatter(p.read_text(encoding="utf-8"))
    return str(meta.get("source_version", "")) == entry["signature"]


def _render_thread(ws: Workspace, reg: dict, tid: str, e: dict) -> tuple[str, list[str]] | None:
    """thread.md = thread.src.md with image descriptions / Mermaid in place; and the images still pending."""
    src = ws.path(CONVERT_DIR, tid, "thread.src.md")
    if not src.exists():
        return None
    text = src.read_text(encoding="utf-8")
    pending = [i for i in e.get("images", []) if not imgs.is_resolved(reg, i)]
    for iid in e.get("images", []):
        text = text.replace(IMG_MARK.format(iid), imgs.render(ws, reg, iid))
    ws.path(CONVERT_DIR, tid, "thread.md").write_text(text, encoding="utf-8", newline="\n")
    return text, pending


# ---------------------------------------------------------------- raw assembly

_POINTER_RE = re.compile(r"^\[quoted: .*(exported separately|same text as in message).*\]$")
_FENCE_RE = re.compile(r"^\s*(`{3,}(?=[^`]*$)|~{3,})")  # ```SELECT 1``` on one line is no code block
_META_RE = re.compile(r"^- (date|from|to|cc|subject): ?(.*)$")


def _fence_after(line: str, fence: str) -> str:
    """The marker of the code block that is open after a line ("" for none), given the one that was open before it."""
    m = _FENCE_RE.match(line)
    if not m or not fence:
        return m[1] if m else fence
    return "" if m[1].startswith(fence) and line.strip() == m[1] else fence


def _conversation(thread_md: str) -> str:
    """thread.md as the raw file's `## Conversation`: one `###` entry per message, headings below it
    demoted, pointers to text that is already in the thread dropped."""
    out: list[str] = []
    lines = thread_md.split("\n")
    i = next((k for k, ln in enumerate(lines) if ln.startswith("## Message ")), len(lines))
    fence, prev_subject = "", ""
    while i < len(lines):
        ln = lines[i]
        i += 1
        if _OWN_LINE_RE.match(ln):
            if fence:  # a code block that nobody closed ends with its message; often it is only a line of ~~~~
                out.append(fence)
                fence = ""
            if ln.startswith("### "):
                out.append("#" + ln)
                continue
            mid, meta = ln[len("## Message ") :].strip(), {}
            while i < len(lines) and (not lines[i].strip() or _META_RE.match(lines[i])) and len(meta) < 5:
                if m := _META_RE.match(lines[i]):
                    meta[m.group(1)] = m.group(2)
                elif meta:
                    break  # blank line after the header block
                i += 1
            out += ["", f"### {meta.get('date', '')[:16].replace('T', ' ')} · {meta.get('from', '')} ({mid})", ""]
            to = f"to: {meta.get('to', '')}" + (f"; cc: {meta['cc']}" if meta.get("cc") else "")
            out.append(to)
            subj = meta.get("subject", "")
            if slugify(subj) != slugify(prev_subject):
                out.append(f"subject: {subj}")
            prev_subject = subj
            out.append("")
            continue
        before, fence = fence, _fence_after(ln, fence)
        if not before and not fence:
            if h := re.match(r"^(#{1,6})\s", ln):
                ln = "#" * min(6, 4 + len(h.group(1))) + ln[len(h.group(1)) :]
            elif _POINTER_RE.match(ln.strip()):
                continue
        out.append(ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join([*out, fence])).strip()


def _participants(msgs: list[dict]) -> list[str]:
    """Everyone on the thread, once per address; with a display name when any message has one."""
    seen: dict[str, dict] = {}
    for m in msgs:
        for p in [m.get("from") or {}, *(m.get("to") or []), *(m.get("cc") or [])]:
            key = (p.get("email") or p.get("name") or "").lower()
            if key and (key not in seen or (p.get("name") and not seen[key].get("name"))):
                seen[key] = p
    return [fmt_person(p) for p in seen.values()]


def assemble(ws: Workspace, force: bool = False, log=print) -> dict:
    """Build raw/ files from the converted threads (`kbmail kb assemble`; run by `kb convert` and after images).

    A raw file is (re)written when its thread has new messages (`source_version`), or when the rendered
    thread changed since it was assembled (an image description or Mermaid diagram was added or fixed).
    Threads still waiting for image descriptions are left out until those are in."""
    conv = ws.load_json(CONVERTED, {})
    sel = ws.load_json(SELECTION, {})
    reg = imgs.load(ws)
    index = message_index(ws)
    stats = {"assembled": 0, "unchanged": 0, "waiting": 0}
    for tid, e in conv.items():
        if sel.get(tid, {}).get("decision") != "select":
            continue  # re-assessed as skip after conversion
        e.pop("formatted", None)  # flag kept by earlier versions; is_assembled() reads the raw file
        current = is_assembled(ws, e)
        if current and not force and "rendered" not in e:
            stats["unchanged"] += 1  # assembled by an earlier version: kept until the thread changes
            continue
        rendered = _render_thread(ws, reg, tid, e)
        if rendered is None:  # work/ is not in git: `kb convert` rebuilds it when the raw file is out of date
            stats["unchanged"] += int(current)
            continue
        text, pending = rendered
        stamp = short_hash(LAYOUT + text)
        if current and not force and e.get("rendered") == stamp:
            stats["unchanged"] += 1
            continue
        if pending:
            stats["waiting"] += 1
            log(f"  {tid}: waiting for image descriptions ({', '.join(pending)}); not assembled yet.")
            continue
        msgs = [r for i in e.get("message_ids", []) if (r := index.get(i))]
        title = str(e.get("title") or _subject(ws, msgs) or tid).strip()
        front = {
            "title": title,
            "thread": tid,
            "source_version": e["signature"],
            "areas": e.get("areas", []),
            "topics": _texts(sel.get(tid, {}).get("topics"), "topics"),
            "period": f"{msgs[0].get('date', '')[:10]} .. {msgs[-1].get('date', '')[:10]}" if msgs else "",
            "participants": _participants(msgs),
            "message_ids": e.get("message_ids", []),
        }
        conversation = _conversation(text)
        if e.get("kept"):
            front, conversation = _add_to_raw(ws, e, front, conversation)
        doc = f"# {title}\n\n{GENERATED_MARK}\n\n## Conversation\n\n{conversation}\n"
        target = ws.path(e["raw_target"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(dump_frontmatter(front, doc), encoding="utf-8", newline="\n")
        e["rendered"] = stamp
        e.pop("summary_prefill", None)
        for name in OBSOLETE_WORK_FILES:
            ws.path(CONVERT_DIR, tid, name).unlink(missing_ok=True)
        stats["assembled"] += 1
    ws.path(CONVERT_DIR, "QUEUE.md").unlink(missing_ok=True)  # the /kb-format queue of earlier versions
    ws.save_json(CONVERTED, conv)
    ws.record_run("kb_assemble", **stats)
    wait = f"; {stats['waiting']} waiting for image descriptions (review/images/REVIEW.md)" if stats["waiting"] else ""
    log(f"Assembled {stats['assembled']} raw file(s){wait}.")
    return stats


def status(ws: Workspace) -> dict:
    """Counts of threads. `to_assess` is work for /kb-select, `to_convert` for `kb convert`; threads that wait for the
    description of an image are in neither."""
    sel, conv, reg = ws.load_json(SELECTION, {}), ws.load_json(CONVERTED, {}), imgs.load(ws)
    eligible, index = eligible_threads(ws), message_index(ws)
    selected = {tid: s for tid, s in sel.items() if s["decision"] == "select"}
    assembled = {tid for tid, e in conv.items() if is_assembled(ws, e)}

    def outdated(tid: str, s: dict) -> bool:
        prev = conv.get(tid)
        msgs, kept = _mail_for_raw(ws, s, eligible.get(tid), prev, index)
        if not msgs:  # not exported here
            return False
        if not prev or prev.get("signature") != _signature(msgs, kept.get("ids", ())):
            return True
        return tid not in assembled and all(imgs.is_resolved(reg, i) for i in prev.get("images", []))

    return {
        "to_assess": len(_unassessed(eligible, sel)),
        "selected": len(selected),
        "skipped": len(sel) - len(selected),
        "to_convert": sum(outdated(tid, s) for tid, s in selected.items()),
        "converted": len(conv),
        "assembled": len(assembled),
    }
