"""Label store, Copilot labeling batches, and the interactive / CSV review.

state/labels.json:
  { "<message id>": {"labels": ["area1"], "status": "proposed|auto|confirmed",
                      "source": "copilot|thread|noise|user", "confidence": 0.8, "reason": "...",
                      "updated": "...", "history": [...] } }

status: proposed = Copilot suggestion awaiting review; auto = taken over from the confirmed labels of
the same mail thread (source "thread") or a meeting response without a comment (source "noise");
confirmed = reviewed by the user (the ground truth that area calibration measures Copilot against).
Every message that is neither gets its label from Copilot: there are no keyword rules.
"""

from __future__ import annotations

import csv
import io
import json
import locale
import os
import subprocess
import sys
from itertools import batched

from kbmail import batches
from kbmail.history import History
from kbmail.lock import workspace_lock
from kbmail.noise import render_clean
from kbmail.records import fmt_people, fmt_person, message_index, read_body, read_message, threads
from kbmail.redact import redact_for_copilot
from kbmail.textutil import compact, now_iso
from kbmail.workspace import OTHERS, Workspace, read_bytes, write_file

LABELS = "state/labels.json"
BATCHES = "state/label_batches.json"
WORKDIR = "work/labeling"
NOISE = "noise"  # label source for mail with no content of its own (kbmail.noise)
THREAD = "thread"  # label source for replies labeled like the rest of their thread
COPILOT = "copilot"
RETIRED_SOURCES = {"rule"}  # auto labels from the keyword rules kbmail no longer has: Copilot labels that mail


def load_labels(ws: Workspace) -> dict:
    return ws.load_json(LABELS, {})


def save_labels(ws: Workspace, labels: dict) -> None:
    ws.save_json(LABELS, labels)


def save_labels_merged(ws: Workspace, labels: dict, changed: set[str]) -> dict:
    """Write the `changed` entries of `labels` into the current labels.json and return the result.

    For long-running callers (the interactive review) that don't hold the workspace lock: anything
    another command wrote in the meantime (thread labels, Copilot proposals) is kept, and the user's
    answers are not overwritten by that command's older copy.
    """
    with workspace_lock(ws, "review"):
        fresh = load_labels(ws)
        for mid in changed:
            fresh[mid] = labels[mid]
        save_labels(ws, fresh)
    changed.clear()
    return fresh


def set_label(
    labels: dict, mid: str, areas: list[str], status: str, source: str, confidence=None, reason: str = ""
) -> None:
    prev = labels.get(mid)
    hist = (prev or {}).get("history", [])
    if prev:
        keys = ("labels", "status", "source", "confidence", "reason", "updated")
        hist = [*hist, {k: prev.get(k) for k in keys}][-10:]
    labels[mid] = {
        "labels": areas,
        "status": status,
        "source": source,
        "confidence": confidence,
        "reason": reason,
        "updated": now_iso(),
        "history": hist,
    }


def mark_empty_notices(ws: Workspace, labels: dict, records: list[dict]) -> int:
    """Label meeting responses and cancellations without a comment `others` (exported before they were skipped)."""
    from kbmail.noise import is_empty_notice, notice_kind

    n = 0
    for rec in records:
        if rec["id"] in labels or rec.get("kind") == "chat":
            continue
        try:
            meta, body = read_message(ws, rec)  # message_class is in the file (older indexes lack it)
        except FileNotFoundError:
            continue
        if is_empty_notice(ws, meta, body):
            set_label(
                labels, rec["id"], [OTHERS], "auto", NOISE, None, f"meeting {notice_kind(meta)} without a comment"
            )
            n += 1
    return n


# ---------------------------------------------------------------- batches for Copilot


def apply_thread_labels(ws: Workspace, log=print) -> dict:
    """Label unlabeled mail like the rest of its thread, when the thread's confirmed labels all agree.

    Most mail is replies, and a reply is nearly always about what its thread is about, so asking
    Copilot again costs tokens for nothing. Only mail threads with a real conversation id count
    (Outlook ConversationID, or References for .eml); subject-only grouping can join unrelated mail,
    and a Teams chat covers many topics over its days. Labels made here are `auto` (source
    `thread`) and are recomputed on every run: when the user changes a confirmed label, or the
    thread's confirmed labels stop agreeing, they follow or go back to the Copilot queue.
    """
    stats = {"labeled": 0, "updated": 0, "released": 0}
    labels = load_labels(ws)
    enabled = ws.cfg("labeling.inherit_thread", True)
    for msgs in threads(ws).values():
        mail = [m for m in msgs if m.get("source") != "teams" and m.get("conversation_id")]
        confirmed = [m["id"] for m in mail if labels.get(m["id"], {}).get("status") == "confirmed"]
        sets = {tuple(sorted(labels[m]["labels"])) for m in confirmed}
        areas = list(labels[confirmed[0]]["labels"]) if enabled and len(sets) == 1 else None
        for m in mail:
            cur = labels.get(m["id"])
            if cur and not (cur.get("status") == "auto" and cur.get("source") == THREAD):
                continue  # Copilot proposals and the user's decisions win
            if areas is None:
                if cur:
                    del labels[m["id"]]
                    stats["released"] += 1
                continue
            if cur and sorted(cur["labels"]) == sorted(areas):
                continue
            stats["updated" if cur else "labeled"] += 1
            more = f" and {len(confirmed) - 3} more" if len(confirmed) > 3 else ""
            set_label(
                labels,
                m["id"],
                areas,
                "auto",
                THREAD,
                None,
                f"thread: same labels as confirmed {', '.join(confirmed[:3])}{more}",
            )
    if any(stats.values()):
        save_labels(ws, labels)
        log(
            f"Thread labels: {stats['labeled']} new, {stats['updated']} updated, "
            f"{stats['released']} back to the queue (labeled like the confirmed mail in their thread)."
        )
    return stats


def release_retired(ws: Workspace, labels: dict, log=print) -> int:
    """Send mail that the removed keyword rules labeled (unreviewed) back to Copilot."""
    gone = [m for m, v in labels.items() if v.get("status") == "auto" and v.get("source") in RETIRED_SOURCES]
    for mid in gone:
        del labels[mid]
    if gone:
        save_labels(ws, labels)
        log(f"{len(gone)} message(s) labeled by the old keyword rules go to Copilot for labeling.")
    return len(gone)


def _area_block(ws: Workspace) -> list[str]:
    lines = []
    for i, a in enumerate(ws.areas, 1):
        kw = f" Keywords: {', '.join(a['keywords'])}." if a["keywords"] else ""
        lines.append(f"{i}. `{a['name']}` - {a['description']}{kw}")
    lines.append(f"{len(ws.areas) + 1}. `{OTHERS}` - not related to any area above")
    return lines


def prepare_batches(ws: Workspace, batch_size: int | None = None, limit: int | None = None, log=print) -> list[str]:
    from kbmail.areas import configured_areas

    if not configured_areas(ws):
        log(
            "No areas to label into yet. Write them in kbmail.yaml `areas`, or let Copilot propose them from "
            "your mail: /kb-areas in Copilot Chat."
        )
        return []
    batch_size = batch_size or ws.cfg("labeling.batch_size", 40)
    limit = ws.cfg("labeling.limit") if limit is None else limit
    preview = ws.cfg("labeling.preview_chars", 700)
    labels = load_labels(ws)
    release_retired(ws, labels, log)
    state = batches.load(ws, BATCHES)
    if n := batches.recycle(ws, BATCHES, state):
        log(f"{n} labeling batch(es) without a complete answer: their unlabeled messages are queued again.")
    in_open = {mid for b in state["open"].values() for mid in b["ids"]}
    pending = [r for r in message_index(ws).all() if r["id"] not in labels and r["id"] not in in_open]
    if ws.cfg("outlook.skip_meeting_responses", True) and (n := mark_empty_notices(ws, labels, pending)):
        save_labels(ws, labels)
        log(f"Labeled {n} meeting response(s)/cancellation(s) without a comment `{OTHERS}` (not sent to Copilot).")
    # After the meeting notices: an "Accepted: ..." without a comment stays `others` (noise), not the thread's.
    if apply_thread_labels(ws, log=log)["labeled"]:
        labels = load_labels(ws)
    pending = [r for r in pending if r["id"] not in labels]
    if limit:
        pending = pending[:limit]
    if not pending:
        n = len(state["open"])
        log(f"Nothing new to label; {n} open batch(es) in {WORKDIR}/." if n else "Nothing to label.")
        return []
    hist = History.of(ws)
    written = []
    for chunk in batched(pending, batch_size):
        name = f"batch_{state['next']:03d}"
        state["next"] += 1
        result = f"{WORKDIR}/{name}.result.jsonl"
        lines = [
            f"# Label batch {name} ({len(chunk)} messages)",
            "",
            "Assign each message to one or more areas, or `others`.",
            "",
            "## Areas",
            "",
            *_area_block(ws),
            "",
            "## Output",
            "",
            f"Write **`{result}`** with exactly one JSON object per line, one line per message below:",
            "",
            '```json\n{"id": "m0123456789a", "labels": ["area1"], "confidence": 0.85, "reason": "short why"}\n```',
            "",
            "confidence: 0.0-1.0, how sure you are. "
            "Use several labels only when the message is truly about several areas.",
            "",
            "## Messages",
            "",
        ]
        for rec in chunk:
            try:
                body = read_body(ws, rec)
            except FileNotFoundError:
                body = ""
            atts = ", ".join(a["name"] for a in rec.get("attachments") or [] if not a.get("inline"))
            lines += [
                f"### {rec['id']}",
                f"- {rec.get('date', '')[:16]} | {rec.get('source')} {rec.get('kind', '')} | "
                f"{rec.get('folder', '')} | {rec.get('direction', '')}",
                f"- from: {fmt_person(rec.get('from'))}",
                f"- to: {fmt_people(rec.get('to'), 5)}"
                + (f" | cc: {fmt_people(rec.get('cc'), 4)}" if rec.get("cc") else ""),
                f"- subject: {redact_for_copilot(ws, rec.get('subject') or '')}",
            ]
            if atts:
                lines.append(f"- attachments: {atts}")
            text = redact_for_copilot(ws, compact(render_clean(ws, hist, rec, body, labels=labels), preview))
            lines += ["", "> " + text.replace("\n", "\n> "), ""]
        p = ws.path(WORKDIR, f"{name}.md")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines), encoding="utf-8", newline="\n")
        state["open"][name] = {
            "ids": [r["id"] for r in chunk],
            "created": now_iso(),
            "file": ws.rel(p),
            "result": result,
        }
        written.append(ws.rel(p))
    ws.save_json(BATCHES, state)
    ws.record_run("label_prepare", batches=len(written), messages=len(pending))
    log(
        f"Wrote {len(written)} batch file(s) for {len(pending)} message(s) in {WORKDIR}/. "
        "Next: /kb-label in Copilot Chat."
    )
    return written


def _confidence(value) -> float | None:
    """Copilot's confidence as a number from 0 to 1, or None when it wrote something else ("high")."""
    try:
        c = float(value)
    except (TypeError, ValueError):
        return None
    return c if 0 <= c <= 1 else None


def import_results(ws: Workspace, log=print) -> dict:
    """Import Copilot's answers. Labels are saved batch by batch, before the batch closes, so that one bad file
    can't take another batch's labels with it."""
    labels = load_labels(ws)
    state = batches.load(ws, BATCHES)
    summary = {"imported": 0, "missing": 0, "errors": 0, "batches": 0}
    for name, b in list(state["open"].items()):
        rp = ws.path(b["result"])
        if not rp.exists():
            continue
        wanted = set(b["ids"])
        try:
            lines = batches.read_answer(rp).splitlines()
        except (OSError, ValueError) as e:
            lines = []
            summary["errors"] += 1
            log(f"  {name}: {e}")
        for n, line in enumerate(lines, 1):
            line = line.strip().rstrip(",")
            if not line or line.startswith(("```", "//", "#")):
                continue
            try:
                obj = json.loads(line)
                mid = obj["id"]
                raw = obj.get("labels") or obj.get("label")
                raw = raw if isinstance(raw, list) else [raw]
                areas = [ws.normalize_label(x) for x in raw]
                if mid not in wanted or None in areas or not areas:
                    raise ValueError(f"unknown id or label: {mid} {raw}")
            except (ValueError, KeyError, TypeError) as e:
                summary["errors"] += 1
                log(f"  {name} line {n}: {e}")
                continue
            if OTHERS in areas and len(areas) > 1:
                areas = [a for a in areas if a != OTHERS]
            cur = labels.get(mid)
            if cur and cur.get("status") == "confirmed":
                continue  # never overwrite the user's decision
            new = {
                "labels": areas,
                "confidence": _confidence(obj.get("confidence")),
                "reason": str(obj.get("reason") or ""),
            }
            if cur and cur.get("source") == COPILOT and all(cur.get(k) == v for k, v in new.items()):
                continue  # imported before; the file came back because of other lines
            set_label(labels, mid, areas, "proposed", COPILOT, new["confidence"], new["reason"])
            summary["imported"] += 1
        save_labels(ws, labels)
        if missing := [m for m in b["ids"] if m not in labels]:
            summary["missing"] += len(missing)
            log(
                f"  {name}: no valid line for {len(missing)} message(s): {', '.join(missing[:10])}"
                f"{' ...' if len(missing) > 10 else ''}. Correct {b['result']} (or write it again with only these) "
                "and import again. If nobody does, the next `kbmail label prepare` queues them again."
            )
            batches.reject(ws, BATCHES, state, name)
            continue
        batches.close(ws, BATCHES, state, name)
        summary["batches"] += 1
    ws.record_run("label_import", **summary)
    log(
        f"Imported {summary['imported']} label(s), {summary['batches']} batch(es) complete; "
        f"{summary['errors']} bad line(s), {summary['missing']} message(s) without a label. Next: "
        + (
            "correct the lines above and import again."
            if summary["missing"]
            else "the user confirms them (`kbmail review`)."
        )
    )
    return summary


# ---------------------------------------------------------------- interactive review


def _open_file(path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False)
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
    except Exception as e:
        print(f"(could not open {path}: {e})")


def review_queue(
    ws: Workspace, source: str = "proposed", area: str | None = None, order: str = "confidence"
) -> list[str]:
    labels = load_labels(ws)
    statuses = {"proposed": {"proposed"}, "auto": {"auto"}, "all": {"proposed", "auto"}}[source]
    ids = [m for m, v in labels.items() if v.get("status") in statuses and (not area or area in v["labels"])]
    if order == "confidence":
        conf = {m: _confidence(labels[m].get("confidence")) for m in ids}
        ids.sort(key=lambda m: (conf[m] is None, conf[m] or 0))
    return ids


def interactive_review(
    ws: Workspace,
    source: str = "proposed",
    area: str | None = None,
    order: str = "confidence",
    accept_above: float | None = None,
    input_fn=input,
    out=print,
) -> dict:
    labels = load_labels(ws)
    index = message_index(ws)
    ids = [m for m in review_queue(ws, source, area, order) if m in index]
    stats = {"confirmed": 0, "changed": 0, "skipped": 0}
    changed: set[str] = set()
    if accept_above is not None:
        for mid in list(ids):
            c = _confidence(labels[mid].get("confidence"))
            if c is not None and c >= accept_above:
                lab = labels[mid]
                set_label(
                    labels, mid, lab["labels"], "confirmed", "user", c, (lab.get("reason") or "") + " (bulk-accepted)"
                )
                stats["confirmed"] += 1
                changed.add(mid)
                ids.remove(mid)
        labels = save_labels_merged(ws, labels, changed)
        out(f"Bulk-accepted {stats['confirmed']} label(s) with confidence >= {accept_above}.")
    choices = ws.labels_allowed
    hist = History.of(ws)
    menu = "  ".join(f"[{i}] {a}" for i, a in enumerate(choices, 1))
    out(
        f"\n{len(ids)} label(s) to review. Keys: Enter=accept  1-{len(choices)} (e.g. 1,3)=set label(s)  "
        "v=view full  o=open .md file  s=skip  b=back  q=save & quit\n"
    )
    i = 0
    while 0 <= i < len(ids):
        mid = ids[i]
        rec, lab = index.get(mid), labels.get(mid)
        if lab is None:  # removed by another command while the review was open
            i += 1
            continue
        try:
            body = read_body(ws, rec)
        except FileNotFoundError:
            body = ""
        conf = lab.get("confidence")
        out("-" * 78)
        out(
            f"[{i + 1}/{len(ids)}] {mid}  {rec.get('date', '')[:16]}  "
            f"{rec.get('folder', '')}/{rec.get('direction', '')}"
        )
        out(f"From: {fmt_person(rec.get('from'))}")
        out(f"To:   {fmt_people(rec.get('to'), 4)}")
        out(f"Subj: {rec.get('subject', '')}")
        out(compact(render_clean(ws, hist, rec, body, labels=labels), 900))
        out(f"\n=> proposed: {', '.join(lab['labels'])}  (conf {conf}, {lab.get('source')}): {lab.get('reason', '')}")
        out(menu)
        ans = input_fn("> ").strip().lower()
        if ans == "q":
            break
        if ans == "b":
            i = max(0, i - 1)
            continue
        if ans == "s":
            stats["skipped"] += 1
            i += 1
            continue
        if ans == "v":
            out(body)
            input_fn("(Enter to continue) ")
            continue
        if ans == "o":
            _open_file(ws.path(rec["path"]))
            continue
        if ans == "":
            set_label(labels, mid, lab["labels"], "confirmed", "user", conf, lab.get("reason", ""))
            stats["confirmed"] += 1
            changed.add(mid)
        else:
            try:
                picked = [choices[int(x) - 1] for x in ans.replace(" ", "").split(",") if x]
            except (ValueError, IndexError):
                out("?? not understood")
                continue
            if OTHERS in picked and len(picked) > 1:
                picked = [p for p in picked if p != OTHERS]
            set_label(labels, mid, picked, "confirmed", "user", 1.0, f"changed by user from {lab['labels']}")
            stats["changed"] += 1
            changed.add(mid)
        labels = save_labels_merged(ws, labels, changed)
        i += 1
    with workspace_lock(ws, "review"):  # every answer is saved above; runs.json is shared state too
        ws.record_run("review", **stats)
    out(f"\nReview saved: {stats}")
    if stats["confirmed"] or stats["changed"]:
        out("Next: tell Copilot that you are done, or type /kb-sync in Copilot Chat. It goes on from here.")
    return stats


# ---------------------------------------------------------------- CSV round trip (Excel review)

CSV_FILE = "review/labels_review.csv"
ACCEPT = ("ok", "y", "yes", "✓")


def _csv_rows(ws: Workspace) -> list[dict]:
    """The review list as Excel saved it: maybe in the code page of Windows, in some countries with semicolons."""
    data = read_bytes(ws.path(CSV_FILE)) or b""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode(locale.getencoding(), errors="replace")
    return list(csv.DictReader(io.StringIO(text), delimiter=";" if text.startswith("id;") else ","))


def _cell(text: str) -> str:
    """Text from a mail, which Excel must not take for a formula."""
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def export_csv(ws: Workspace, source: str = "proposed", log=print) -> str:
    """Write the review list for Excel. Decisions in an earlier list that nobody has imported yet are kept, except an
    "ok" to a proposal that has changed since."""
    labels = load_labels(ws)
    index = message_index(ws)
    earlier = {r.get("id"): r for r in _csv_rows(ws) if (r.get("decision") or "").strip()}
    kept = 0
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(["id", "date", "from", "subject", "proposed", "confidence", "reason", "decision"])
    for mid in review_queue(ws, source):
        rec = index.get(mid)
        if not rec:
            continue
        lab = labels[mid]
        proposed = ";".join(lab["labels"])
        old = earlier.get(mid, {})
        decision = (old.get("decision") or "").strip()
        if decision.lower() in ACCEPT and old.get("proposed") != proposed:
            decision = ""
        kept += bool(decision)
        w.writerow(
            [
                mid,
                rec.get("date", "")[:16],
                _cell((rec.get("from") or {}).get("email") or ""),
                _cell(redact_for_copilot(ws, rec.get("subject") or "")),  # which may show the list in the chat
                proposed,
                lab.get("confidence"),
                _cell(lab.get("reason") or ""),
                decision,
            ]
        )
    p = ws.path(CSV_FILE)
    write_file(p, "\ufeff" + buf.getvalue())  # with the mark, Excel shows non-ASCII names correctly
    log(
        f"Wrote {ws.rel(p)}" + (f" with {kept} decision(s) from the earlier list" if kept else "") + ". The user fills "
        "'decision': ok | area names separated by ';' | blank = undecided. Then `kbmail review import-csv`."
    )
    return ws.rel(p)


def import_csv(ws: Workspace, log=print) -> dict:
    """Take over the decisions in the review list. Importing it again changes nothing."""
    labels = load_labels(ws)
    stats = {"confirmed": 0, "changed": 0, "invalid": 0}
    if not ws.path(CSV_FILE).exists():
        log(f"No review list: `kbmail review export-csv` writes {CSV_FILE}.")
        return stats
    for row in _csv_rows(ws):
        mid, dec = row.get("id"), (row.get("decision") or "").strip()
        lab = labels.get(mid)
        if not dec or not lab:
            continue
        done = lab.get("status") == "confirmed"
        if dec.lower() in ACCEPT:
            if done:
                continue
            if row.get("proposed") != ";".join(lab["labels"]):  # the user said "ok" to something else
                stats["invalid"] += 1
                log(f"  {mid}: is labeled {', '.join(lab['labels'])} by now; `kbmail review export-csv` shows it")
                continue
            set_label(labels, mid, lab["labels"], "confirmed", "user", lab.get("confidence"), lab.get("reason", ""))
            stats["confirmed"] += 1
            continue
        areas = [ws.normalize_label(x) for x in dec.replace(",", ";").split(";") if x.strip()]
        if not areas or None in areas:
            stats["invalid"] += 1
            log(f"  {mid}: invalid decision {dec!r}")
            continue
        if done and lab["labels"] == areas:
            continue
        set_label(labels, mid, areas, "confirmed", "user", 1.0, "set in CSV review")
        stats["changed"] += 1
    save_labels(ws, labels)
    ws.record_run("review", **stats)
    log(f"CSV review imported: {stats}")
    return stats


def label_counts(ws: Workspace) -> dict:
    out: dict = {}
    for v in load_labels(ws).values():
        out.setdefault(v["status"], 0)
        out[v["status"]] += 1
    return out
