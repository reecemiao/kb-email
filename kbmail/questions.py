"""Open questions for the user (step 8): unknown terms, systems, missing links.

review/questions.yaml is a plain list the user can edit in VS Code:

- id: q0007
  question: What is "ZPLAN"? Is there a documentation page?
  context: thread t1a2b..: Capacity plan review
  step: kb-select
  status: open            # open | answered | ingested | dismissed
  answer: ""              # free text; URLs found here are fetched into raw/web/

`kbmail questions ingest` turns answers into raw/notes/answers-<date>.md and
fetches linked pages (markitdown) into raw/web/, so the wiki picks them up.

Only from hosts the user has listed (see kbmail.hosts): Copilot can edit questions.yaml,
and the address of a link can carry mail text to its server.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from kbmail import hosts
from kbmail.convert import session as convert_session
from kbmail.convert import url_to_markdown
from kbmail.redact import redact
from kbmail.textutil import dump_frontmatter, now_iso, short_hash, slugify
from kbmail.workspace import Workspace

FILE = "review/questions.yaml"
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")


def load(ws: Workspace) -> list[dict]:
    return ws.load_yaml(FILE, []) or []


def save(ws: Workspace, qs: list[dict]) -> None:
    ws.save_yaml(FILE, qs)


def add_question(ws: Workspace, question: str, context: str = "", step: str = "manual") -> str:
    qs = load(ws)
    norm = question.strip().lower()
    for q in qs:
        if q.get("question", "").strip().lower() == norm and q.get("status") in ("open", "answered"):
            return q["id"]
    nxt = max([int(q["id"][1:]) for q in qs if str(q.get("id", "")).startswith("q")] or [0]) + 1
    qid = f"q{nxt:04d}"
    qs.append(
        {
            "id": qid,
            "question": question.strip(),
            "context": context,
            "step": step,
            "created": now_iso(),
            "status": "open",
            "answer": "",
        }
    )
    save(ws, qs)
    return qid


def interactive_answer(ws: Workspace, input_fn=input, out=print) -> int:
    qs = load(ws)
    n = 0
    open_qs = [q for q in qs if q.get("status") == "open"]
    out(f"{len(open_qs)} open question(s). Type an answer (URLs welcome), Enter = later, 'd' = dismiss, 'q' = quit.")
    for q in open_qs:
        out("-" * 70)
        out(f"{q['id']}: {q['question']}\n  ({q.get('context', '')})")
        a = input_fn("> ").strip()
        if a == "q":
            break
        if not a:
            continue
        if a == "d":
            q["status"] = "dismissed"
        else:
            q.update(answer=a, status="answered", answered=now_iso())
            n += 1
        save(ws, qs)
    return n


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:  # http://[not-an-address
        return ""


def _fetch(ws: Workspace, qid: str, url: str, allowed: list[str], log) -> Path | None:
    """Save a linked page into raw/web/; None (and a message) when that is not possible."""
    with convert_session(ws, log):
        text, err = url_to_markdown(url, lambda host: hosts.is_allowed(host, allowed))
    if err or not text.strip():
        log(
            f"  could not fetch {url}: {err or 'empty page'} - save the page (PDF/HTML) into raw/inbox/ "
            "and run `kbmail raw import`."
        )
        return None
    text, _ = redact(text, ws.cfg("privacy.extra_patterns", []))
    name = slugify(url.split("://", 1)[1], 300)
    if len(name) > 80:  # long links often differ only at the end
        name = f"{name[:70]}-{short_hash(url, 8)}"
    p = ws.path("raw/web", f"{name}.md")
    p.parent.mkdir(parents=True, exist_ok=True)
    front = {"source_url": url, "fetched": now_iso(), "question": qid}
    p.write_text(dump_frontmatter(front, text), encoding="utf-8", newline="\n")
    return p


def _fetch_waiting(ws: Workspace, qs: list[dict], allowed: list[str], log) -> int:
    """Fetch links of earlier answers whose host is on the list by now. Returns the number of pages saved."""
    pages = 0
    for q in qs:
        ready = [url for url in q.get("links_waiting") or [] if hosts.is_allowed(_host(url), allowed)]
        if ready:
            pages += sum(_fetch(ws, q["id"], url, allowed, log) is not None for url in ready)
            q["links_waiting"] = [url for url in q["links_waiting"] if url not in ready]
            save(ws, qs)
    return pages


def ingest(ws: Workspace, fetch: bool = True, log=print) -> dict:
    qs = load(ws)
    todo = [q for q in qs if q.get("status") in ("open", "answered") and str(q.get("answer") or "").strip()]
    allowed = hosts.allowed_hosts() if fetch else []
    pages = _fetch_waiting(ws, qs, allowed, log)
    if not todo:
        log("No answered questions to ingest." + (f" Fetched {pages} page(s) that were waiting." if pages else ""))
        _explain_waiting(qs if fetch else [], log)
        return {"answers": 0, "pages": pages}
    day = datetime.now().strftime("%Y-%m-%d")
    body = [
        f"# Answers from the user ({day})",
        "",
        "Authoritative context provided by the mailbox owner in answer to open questions.",
        "",
    ]
    for q in todo:
        body += [
            f"## {q['question']}",
            "",
            f"- question id: {q['id']}",
            f"- context: {q.get('context', '')}",
            "",
            str(q["answer"]).strip(),
            "",
        ]
        if fetch:
            for url in URL_RE.findall(str(q["answer"])):
                if not hosts.is_allowed(_host(url), allowed):
                    q.setdefault("links_waiting", []).append(url)
                    body.append(f"- link (not fetched, its host is not on the user's list): {url}")
                elif p := _fetch(ws, q["id"], url, allowed, log):
                    body.append(f"- linked page saved: [{url}]({'../web/' + p.name})")
                    pages += 1
                else:
                    body.append(f"- link (not fetched, needs manual save): {url}")
        body.append("")
        q.update(status="ingested", ingested=now_iso())
    p = ws.path("raw/notes", f"answers-{day}.md")
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        prev = p.read_text(encoding="utf-8").rstrip() + "\n\n"
        p.write_text(prev + "\n".join(body[3:]), encoding="utf-8", newline="\n")
    else:
        p.write_text("\n".join(body), encoding="utf-8", newline="\n")
    save(ws, qs)
    ws.record_run("questions_ingest", answers=len(todo), pages=pages)
    log(f"Ingested {len(todo)} answer(s) into {ws.rel(p)}; fetched {pages} page(s) into raw/web/.")
    _explain_waiting(qs if fetch else [], log)
    return {"answers": len(todo), "pages": pages}


def _explain_waiting(qs: list[dict], log) -> None:
    waiting = sorted({_host(url) or url for q in qs for url in q.get("links_waiting") or []})
    if waiting:
        log(
            f"Not fetched: links to {', '.join(waiting)}. Only the user decides which hosts kbmail may contact: if you "
            f"trust them, add them to {hosts.hosts_file()} (one per line) and run `kbmail questions ingest` again. "
            "Or save the pages (PDF/HTML) into raw/inbox/ and run `kbmail raw import`."
        )


def counts(ws: Workspace) -> dict:
    out: dict = {}
    for q in load(ws):
        out[q.get("status", "open")] = out.get(q.get("status", "open"), 0) + 1
    return out
