"""LLM Wiki v2 support: delta ingest queue, lint (with confidence decay), hybrid search, graph.

The wiki itself (wiki/**.md) is written by Copilot following wiki/SCHEMA.md.
Python does the bookkeeping that LLMs are bad at:

* state/wiki_manifest.json  - sha256 of every raw/ file at the time it was ingested
* state/wiki_snapshots/     - copy of each ingested raw file, used to send Copilot
                              only a diff when a raw file changes
* work/wiki/QUEUE.md        - new / changed (with diff) / deleted raw files
* work/wiki/queues.json     - which version of each file the last queues listed, so that `mark` never
                              records a file that came in or changed after Copilot read its queue
* work/wiki/LINT.md         - structural problems + stale (decayed) pages
* state/wiki_graph.json     - typed graph built from front-matter relations + wikilinks
"""

from __future__ import annotations

import difflib
import json
import math
import re
from datetime import datetime
from itertools import count
from pathlib import Path

from kbmail.convert import file_to_markdown
from kbmail.convert import session as convert_session
from kbmail.redact import redact
from kbmail.textutil import (
    BM25,
    FRONTMATTER_RE,
    dump_frontmatter,
    now_iso,
    parse_dt,
    parse_frontmatter,
    sha256_bytes,
    short_hash,
    slugify,
)
from kbmail.workspace import Workspace, WorkspaceError, read_file

MANIFEST = "state/wiki_manifest.json"
SNAPDIR = "state/wiki_snapshots"
QUEUE = "work/wiki/QUEUE.md"
QUEUES = "work/wiki/queues.json"
KEEP_QUEUES = 20
LINT = "work/wiki/LINT.md"
GRAPH = "state/wiki_graph.json"
AUDIT = "state/wiki_audit.jsonl"
RAW_TEXT = {".md", ".txt"}
SPECIAL_PAGES = {"index.md", "log.md", "SCHEMA.md"}
REQUIRED = ("title", "type", "status", "confidence", "sources", "updated")
# [[target]], [[target#heading]], [[target|text]]. Inside a Markdown table the alias pipe must be
# escaped as [[target\|text]], so `\|` also ends the target.
LINK_RE = re.compile(r"\[\[((?:[^\]|#\\]|\\(?!\|))+)(?:#[^\]|]*?)?(?:\\?\|[^\]]*)?\]\]")


# ---------------------------------------------------------------- raw drop-zone import


IMPORTED = "raw/inbox/_imported"  # originals that are done


def _free_path(path: Path) -> Path:
    """`path`, or the same name with today's date (and a number) when it is taken."""
    today = datetime.now().strftime("%Y-%m-%d")
    dated = (f"{path.stem}-{today}{'' if n == 1 else f'-{n}'}{path.suffix}" for n in count(1))
    return path if not path.exists() else next(p for p in map(path.with_name, dated) if not p.exists())


def _doc_path(ws: Workspace, source: str, text: str) -> tuple[Path, bool]:
    """The raw/docs file for a document, and whether that file has exactly this text already.

    A new version of a document replaces the previous one, so the wiki gets a diff. Another document with the same
    name (next week's `Weekly sync.vtt`) gets a file of its own: when in doubt, both are kept."""
    docs, stem = ws.path("raw/docs"), slugify(Path(source).stem, 80)
    new = [ln.strip() for ln in text.splitlines() if ln.strip()]
    best, score = None, 0.8  # share of lines two versions of a document have in common at least
    for p in sorted(docs.glob(f"{stem}*.md")):
        meta, body = parse_frontmatter(p.read_text(encoding="utf-8", errors="replace"))
        if meta.get("source_file") != source:
            continue
        old = [ln.strip() for ln in body.splitlines() if ln.strip()]
        if old == new:
            return p, True
        ratio = difflib.SequenceMatcher(None, old, new, autojunk=False).quick_ratio()
        if ratio >= score:
            best, score = p, ratio
    return best or _free_path(docs / f"{stem}.md"), False


def raw_import(ws: Workspace, log=print) -> int:
    """Convert anything dropped in raw/inbox/ (pdf, docx, pptx, xlsx, html, ...) into raw/docs/*.md."""
    with convert_session(ws, log):
        return _raw_import(ws, log)


def _raw_import(ws: Workspace, log) -> int:
    inbox, done = ws.path("raw/inbox"), ws.path(IMPORTED)
    n = 0
    for f in sorted(inbox.rglob("*")) if inbox.exists() else []:
        if not f.is_file() or f.name.startswith((".", "~$")) or done in f.parents:
            continue
        try:
            if f.suffix.lower() in RAW_TEXT:
                text, err = f.read_text(encoding="utf-8", errors="replace"), None
            else:
                text, err = file_to_markdown(f)
        except OSError as e:
            text, err = "", e.strerror
        if err or not text.strip():
            log(f"  {f.name}: conversion failed ({err or 'empty'}) - left in raw/inbox")
            continue
        if ws.cfg("privacy.redact", True):
            text, _ = redact(text, ws.cfg("privacy.extra_patterns", []))
        out, known = _doc_path(ws, f.name, text)
        if known:
            log(f"  {f.name}: already imported as {ws.rel(out)}")
        else:
            replaced = " (a new version: the wiki queue shows what changed)" if out.exists() else ""
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(
                dump_frontmatter({"source_file": f.name, "imported": now_iso()}, text), encoding="utf-8", newline="\n"
            )
            n += 1
            log(f"  {f.name} -> {ws.rel(out)}{replaced}")
        done.mkdir(exist_ok=True)
        try:
            f.replace(_free_path(done / f.name))
        except OSError as e:  # still open in Word or a viewer: the next run knows the text and only moves the file
            log(f"  {f.name}: can't be moved out of raw/inbox yet ({e.strerror})")
    log(f"Imported {n} file(s) from raw/inbox.")
    return n


# ---------------------------------------------------------------- delta queue


def _content_hash(data: bytes) -> str:
    """sha256 that ignores CRLF/LF differences, so git checkouts on any OS agree with the manifest."""
    return sha256_bytes(data.replace(b"\r\n", b"\n"))


def _raw_files(ws: Workspace) -> dict[str, Path]:
    out = {}
    raw = ws.path("raw")
    for f in sorted(raw.rglob("*")) if raw.exists() else []:
        rel = ws.rel(f)
        if f.is_file() and f.suffix.lower() in RAW_TEXT and not rel.startswith("raw/inbox/"):
            out[rel] = f
    return out


def _snap(ws: Workspace, rel: str) -> Path:
    return ws.path(SNAPDIR, short_hash(rel, 16) + ".md")


def _manifest(ws: Workspace) -> dict:
    """Without the absolute paths that earlier versions recorded: they could only show up as deleted files."""
    return {rel: v for rel, v in ws.load_json(MANIFEST, {}).items() if rel.startswith("raw/")}


_MESSAGE_IDS_RE = re.compile(r"^message_ids:\n((?:- \S+\n?)+)", re.M)


def ingested_messages(ws: Workspace) -> set[str]:
    """Ids of the messages the wiki has: those in the ingested versions of the mail and chat files. A thread that got
    new messages since is in the queue again, and the new ones are not among them."""
    ids: set[str] = set()
    for rel in _manifest(ws):
        head = FRONTMATTER_RE.match(read_file(_snap(ws, rel)) or "")
        if head and (m := _MESSAGE_IDS_RE.search(head[1])):
            ids.update(line[2:] for line in m[1].splitlines())
    return ids


def compute_queue(ws: Workspace) -> dict[str, list[str]]:
    man = _manifest(ws)
    files = _raw_files(ws)
    new, changed = [], []
    for rel, f in files.items():
        data = f.read_bytes()
        if rel not in man:
            new.append(rel)
        elif man[rel]["sha256"] not in (_content_hash(data), sha256_bytes(data)):  # 2nd: manifests before 0.1.1
            changed.append(rel)
    deleted = [rel for rel in man if rel not in files]
    return {"new": new, "changed": changed, "deleted": deleted}


def _redact_file(ws: Workspace, p: Path) -> bool:
    """Redact the text of a file in place, not its front matter (a replaced value could break the YAML)."""
    try:
        text = p.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return False
    head = FRONTMATTER_RE.match(text)
    start = head.end() if head else 0
    body, n = redact(text[start:], ws.cfg("privacy.extra_patterns", []))
    if n:
        p.write_text(text[:start] + body, encoding="utf-8", newline="\n")
    return bool(n)


def redact_sources(ws: Workspace, log=print) -> int:
    """Apply the current redaction to everything already in raw/ and to the snapshots of it: documents, web pages and
    threads that are not converted again (`kbmail kb convert --force`). A file that differs from what the wiki has
    ingested only by a redaction is not queued again."""
    man = _manifest(ws)
    n = 0
    for rel, f in _raw_files(ws).items():
        n += _redact_file(ws, f)
        snap = _snap(ws, rel)
        if rel in man and snap.exists():
            _redact_file(ws, snap)
            now = _content_hash(f.read_bytes())
            if _content_hash(snap.read_bytes()) == now:
                man[rel]["sha256"] = now
    ws.save_json(MANIFEST, man)
    if n:
        log(f"Redacted {n} more file(s) in raw/ with the current patterns.")
    return n


def _citing_pages(ws: Workspace, rel: str) -> list[str]:
    out = []
    for p in ws.path("wiki").rglob("*.md"):
        if rel in p.read_text(encoding="utf-8", errors="replace"):
            out.append(ws.rel(p))
    return out


def _record_queue(ws: Workspace, q: dict[str, list[str]]) -> str:
    """Keep what a queue lists, with the hash of each file (None: deleted), and return the queue's id."""
    files = {rel: _content_hash(ws.path(rel).read_bytes()) for rel in q["new"] + q["changed"]}
    files |= dict.fromkeys(q["deleted"])
    qid = short_hash(json.dumps(files, sort_keys=True), 6)
    queues = ws.load_json(QUEUES, {})
    queues.pop(qid, None)
    queues[qid] = {"written": now_iso(), "files": files}
    ws.save_json(QUEUES, dict(list(queues.items())[-KEEP_QUEUES:]))
    return qid


def write_queue(ws: Workspace, max_diff_lines: int = 250, log=print) -> dict:
    q = compute_queue(ws)
    qid = _record_queue(ws, q)
    lines = [
        f"# Wiki ingest queue {qid} ({now_iso()})",
        "",
        f"Process with `/kb-wiki-ingest`. After each file is fully integrated, run `kbmail wiki mark --queue {qid} "
        f"<path>`, or `kbmail wiki mark --queue {qid} --all` when everything below is done. A file that comes in or "
        "changes in the meantime stays queued.",
        "",
        f"## New raw files ({len(q['new'])})",
        "",
    ]
    for rel in q["new"]:
        size = ws.path(rel).stat().st_size
        lines.append(f"- `{rel}` ({size // 1024 + 1} KB)")
    lines += ["", f"## Changed raw files ({len(q['changed'])}) - integrate only the diff", ""]
    for rel in q["changed"]:
        snap = _snap(ws, rel)
        old = snap.read_text(encoding="utf-8").splitlines() if snap.exists() else []
        new = ws.path(rel).read_text(encoding="utf-8").splitlines()
        diff = list(difflib.unified_diff(old, new, "ingested", "current", lineterm="", n=1))
        lines += [
            f"### `{rel}`",
            f"Pages citing it: {', '.join(_citing_pages(ws, rel)) or 'none'}",
            "",
            "```diff",
            *diff[:max_diff_lines],
            *(["... (diff truncated; read the file)"] if len(diff) > max_diff_lines else []),
            "```",
            "",
        ]
    lines += ["", f"## Deleted raw files ({len(q['deleted'])}) - mark dependent claims stale or remove the source", ""]
    for rel in q["deleted"]:
        lines.append(f"- `{rel}` cited by: {', '.join(_citing_pages(ws, rel)) or 'none'}")
    p = ws.path(QUEUE)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    counts = {k: len(v) for k, v in q.items()}
    log(f"Wiki queue {qid}: {counts} -> {QUEUE}")
    return counts


def mark(ws: Workspace, paths: list[str], all_queued: bool = False, queue: str | None = None, log=print) -> list[str]:
    """Record raw files as ingested: the ones in `paths`, or with `all_queued` everything a queue lists.

    `queue` is the id of the queue the caller worked through (`all_queued` without one: the last queue written). A file
    then only counts if it still is what that queue listed. Returns the files that were not marked."""
    man, files = _manifest(ws), _raw_files(ws)
    listed = None
    if queue or all_queued:
        queues = ws.load_json(QUEUES, {})
        queue = queue or next(reversed(queues), "")
        if queue not in queues:
            raise WorkspaceError(f"There is no wiki queue {queue!r} (any more). Run `kbmail wiki queue` for a new one.")
        listed = queues[queue]["files"]
    # As the manifest has them, however they were typed: with backslashes, absolute, with a leading ./
    names = listed if all_queued else dict.fromkeys(ws.rel(ws.path(p.replace("\\", "/"))) for p in paths)
    n, before, unknown, later = 0, 0, [], []
    audit = ws.path(AUDIT)
    audit.parent.mkdir(parents=True, exist_ok=True)
    with audit.open("a", encoding="utf-8", newline="\n") as log_f:
        for rel in names:
            data = files[rel].read_bytes() if rel in files else None
            now = None if data is None else _content_hash(data)
            if man.get(rel, {}).get("sha256") == now:  # as ingested before, or deleted and forgotten
                before += data is not None
                unknown += [rel] if data is None and rel not in (listed or {}) else []
                continue
            if listed is not None and (rel not in listed or listed[rel] != now):
                later.append(rel)
                continue
            if data is None:
                op = "forget"
                del man[rel]
            else:
                op = "update" if rel in man else "ingest"
                man[rel] = {"sha256": now, "ingested_at": now_iso()}
                _snap(ws, rel).parent.mkdir(parents=True, exist_ok=True)
                _snap(ws, rel).write_bytes(data)
            log_f.write(json.dumps({"at": now_iso(), "op": op, "raw": rel}) + "\n")
            n += 1
    ws.save_json(MANIFEST, man)
    current = {_snap(ws, rel) for rel in man}
    for snap in ws.path(SNAPDIR).glob("*.md"):
        if snap not in current:
            try:
                snap.unlink()
            except OSError:
                pass  # open in another program: next time
    ws.record_run("wiki_mark", files=n)
    log(f"Marked {n} raw file(s) as ingested" + (f"; {before} already were." if before else "."))
    if later:
        log(f"Not marked, because they came in or changed after queue {queue} was written: {', '.join(later)}")
    if unknown:
        log(f"Not marked, because there is no such file in raw/: {', '.join(unknown)}")
    if all_queued and (waiting := sum(map(len, compute_queue(ws).values()))):
        log(f"{waiting} raw file(s) are still waiting: `kbmail wiki queue`.")
    return later + unknown


# ---------------------------------------------------------------- pages / graph


def load_pages(ws: Workspace) -> dict[str, dict]:
    """{'people/sarah-tanaka': {'meta':..., 'body':..., 'path':...}} keyed by path under wiki/ without .md."""
    out = {}
    root = ws.path("wiki")
    for p in sorted(root.rglob("*.md")) if root.exists() else []:
        key = p.relative_to(root).with_suffix("").as_posix()
        meta, body = parse_frontmatter(p.read_text(encoding="utf-8", errors="replace"))
        out[key] = {"meta": meta, "body": body, "path": ws.rel(p)}
    return out


def _resolver(pages: dict[str, dict]):
    by_key = {k.lower(): k for k in pages}
    by_stem: dict[str, str] = {}
    for k, pg in pages.items():
        by_stem.setdefault(k.split("/")[-1].lower(), k)
        for alias in [pg["meta"].get("title"), *(pg["meta"].get("aliases") or [])]:
            if alias:
                by_stem.setdefault(str(alias).lower(), k)

    def resolve(target: str) -> str | None:
        t = target.strip().removesuffix(".md").lstrip("/").removeprefix("wiki/").lower()
        return by_key.get(t) or by_stem.get(t) or by_stem.get(t.split("/")[-1])

    return resolve


def build_graph(ws: Workspace, pages: dict | None = None, save: bool = True) -> dict:
    pages = pages or load_pages(ws)
    resolve = _resolver(pages)
    edges = []
    for k, pg in pages.items():
        for target in LINK_RE.findall(pg["body"]):
            t = resolve(target)
            if t and t != k:
                edges.append({"from": k, "to": t, "type": "links_to"})
        for rel in pg["meta"].get("relations") or []:
            if not isinstance(rel, dict) or not rel.get("target"):
                continue
            t = resolve(str(rel["target"]).strip("[]"))
            edges.append(
                {
                    "from": k,
                    "to": t or str(rel["target"]),
                    "type": rel.get("type", "related_to"),
                    "confidence": rel.get("confidence"),
                    "resolved": bool(t),
                }
            )
    nodes = {k: {"title": pg["meta"].get("title", k), "type": pg["meta"].get("type", "")} for k, pg in pages.items()}
    graph = {"built": now_iso(), "nodes": nodes, "edges": edges}
    if save:
        ws.save_json(GRAPH, graph)
    return graph


def neighbors(graph: dict, node: str, depth: int = 1) -> dict[str, int]:
    adj: dict[str, set] = {}
    for e in graph["edges"]:
        adj.setdefault(e["from"], set()).add(e["to"])
        adj.setdefault(e["to"], set()).add(e["from"])
    seen = {node: 0}
    frontier = [node]
    for d in range(1, depth + 1):
        nxt = []
        for n in frontier:
            for m in adj.get(n, ()):
                if m not in seen:
                    seen[m] = d
                    nxt.append(m)
        frontier = nxt
    return seen


def graph_mermaid(graph: dict, center: str, depth: int = 1) -> str:
    keep = neighbors(graph, center, depth)
    ids = {k: f"n{i}" for i, k in enumerate(keep)}
    lines = ["graph LR"]
    for k, nid in ids.items():
        title = graph["nodes"].get(k, {}).get("title", k).replace('"', "'")
        lines.append(f'  {nid}["{title}"]')
    for e in graph["edges"]:
        if e["from"] in ids and e["to"] in ids and e["type"] != "links_to":
            lines.append(f"  {ids[e['from']]} -- {e['type']} --> {ids[e['to']]}")
    for e in graph["edges"]:
        if e["from"] in ids and e["to"] in ids and e["type"] == "links_to":
            lines.append(f"  {ids[e['from']]} -.-> {ids[e['to']]}")
    return "\n".join(dict.fromkeys(lines))


# ---------------------------------------------------------------- lifecycle


def effective_confidence(ws: Workspace, meta: dict, today: datetime | None = None) -> float | None:
    try:
        conf = float(meta.get("confidence"))
    except (TypeError, ValueError):
        return None
    when = parse_dt(str(meta.get("last_confirmed") or meta.get("updated") or ""))
    if not when:
        return conf
    today = today or datetime.now().astimezone()
    half = ws.cfg("wiki.half_life_days", {}).get(str(meta.get("decay", "normal")), 180)
    age = max((today - when).days, 0)
    return round(conf * math.pow(0.5, age / half), 3)


def lint(ws: Workspace, log=print) -> dict:
    pages = load_pages(ws)
    resolve = _resolver(pages)
    graph = build_graph(ws, pages)
    inbound: dict[str, int] = dict.fromkeys(pages, 0)
    for e in graph["edges"]:
        if e["to"] in inbound and e["from"] != e["to"]:
            inbound[e["to"]] += 1
    index_text = ws.path("wiki/index.md").read_text(encoding="utf-8") if ws.path("wiki/index.md").exists() else ""
    stale_below = ws.cfg("wiki.stale_below", 0.35)
    issues: dict[str, list[str]] = {
        k: []
        for k in ("frontmatter", "broken_links", "missing_sources", "orphans", "not_in_index", "stale", "supersession")
    }
    for k, pg in pages.items():
        name = k.split("/")[-1] + ".md"
        if name in SPECIAL_PAGES or k.startswith("_"):
            continue
        meta = pg["meta"]
        missing = [f for f in REQUIRED if f not in meta]
        if missing:
            issues["frontmatter"].append(f"{pg['path']}: missing {', '.join(missing)}")
        for target in LINK_RE.findall(pg["body"]):
            if not resolve(target):
                issues["broken_links"].append(f"{pg['path']}: [[{target}]]")
        for e in graph["edges"]:
            if e["from"] == k and e["type"] != "links_to" and not e.get("resolved", True):
                issues["broken_links"].append(f"{pg['path']}: relation {e['type']} -> {e['to']}")
        for src in meta.get("sources") or []:
            s = str(src).split("#")[0].strip()
            if s.startswith("raw/") and not ws.path(s).exists():
                issues["missing_sources"].append(f"{pg['path']}: {s}")
        if inbound.get(k, 0) == 0 and k not in index_text:
            issues["orphans"].append(pg["path"])
        elif k not in index_text:
            issues["not_in_index"].append(pg["path"])
        eff = effective_confidence(ws, meta)
        if meta.get("status", "active") == "active" and eff is not None and eff < stale_below:
            issues["stale"].append(
                f"{pg['path']}: effective confidence {eff} (stored {meta.get('confidence')}, "
                f"last_confirmed {meta.get('last_confirmed') or meta.get('updated')})"
            )
        if meta.get("status") == "superseded" and not meta.get("superseded_by"):
            issues["supersession"].append(f"{pg['path']}: superseded but no superseded_by")
    lines = [f"# Wiki lint ({now_iso()})", "", f"{len(pages)} page(s). Fix with `/kb-wiki-lint`.", ""]
    for kind, items in issues.items():
        lines += [f"## {kind} ({len(items)})", "", *[f"- {i}" for i in items[:300]], ""]
    p = ws.path(LINT)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    counts = {k: len(v) for k, v in issues.items()}
    ws.record_run("wiki_lint", **counts)
    log(f"Lint: {counts} -> {LINT}")
    return counts


# ---------------------------------------------------------------- search


def search(ws: Workspace, query: str, limit: int = 10, include_raw: bool = False, expand: bool = True) -> list[dict]:
    """Hybrid search: BM25 over pages + graph expansion, fused with reciprocal rank fusion."""
    pages = load_pages(ws)
    docs = {}
    for k, pg in pages.items():
        if k.split("/")[-1] + ".md" in SPECIAL_PAGES:
            continue
        m = pg["meta"]
        title = " ".join([str(m.get("title", "")), *map(str, m.get("aliases") or [])])
        docs[k] = f"{title} {title} {title} {pg['body']}"
    if include_raw:
        for rel, f in _raw_files(ws).items():
            docs["@" + rel] = f.read_text(encoding="utf-8", errors="replace")
    bm = BM25(docs).search(query, limit=50)
    rankings = [[k for k, _ in bm]]
    if expand and bm:
        graph = build_graph(ws, pages, save=False)
        gscore: dict[str, float] = {}
        for k, s in bm[:5]:
            for n, d in neighbors(graph, k, 1).items():
                if d > 0:
                    gscore[n] = gscore.get(n, 0) + s / (d + 1)
        rankings.append([k for k, _ in sorted(gscore.items(), key=lambda kv: -kv[1])])
    fused: dict[str, float] = {}
    for weight, r in zip((1.0, 0.5), rankings, strict=False):  # graph neighbours count half as much as direct hits
        for rank, k in enumerate(r):
            fused[k] = fused.get(k, 0) + weight / (60 + rank)
    results = []
    for k, s in fused.items():
        if k.startswith("@"):
            results.append({"key": k, "path": k[1:], "title": k[1:], "score": s, "kind": "raw"})
            continue
        pg = pages.get(k)
        if not pg:
            continue
        eff = effective_confidence(ws, pg["meta"])
        adj = s * (0.7 + 0.3 * eff) if eff is not None else s
        if pg["meta"].get("status") == "superseded":
            adj *= 0.5
        results.append(
            {
                "key": k,
                "path": pg["path"],
                "title": pg["meta"].get("title", k),
                "score": adj,
                "kind": pg["meta"].get("type", ""),
                "confidence": eff,
            }
        )
    results.sort(key=lambda r: -r["score"])
    return results[:limit]


def status(ws: Workspace) -> dict:
    q = compute_queue(ws)
    return {
        "pages": len(load_pages(ws)),
        "queue_new": len(q["new"]),
        "queue_changed": len(q["changed"]),
        "queue_deleted": len(q["deleted"]),
        "raw_ingested": len(_manifest(ws)),
    }
