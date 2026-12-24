"""Area calibration: when you keep correcting Copilot's labels, tune the areas' descriptions and keywords.

Copilot labels every message from the area block of its batch file: each area's name, description and
keywords (kbmail.yaml `areas`). Your review measures how well that block works: a confirmed label that
differs from Copilot's proposal is a correction. Once enough corrections pile up since the last
calibration, `kbmail calibrate prepare` writes the evidence and /kb-calibrate proposes new wording.

work/areas/CALIBRATE.md                agreement per area, corrections with Copilot's reason, keyword
                                       evidence, candidate keywords, earlier conclusions
work/areas/calibrate.result.jsonl      Copilot's new description/keywords per area it changes
state/areas_history/areas_<stamp>.yaml the areas before each calibration (to compare or roll back)
config/areas_journal.md                what changed and why; `kbmail calibrate import` appends to it
"""

from __future__ import annotations

import json
import re
import shutil
from collections import Counter, defaultdict
from datetime import datetime

import yaml

from kbmail.areas import configured_areas, write_areas
from kbmail.batches import read_answer
from kbmail.history import History
from kbmail.labels import BATCHES, COPILOT, load_labels, save_labels
from kbmail.noise import render_clean
from kbmail.records import message_index, participants, read_message
from kbmail.redact import redact_for_copilot
from kbmail.textutil import compact, email_domain, now_iso, parse_dt, tokenize
from kbmail.workspace import OTHERS, Workspace

CONTEXT = "work/areas/CALIBRATE.md"
RESULT = "work/areas/calibrate.result.jsonl"
HISTORY_DIR = "state/areas_history"
JOURNAL = "config/areas_journal.md"
RUN = "areas_calibrate"
MAX_KEYWORDS = 12
MAX_CORRECTIONS = 60


# ---------------------------------------------------------------- what Copilot proposed vs what you confirmed


def copilot_proposal(lab: dict) -> dict | None:
    """Copilot's last proposal for a label the user confirmed (kept in the label's history), or None."""
    if lab.get("status") != "confirmed":
        return None
    return next((h for h in reversed(lab.get("history") or []) if h.get("source") == COPILOT), None)


def reviewed(ws: Workspace, since: datetime | None = None, labels: dict | None = None) -> list[dict]:
    """Copilot proposals the user has reviewed, proposed after `since` (made with the current areas)."""
    out = []
    for mid, lab in (labels if labels is not None else load_labels(ws)).items():
        prop = copilot_proposal(lab)
        if not prop or not prop.get("labels"):
            continue
        at = parse_dt(prop.get("updated"))
        if since and (at is None or at <= since):
            continue
        out.append(
            {
                "id": mid,
                "proposed": sorted(prop["labels"]),
                "truth": sorted(lab["labels"]),
                "confidence": prop.get("confidence"),
                "reason": prop.get("reason") or "",
                "proposed_at": prop.get("updated") or "",
                "confirmed_at": lab.get("updated") or "",
            }
        )
    out.sort(key=lambda r: r["confirmed_at"], reverse=True)
    return out


def corrections(items: list[dict]) -> list[dict]:
    return [r for r in items if r["proposed"] != r["truth"]]


def agreement(ws: Workspace, items: list[dict]) -> dict:
    per = {a: {"tp": 0, "fp": 0, "fn": 0} for a in ws.labels_allowed}
    for r in items:
        pred, truth = set(r["proposed"]), set(r["truth"])
        for a in pred | truth:
            c = per.setdefault(a, {"tp": 0, "fp": 0, "fn": 0})  # an area removed since still shows up
            c["tp" if a in pred and a in truth else "fp" if a in pred else "fn"] += 1
    for c in per.values():
        c["precision"] = round(c["tp"] / (c["tp"] + c["fp"]), 2) if c["tp"] + c["fp"] else None
        c["recall"] = round(c["tp"] / (c["tp"] + c["fn"]), 2) if c["tp"] + c["fn"] else None
    n, wrong = len(items), len(corrections(items))
    return {
        "reviewed": n,
        "corrected": wrong,
        "agreement": round((n - wrong) / n, 3) if n else None,
        "per_area": per,
    }


def _since(ws: Workspace) -> datetime | None:
    last = ws.last_run(RUN)
    return parse_dt(last["last_run"]) if last else None


def due(ws: Workspace) -> tuple[bool, str]:
    """Due once `calibration.after_corrections` corrections and `calibration.min_correction_rate` are reached."""
    if not configured_areas(ws):
        return False, "no areas yet"
    since = _since(ws)
    items = reviewed(ws, since)
    n, wrong = len(items), len(corrections(items))
    after = ws.cfg("calibration.after_corrections", 10)
    rate = ws.cfg("calibration.min_correction_rate", 0.1)
    when = f"since the calibration on {since:%Y-%m-%d}" if since else "so far (never calibrated)"
    why = f"you corrected {wrong} of {n} reviewed Copilot label(s) {when}"
    if n:
        why += f" ({wrong / n:.0%})"
    return bool(n) and wrong >= after and wrong / n >= rate, why


# ---------------------------------------------------------------- evidence for Copilot


def _matcher(keyword: str):
    kw = keyword.strip()
    if not kw:
        return lambda text: False
    if kw.isascii():  # whole words, so "api" doesn't match "rapid"
        rx = re.compile(r"(?<![\w])" + re.escape(kw) + r"(?![\w])", re.I)
        return lambda text: bool(rx.search(text))
    low = kw.lower()  # CJK and other scripts without spaces: a substring
    return lambda text: low in text.lower()


def _seen_text(ws: Workspace, hist: History, rec: dict, labels: dict, chars: int) -> str:
    """Roughly what Copilot saw in the batch: subject, attachment names and the cleaned preview."""
    try:
        _, body = read_message(ws, rec)
    except FileNotFoundError:
        body = ""
    atts = " ".join(a.get("name", "") for a in rec.get("attachments") or [] if not a.get("inline"))
    return "\n".join([rec.get("subject") or "", atts, compact(render_clean(ws, hist, rec, body, labels=labels), chars)])


def keyword_evidence(ws: Workspace, items: list[dict], texts: dict[str, str]) -> dict[str, list[dict]]:
    """Per area and keyword: in how many reviewed messages it appears, how many really belong to the area,
    and how often Copilot proposed the area wrongly while the keyword was in the text."""
    out: dict[str, list[dict]] = {}
    for a in configured_areas(ws):
        rows = []
        for kw in a["keywords"]:
            match = _matcher(str(kw))
            hits = [r for r in items if r["id"] in texts and match(texts[r["id"]])]
            rows.append(
                {
                    "keyword": str(kw),
                    "hits": len(hits),
                    "in_area": sum(1 for r in hits if a["name"] in r["truth"]),
                    "misled": sum(1 for r in hits if a["name"] in r["proposed"] and a["name"] not in r["truth"]),
                }
            )
        out[a["name"]] = rows
    return out


def _verdict(row: dict) -> str:
    if not row["hits"]:
        return "not in any reviewed mail"
    if row["misled"] >= 2 and row["misled"] * 2 >= row["in_area"]:
        return "MISLEADING: too generic, or shared with another area"
    if row["hits"] >= 3 and row["in_area"] / row["hits"] < 0.5:
        return "weak: mostly in mail of other areas"
    return ""


def candidate_keywords(ws: Workspace, labels: dict, min_support: int = 3, min_purity: float = 0.8) -> dict:
    """Subject words, sender domains and Outlook categories that predict an area among all confirmed labels."""
    index = message_index(ws)
    me = {email_domain(e) for e in ws.me_emails}
    counts: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for mid, lab in labels.items():
        if lab.get("status") != "confirmed" or mid not in index:
            continue
        rec = index.get(mid)
        feats = {("subject word", t) for t in set(tokenize(rec.get("subject", ""))) if len(t) >= 3}
        feats |= {("sender domain", email_domain((rec.get("from") or {}).get("email", "")))}
        feats |= {("participant domain", email_domain(e)) for e in participants(rec)}
        feats |= {("category", c) for c in rec.get("categories") or []}
        for f in feats:
            if f[1] and f[1] not in me:
                for a in lab["labels"]:
                    counts[f][a] += 1
    known = {a["name"]: {str(k).lower() for k in a["keywords"]} for a in configured_areas(ws)}
    out: dict[str, list[dict]] = defaultdict(list)
    for (kind, value), c in counts.items():
        total = sum(c.values())
        area, n = c.most_common(1)[0]
        if area in known and total >= min_support and n / total >= min_purity and value.lower() not in known[area]:
            out[area].append({"kind": kind, "value": value, "support": total, "purity": round(n / total, 2)})
    for area in out:
        out[area].sort(key=lambda d: (-d["support"], -d["purity"]))
    return dict(out)


def _area_lines(ws: Workspace) -> list[str]:
    lines = []
    for a in ws.areas:
        kws = ", ".join(str(k) for k in a["keywords"]) or "-"
        lines.append(f"- `{a['name']}`: {a['description'] or '(no description)'} | keywords: {kws}")
    lines.append(f"- `{OTHERS}`: not related to any area above")
    return lines


def _agreement_table(ag: dict) -> list[str]:
    lines = [
        "| area | agreed | proposed wrongly | missed | precision | recall |",
        "|---|---|---|---|---|---|",
    ]
    for a, c in ag["per_area"].items():
        if c["tp"] or c["fp"] or c["fn"]:
            lines.append(f"| {a} | {c['tp']} | {c['fp']} | {c['fn']} | {c['precision']} | {c['recall']} |")
    return lines


def prepare(ws: Workspace, log=print) -> str | None:
    """Write work/areas/CALIBRATE.md: what Copilot got wrong since the last calibration, and why it might have."""
    areas = configured_areas(ws)
    if not areas:
        log("No areas to calibrate yet: pick them first (`kbmail areas discover`, /kb-areas).")
        return None
    labels = load_labels(ws)
    since = _since(ws)
    items = reviewed(ws, since, labels)
    if not items:
        log("Nothing to calibrate: no Copilot label made since the last calibration has been reviewed yet.")
        return None
    ag = agreement(ws, items)
    wrong = corrections(items)
    index = message_index(ws)
    hist = History.of(ws)
    chars = ws.cfg("labeling.preview_chars", 1000)
    texts = {r["id"]: _seen_text(ws, hist, index.get(r["id"]), labels, chars) for r in items if r["id"] in index}
    evidence = keyword_evidence(ws, items, texts)
    matchers = {a["name"]: [(str(k), _matcher(str(k))) for k in a["keywords"]] for a in areas}
    when = f"since the last calibration ({since:%Y-%m-%d})" if since else "so far"
    shown = f", first {MAX_CORRECTIONS}" if len(wrong) > MAX_CORRECTIONS else ""
    lines = [
        f"# Calibrate areas ({now_iso()[:16]})",
        "",
        "Copilot labels mail from the area list below: each area's name, description and keywords, exactly as",
        f"written here. {when.capitalize()} the user reviewed {ag['reviewed']} of its labels and corrected "
        f"{ag['corrected']} (agreement {ag['agreement']:.0%}).",
        "Find what in the descriptions and keywords led Copilot wrong, and change only that.",
        "",
        "## Areas now",
        "",
        *_area_lines(ws),
        "",
        f"## Agreement per area ({when})",
        "",
        "agreed = Copilot and the user chose the area; proposed wrongly = Copilot chose it, the user removed it;",
        "missed = the user added it.",
        "",
        *_agreement_table(ag),
        "",
        f"## Corrections ({len(wrong)}, newest first{shown})",
        "",
    ]
    for r in wrong[:MAX_CORRECTIONS]:
        rec = index.get(r["id"]) or {}
        conf = f", confidence {r['confidence']}" if r["confidence"] is not None else ""
        lines += [
            f"### {r['id']} | {redact_for_copilot(ws, rec.get('subject') or '(no subject)')}",
            f"- {rec.get('date', '')[:10]} | from {(rec.get('from') or {}).get('email', '')}",
            f"- Copilot: {', '.join(r['proposed'])} ({r['reason'] or 'no reason'}{conf})"
            f" -> user: {', '.join(r['truth'])}",
        ]
        found = []
        for a in sorted(set(r["proposed"]) | set(r["truth"])):
            kws = [k for k, m in matchers.get(a, []) if r["id"] in texts and m(texts[r["id"]])]
            if kws:
                found.append(f"{a}: {', '.join(kws)}")
        if found:
            lines.append(f"- keywords in the text: {'; '.join(found)}")
        if r["id"] in texts:
            preview = compact(texts[r["id"]].split("\n", 2)[-1], 300)
            if preview.strip():
                lines.append("> " + redact_for_copilot(ws, preview).replace("\n", " "))
        lines.append("")
    lines += [
        f"## Keyword evidence (the {ag['reviewed']} reviewed messages above, as Copilot saw them)",
        "",
        "in = messages whose text has the keyword; in area = of those, how many the user put in the area;",
        "misled = Copilot proposed the area, the user removed it, and the keyword was in the text.",
        "",
        "| area | keyword | in | in area | misled | note |",
        "|---|---|---|---|---|---|",
    ]
    for area, rows in evidence.items():
        for row in rows:
            lines.append(
                f"| {area} | {row['keyword']} | {row['hits']} | {row['in_area']} | {row['misled']} | {_verdict(row)} |"
            )
        if not rows:
            lines.append(f"| {area} | (no keywords) | | | | |")
    lines += [
        "",
        "## Candidate keywords (all confirmed labels: support >= 3, purity >= 0.8, not yet a keyword)",
        "",
        'Sender and participant domains are better said in the description ("mail from vendor X") than as keywords.',
        "",
    ]
    cands = candidate_keywords(ws, labels)
    for a in areas:
        rows = cands.get(a["name"]) or []
        if rows:
            lines.append(f"### {a['name']}")
            lines += [f"- {c['kind']} `{c['value']}` (support {c['support']}, purity {c['purity']})" for c in rows[:15]]
            lines.append("")
    if not cands:
        lines += ["- none yet", ""]
    journal = ws.path(JOURNAL)
    if journal.exists():
        lines += [
            f"## Earlier conclusions ({JOURNAL}, latest last)",
            "",
            journal.read_text(encoding="utf-8")[-5000:],
            "",
        ]
    lines += [
        "## Output",
        "",
        f"Write **`{RESULT}`** with one JSON object per line, one line per area you change:",
        "",
        '```json\n{"name": "payments", "description": "Payment API, billing and invoices with vendor X", '
        '"keywords": ["payment", "invoice", "PAYMIG"], "why": "fixes 4 build mails proposed as payments"}\n```',
        "",
        f"- name: an area above (not `{OTHERS}`). Adding, renaming or removing areas is `/kb-areas`, not this.",
        "- description: the whole new one-line description (leave it out to keep the current one)",
        f"- keywords: the whole new list, at most {MAX_KEYWORDS} (leave it out to keep the current one)",
        "- why: the corrections this fixes, in a few words",
        "",
        "Leave out areas that need no change. If nothing should change, write the file empty.",
    ]
    p = ws.path(CONTEXT)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    ws.record_run("calibrate_prepare", reviewed=ag["reviewed"], corrected=ag["corrected"], agreement=ag["agreement"])
    log(
        f"Wrote {CONTEXT}: {ag['corrected']} correction(s) in {ag['reviewed']} reviewed Copilot label(s). "
        "Next: run /kb-calibrate in Copilot Chat, then `kbmail calibrate import`."
    )
    return ws.rel(p)


# ---------------------------------------------------------------- Copilot's changes -> kbmail.yaml


def _parse_result(ws: Workspace, text: str, log) -> tuple[dict[str, dict], int]:
    names = {a["name"] for a in configured_areas(ws)}
    changes: dict[str, dict] = {}
    errors = 0
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip().rstrip(",")
        if not line or line.startswith(("```", "//", "#")):
            continue
        try:
            obj = json.loads(line)
            name = str(obj["name"]).strip()
            if name not in names:
                raise ValueError(f"{name!r} is not a configured area (allowed: {', '.join(sorted(names))})")
            if name in changes:
                raise ValueError(f"{name}: changed twice")
            change = {"why": str(obj.get("why") or "").strip()}
            if "description" in obj:
                desc = str(obj["description"] or "").strip()
                if not desc:
                    raise ValueError(f"{name}: description is empty (leave it out to keep the current one)")
                change["description"] = desc
            if "keywords" in obj:
                kws = obj["keywords"] or []
                kws = kws.split(",") if isinstance(kws, str) else kws
                if not isinstance(kws, list):
                    raise ValueError(f"{name}: keywords must be a list")
                kws = list(dict.fromkeys(str(k).strip() for k in kws if str(k).strip()))
                if len(kws) > MAX_KEYWORDS:
                    raise ValueError(f"{name}: {len(kws)} keywords, at most {MAX_KEYWORDS}")
                change["keywords"] = kws
        except (ValueError, KeyError, TypeError) as e:
            errors += 1
            log(f"  line {n}: {e}")
            continue
        changes[name] = change
    return changes, errors


def _diff(old: dict, new: dict) -> list[str]:
    out = []
    if old["description"] != new["description"]:
        out.append(
            f"description: {json.dumps(old['description'], ensure_ascii=False)} -> "
            f"{json.dumps(new['description'], ensure_ascii=False)}"
        )
    before, after = [str(k) for k in old["keywords"]], new["keywords"]
    added = [k for k in after if k not in before]
    removed = [k for k in before if k not in after]
    if added or removed:
        out.append("keywords: " + " ".join([*(f"+{k}" for k in added), *(f"-{k}" for k in removed)]))
    return out


def _drop_stale_batches(ws: Workspace) -> int:
    """Open labeling batches nobody answered yet still carry the old area list: write them again later."""
    state = ws.load_json(BATCHES, {"next": 1, "open": {}})
    stale = [n for n, b in state["open"].items() if not ws.path(b["result"]).exists()]
    for name in stale:
        ws.path(state["open"][name]["file"]).unlink(missing_ok=True)
        del state["open"][name]
    if stale:
        ws.save_json(BATCHES, state)
    return len(stale)


def import_result(ws: Workspace, note: str = "", requeue: bool = False, log=print) -> dict:
    """Apply Copilot's changes to kbmail.yaml `areas`, keep a snapshot and a journal entry.

    All or nothing: if any line is invalid, nothing changes. An empty result file means "no change" and
    still counts as a calibration, so the next one is due only after new corrections.
    """
    summary = {"changed": [], "errors": 0, "requeued": 0, "stale_batches": 0}
    rp = ws.path(RESULT)
    if not rp.exists():
        log(f"Nothing to import: run `kbmail calibrate prepare`, then /kb-calibrate to write {RESULT}.")
        summary["errors"] = 1
        return summary
    try:
        changes, errors = _parse_result(ws, read_answer(rp), log)
    except ValueError as e:
        log(str(e))
        errors = 1
    if errors:
        summary["errors"] = errors
        log(f"{errors} bad line(s): nothing changed. Fix {RESULT} and import again.")
        return summary
    since = _since(ws)
    ag = agreement(ws, reviewed(ws, since))
    old = ws.areas
    new, diffs = [], {}
    for a in old:
        b = {**a, **{k: v for k, v in changes.get(a["name"], {}).items() if k != "why"}}
        new.append({k: b[k] for k in ("name", "description", "keywords")})
        if d := _diff(a, b):
            diffs[a["name"]] = d
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if diffs:
        hist_dir = ws.path(HISTORY_DIR)
        hist_dir.mkdir(parents=True, exist_ok=True)
        snap = {"areas": [{k: a[k] for k in ("name", "description", "keywords")} for a in old]}
        (hist_dir / f"areas_{stamp}.yaml").write_text(
            yaml.safe_dump(snap, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8", newline="\n"
        )
        write_areas(ws, new, "calibrate import")
    _append_journal(ws, ag, since, diffs, changes, note)
    summary["changed"] = sorted(diffs)
    if diffs:
        summary["stale_batches"] = _drop_stale_batches(ws)
        labels = load_labels(ws)
        pending = [m for m, v in labels.items() if v.get("status") == "proposed" and v.get("source") == COPILOT]
        if requeue and pending:
            for mid in pending:
                del labels[mid]
            save_labels(ws, labels)
            summary["requeued"] = len(pending)
    done = ws.path("work/areas/done")
    done.mkdir(parents=True, exist_ok=True)
    for f in (rp, ws.path(CONTEXT)):
        if f.exists():
            shutil.move(str(f), done / f"{f.stem}_{stamp}{f.suffix}")
    ws.record_run(
        RUN,
        reviewed=ag["reviewed"],
        corrected=ag["corrected"],
        agreement=ag["agreement"],
        changed=summary["changed"],
        note=note,
    )
    for name, d in diffs.items():
        log(f"  {name}: " + "; ".join(d))
    if not diffs:
        log("Calibration recorded: Copilot found nothing to change in the areas.")
        return summary
    log(
        f"kbmail.yaml areas updated ({', '.join(summary['changed'])}); "
        f"previous version in {HISTORY_DIR}/areas_{stamp}.yaml."
    )
    if summary["stale_batches"]:
        log(f"Dropped {summary['stale_batches']} unanswered labeling batch(es) written with the old areas.")
    if summary["requeued"]:
        log(f"{summary['requeued']} unreviewed Copilot label(s) go back to the queue to be labeled again.")
    elif pending:
        log(
            f"{len(pending)} unreviewed Copilot label(s) were made with the old areas. Review them as usual, or "
            "label them again with `kbmail calibrate import --requeue` next time."
        )
    log("Next: `kbmail label prepare`, then /kb-label.")
    return summary


def _append_journal(ws: Workspace, ag: dict, since, diffs: dict, changes: dict, note: str) -> None:
    p = ws.path(JOURNAL)
    head = (
        ""
        if p.exists()
        else (
            "# Areas journal\n\nOne entry per area calibration (`kbmail calibrate import` writes them; newest last).\n"
        )
    )
    window = f"since {since:%Y-%m-%d}" if since else "first calibration"
    lines = [
        "",
        f"## {now_iso()[:16]}",
        "",
        f"Before ({window}): {ag['corrected']} of {ag['reviewed']} reviewed Copilot labels corrected"
        + (f", agreement {ag['agreement']:.0%}." if ag["agreement"] is not None else "."),
    ]
    weak = [
        f"{a} (precision {c['precision']}, recall {c['recall']})"
        for a, c in ag["per_area"].items()
        if (c["precision"] is not None and c["precision"] < 0.8) or (c["recall"] is not None and c["recall"] < 0.8)
    ]
    if weak:
        lines.append(f"Weak areas: {', '.join(weak)}.")
    for name, d in diffs.items():
        why = changes.get(name, {}).get("why")
        lines.append(f"- `{name}`: {'; '.join(d)}" + (f". Why: {why}" if why else ""))
    if not diffs:
        lines.append("- no change")
    if note:
        lines.append(f"Note: {note}")
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as f:
        f.write(head + "\n".join(lines) + "\n")


# ---------------------------------------------------------------- status


def status(ws: Workspace) -> dict:
    is_due, why = due(ws)
    return {"due": is_due, "why": why, "result_ready": ws.path(RESULT).exists(), "context": ws.path(CONTEXT).exists()}


def print_report(ws: Workspace, log=print) -> dict:
    is_due, why = due(ws)
    ag = agreement(ws, reviewed(ws, _since(ws)))
    log(f"Calibration {'DUE' if is_due else 'not due'}: {why}.")
    if ag["reviewed"]:
        for line in _agreement_table(ag):
            log(line)
    return ag
