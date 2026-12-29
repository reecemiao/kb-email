"""`kbmail status`: one place that says what has been done and what is due next.

Copilot and the user both follow the "Next" list, so each item says whose it is: `Copilot:` names the skill or command
it runs by itself, `User:` what only the user knows or decides. An item must go away once that has been done.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime

from kbmail import areas, calibrate, images, kb, questions, wiki
from kbmail.labels import label_counts, load_labels
from kbmail.records import calendar_index, message_index
from kbmail.textutil import parse_dt
from kbmail.workspace import Workspace, WorkspaceError

# Steps of `kbmail sync` that depend on something outside the workspace, and what to check when one fails.
OUTSIDE_STEPS = {
    "export": "Outlook running? signed in?",
    "Outlook categories": "Outlook running? signed in?",
    "directory lookup": "VPN? password?",
}


def collect(ws: Workspace) -> dict:
    index = message_index(ws)
    labels = load_labels(ws)
    damaged: list[str] = []

    def by_hand(read, default):
        """What is in a file the user edits. A typo in one must not hide everything else."""
        try:
            return read()
        except WorkspaceError as e:
            damaged.append(str(e))
            return default

    reg = images.load(ws)
    described = by_hand(lambda: images.described(ws, reg), {})
    undescribed = Counter(v["type"] for k, v in reg.items() if v["status"] == "pending" and k not in described)
    qs = by_hand(lambda: questions.load(ws), [])
    kbs = kb.status(ws)
    all_runs = ws.load_json("state/runs.json", {})
    runs = {k: v.get("last_run") for k, v in all_runs.items() if not k.startswith("_")}
    last_export = parse_dt(runs.get("export_mail"))
    s = {
        "messages": len(index),
        "areas": areas.status(ws),
        "calendar_events": len(calendar_index(ws)),
        "labels": label_counts(ws),
        "unlabeled": sum(1 for mid in index.items if mid not in labels),
        "calibration": calibrate.status(ws),
        "kb": kbs,
        "unassembled_threads": kbs["converted"] - kbs["assembled"],
        "images": images.counts(ws),
        "images_pending": undescribed["image"],
        "svg_pending": undescribed["svg"],
        "images_described": len(described),
        "questions": questions.counts(qs),
        "links_ready": questions.links_ready(ws, qs),
        "wiki": wiki.status(ws),
        "damaged_files": damaged,
        "last_runs": runs,
        "sync_problems": (all_runs.get("sync") or {}).get("problems") or [],
        "export_age_days": (datetime.now().astimezone() - last_export).total_seconds() / 86400 if last_export else None,
    }
    s["next"] = next_actions(ws, s)
    return s


def warnings(ws: Workspace, s: dict) -> list[str]:
    """Problems that silently stop the knowledge base from updating: listed before anything else."""
    out = []
    when = (s["last_runs"].get("sync") or "")[:16]
    for p in s.get("sync_problems") or []:
        check = OUTSIDE_STEPS.get(p.get("step"))
        out.append(
            f"WARNING: the last `kbmail sync` ({when}) failed at {p.get('step')}: {p.get('error')}. "
            + (f"Fix the cause ({check}) and run" if check else "The other steps ran. Fix the cause and run")
            + " `kbmail sync` again."
        )
    warn_days, age = ws.cfg("sync.warn_after_days"), s.get("export_age_days")
    if warn_days and age is not None and age > warn_days and ws.cfg("sync.export"):
        out.append(
            f"WARNING: no mail exported for {int(age)} days (last export {s['last_runs']['export_mail'][:16]}). "
            "Run `kbmail sync` or check the scheduled task and state/sync.log."
        )
    return out + [f"WARNING: {e}" for e in s["damaged_files"]]


def next_actions(ws: Workspace, s: dict) -> list[str]:
    out = warnings(ws, s)
    if s["messages"] == 0:
        out.append(
            "User: type `/kb-start` in Copilot Chat. It asks for your settings, exports the mail and leads through the "
            "first run. (By hand: `kbmail export --days 30`, or `kbmail import-eml <folder>` without Outlook.)"
        )
        return out
    ar = s["areas"]
    if not ws.me_emails:
        out.append("User: tell Copilot all your mail addresses (`/kb-start`), or set `me.emails` in kbmail.yaml.")
    if ar["result_ready"]:
        out.append("Copilot: run `/kb-areas` (its proposals are written, but not imported yet).")
    elif not ar["configured"] and ar["proposals"]:
        out.append(f"Copilot: run `/kb-areas` to ask which of the {ar['proposals']} proposed area(s) to keep.")
    elif not ar["configured"] and ar["digest"]:
        out.append("Copilot: run `/kb-areas` (proposes areas from work/areas/DISCOVER.md).")
    elif not ar["configured"]:
        out.append(
            "Copilot: run `/kb-areas`. No areas yet: it proposes some from the mail and asks which to keep. (Or the "
            "user writes them in kbmail.yaml `areas`.)"
        )
    if not ar["configured"]:
        return out  # labeling and everything after it needs areas
    if s["unlabeled"]:
        out.append(f"Copilot: run `/kb-label` ({s['unlabeled']} message(s) without a label).")
    if s["labels"].get("proposed"):
        out.append(
            f"User: confirm {s['labels']['proposed']} proposed label(s) with `kbmail review` in a terminal, or let "
            "Copilot show them in the chat or in Excel."
        )
    cal = s["calibration"]
    if cal["result_ready"]:
        out.append("Copilot: run `/kb-calibrate` (its changes to the areas are written, but not applied yet).")
    elif cal["due"]:
        out.append(f"Copilot: run `/kb-calibrate` ({cal['why']}).")
    kbs = s["kb"]
    if kbs["to_assess"]:
        out.append(f"Copilot: run `/kb-select` ({kbs['to_assess']} thread(s) to assess for the knowledge base).")
    elif kbs["to_convert"]:
        out.append(f"Copilot: run `kbmail kb convert` ({kbs['to_convert']} selected thread(s) not in raw/ yet).")
    if s["images_described"]:
        out.append(
            f"Copilot: run `kbmail images import` ({s['images_described']} image(s) described, not imported yet)."
        )
    if s["svg_pending"]:
        out.append(f"Copilot: run `/kb-svg` ({s['svg_pending']} SVG(s) too complex for automatic Mermaid conversion).")
    if s["images_pending"] and ws.cfg("copilot.vision"):
        out.append(f"Copilot: run `/kb-images` ({s['images_pending']} image(s) without a description).")
    elif s["images_pending"]:
        out.append(
            f"User: describe {s['images_pending']} image(s) in review/images/descriptions.yaml "
            "(they are shown in review/images/REVIEW.md), or tell Copilot what they show."
        )
    if n := s["questions"].get("answered"):
        out.append(f"Copilot: run `kbmail questions ingest` ({n} answer(s) in review/questions.yaml).")
    elif n := s["links_ready"]:
        out.append(f"Copilot: run `kbmail questions ingest` ({n} link(s) from hosts the user has allowed since).")
    if n := s["questions"].get("open"):
        out.append(f"User: answer {n} open question(s), in review/questions.yaml or by telling Copilot.")
    w = s["wiki"]
    if w["queue_new"] or w["queue_changed"] or w["queue_deleted"]:
        out.append(
            f"Copilot: run `/kb-wiki-ingest` ({w['queue_new']} new, {w['queue_changed']} changed, "
            f"{w['queue_deleted']} deleted raw file(s))."
        )
    if not out:
        out.append("All caught up. Try `/kb-suggest` for emails to send, or `/kb-draft <topic or message id>`.")
    return out


def hook_context(ws: Workspace) -> str:
    """Compact status for the agent session-start hook (`kbmail hook session-start`)."""
    s = collect(ws)
    lines = [
        f"kbmail workspace {ws.root} - state at session start:",
        f"- messages {s['messages']}, calendar events {s['calendar_events']}, unlabeled {s['unlabeled']}, "
        f"labels {s['labels'] or '-'}",
        f"- area calibration: {'DUE, ' if s['calibration']['due'] else ''}{s['calibration']['why']}",
        f"- KB: {s['kb']}; waiting for a raw file {s['unassembled_threads']}; images pending {s['images_pending']}, "
        f"SVGs for /kb-svg {s['svg_pending']}; questions {s['questions'] or '-'}",
        f"- wiki: {s['wiki']}",
        f"- copilot.vision: {str(bool(ws.cfg('copilot.vision'))).lower()}",
        "Next actions (in order):",
        *[f"{i}. {a}" for i, a in enumerate(s["next"], 1)],
        "This list is the state, not a request: do what the user asks. When that is a sync, run the skill or command "
        "of each `Copilot:` item yourself; `User:` items are for the user alone. Follow AGENTS.md.",
    ]
    return "\n".join(lines)


def print_status(ws: Workspace, log=print) -> dict:
    s = collect(ws)
    log(f"Workspace: {ws.root}")
    log(f"Messages: {s['messages']}  calendar events: {s['calendar_events']}  unlabeled: {s['unlabeled']}")
    log(f"Labels: {s['labels'] or '-'}")
    log(f"Area calibration: {'DUE - ' if s['calibration']['due'] else ''}{s['calibration']['why']}")
    log(f"KB: {s['kb']}  waiting for a raw file: {s['unassembled_threads']}")
    log(f"Images: {s['images'] or '-'}  questions: {s['questions'] or '-'}")
    log(f"Wiki: {s['wiki']}")
    hint = " (/kb-sync in Copilot Chat does what is marked Copilot)" if any("Copilot:" in a for a in s["next"]) else ""
    log(f"\nNext{hint}:")
    for i, a in enumerate(s["next"], 1):
        log(f"  {i}. {a}")
    return s
