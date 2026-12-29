"""`kbmail status`: one place that says what has been done and what is due next."""

from __future__ import annotations

from datetime import datetime

from kbmail import areas, batches, calibrate, images, kb, questions, wiki
from kbmail.labels import BATCHES, label_counts, load_labels
from kbmail.records import calendar_index, message_index
from kbmail.textutil import parse_dt
from kbmail.workspace import Workspace

# Steps of `kbmail sync` that depend on something outside the workspace, and what to check when one fails.
OUTSIDE_STEPS = {
    "export": "Outlook running? signed in?",
    "Outlook categories": "Outlook running? signed in?",
    "directory lookup": "VPN? password?",
}


def collect(ws: Workspace) -> dict:
    index = message_index(ws)
    labels = load_labels(ws)
    lab = label_counts(ws)
    unlabeled = sum(1 for mid in index.items if mid not in labels)
    lab_batches, sel_batches = batches.load(ws, BATCHES), batches.load(ws, kb.SELECT_BATCHES)
    cal = calibrate.status(ws)
    img = images.counts(ws)
    img_pending = img.get("image:pending", 0)
    svg_pending = img.get("svg:pending", 0)
    q = questions.counts(ws)
    kbs = kb.status(ws)
    conv = ws.load_json(kb.CONVERTED, {})
    unassembled = sum(1 for e in conv.values() if not kb.is_assembled(ws, e))
    wq = wiki.status(ws)
    all_runs = ws.load_json("state/runs.json", {})
    runs = {k: v.get("last_run") for k, v in all_runs.items() if not k.startswith("_")}
    last_export = parse_dt(runs.get("export_mail"))
    s = {
        "messages": len(index),
        "areas": areas.status(ws),
        "calendar_events": len(calendar_index(ws)),
        "labels": lab,
        "unlabeled": unlabeled,
        "label_batches_open": len(lab_batches["open"]),
        "label_results_ready": batches.answered(ws, lab_batches),
        "label_results_rejected": batches.rejected(ws, lab_batches),
        "calibration": cal,
        "kb": kbs,
        "kb_select_open": len(sel_batches["open"]),
        "kb_select_results_ready": batches.answered(ws, sel_batches),
        "kb_select_results_rejected": batches.rejected(ws, sel_batches),
        "unassembled_threads": unassembled,
        "images": img,
        "images_pending": img_pending,
        "svg_pending": svg_pending,
        "questions": q,
        "wiki": wq,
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
    return out


def next_actions(ws: Workspace, s: dict) -> list[str]:
    out = warnings(ws, s)
    ar = s["areas"]
    if not ws.me_emails:
        out.append("Edit kbmail.yaml: set `me.emails` (all your addresses).")
    if ar["result_ready"]:
        out.append("Import Copilot's area proposals: `kbmail areas import`.")
    elif not ar["configured"] and ar["proposals"]:
        out.append(
            f"Copilot: run `/kb-areas` to ask which of the {ar['proposals']} proposed area(s) to keep "
            "(or choose in a terminal: `kbmail areas pick`)."
        )
    elif not ar["configured"] and ar["digest"]:
        out.append("Copilot: run `/kb-areas` (proposes areas from work/areas/DISCOVER.md).")
    elif not ar["configured"]:
        out.append(
            "No areas yet: write them in kbmail.yaml `areas`, or let Copilot propose them from your mail "
            "(after the export): `/kb-areas`."
        )
    if s["messages"] == 0:
        out.append("Export mail: `kbmail export --days 30` (Windows/Outlook) or `kbmail import-eml <folder>`.")
        return out
    if not ar["configured"]:
        return out  # labeling and everything after it needs areas
    if s["label_results_ready"]:
        out.append(
            f"Import Copilot labels: `kbmail label import` ({len(s['label_results_ready'])} result file(s) ready)."
        )
    elif s["label_results_rejected"]:
        out.append(
            f"Copilot: correct the result of {', '.join(s['label_results_rejected'])} in work/labeling/ "
            "(`kbmail label import` lists what is wrong), then import again."
        )
    elif s["label_batches_open"]:
        out.append(f"Copilot: run `/kb-label` ({s['label_batches_open']} batch(es) in work/labeling/).")
    elif s["unlabeled"]:
        out.append(f"{s['unlabeled']} unlabeled message(s): `kbmail label prepare`, then Copilot `/kb-label`.")
    if s["labels"].get("proposed"):
        out.append(
            f"Review {s['labels']['proposed']} proposed label(s): `kbmail review` (or `kbmail review export-csv`)."
        )
    cal = s["calibration"]
    if cal["result_ready"]:
        out.append("Apply Copilot's area calibration: `kbmail calibrate import`.")
    elif cal["due"]:
        out.append(
            f"Calibrate the areas' descriptions and keywords ({cal['why']}): `kbmail calibrate prepare`, "
            "then Copilot `/kb-calibrate`."
        )
    if s["kb_select_results_ready"]:
        out.append("Import KB selection: `kbmail kb import`.")
    elif s["kb_select_results_rejected"]:
        out.append(
            f"Copilot: correct the result of {', '.join(s['kb_select_results_rejected'])} in work/kb_select/ "
            "(`kbmail kb import` lists what is wrong), then import again."
        )
    elif s["kb_select_open"]:
        out.append(f"Copilot: run `/kb-select` ({s['kb_select_open']} batch(es) in work/kb_select/).")
    if s["svg_pending"]:
        out.append(f"Copilot: run `/kb-svg` ({s['svg_pending']} SVG(s) too complex for automatic Mermaid conversion).")
    if s["images_pending"]:
        who = (
            "Copilot `/kb-images`"
            if ws.cfg("copilot.vision")
            else "you: review/images/REVIEW.md + `kbmail images import`"
        )
        out.append(f"{s['images_pending']} image(s) need descriptions ({who}).")
    if s["questions"].get("open"):
        out.append(
            f"{s['questions']['open']} open question(s) in review/questions.yaml: "
            "answer, then `kbmail questions ingest`."
        )
    if s["questions"].get("answered"):
        out.append("Ingest answered questions: `kbmail questions ingest`.")
    if s["unassembled_threads"] and not (s["images_pending"] or s["svg_pending"]):
        out.append(f"Run `kbmail kb assemble` ({s['unassembled_threads']} converted thread(s) without a raw file).")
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
        "Use the matching /kb-* skill for each action and follow AGENTS.md.",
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
    log("\nNext:")
    for i, a in enumerate(s["next"], 1):
        log(f"  {i}. {a}")
    return s
