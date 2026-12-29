"""Batches of work for Copilot: a Markdown file it reads, and the *.result.jsonl it answers with.

Labeling and KB selection keep their batches in state/label_batches.json and state/kb_select_batches.json:

  { "next": 3, "open": { "batch_002": {"file": "...", "result": "...", "ids": ..., "rejected": 1766...} } }

A batch closes when every item in it has a valid answer. Until then it stays open, so Copilot can correct the lines
the import reported and import again; `rejected` is the time stamp of the result file that was not good enough. The
next `prepare` gives up on a batch nobody corrected and queues its open items again.
"""

from __future__ import annotations

import codecs
import shutil
from pathlib import Path

from kbmail.workspace import Workspace


def load(ws: Workspace, state_file: str) -> dict:
    return ws.load_json(state_file, {"next": 1, "open": {}})


def read_answer(path: Path) -> str:
    """The text of a file Copilot wrote, whichever encoding its shell used: UTF-8 with or without a byte order mark,
    or UTF-16 (`>` in Windows PowerShell). Raises ValueError for anything else."""
    data = path.read_bytes()
    utf16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    try:
        return data.decode("utf-16" if utf16 else "utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{path.name} is not UTF-8 text; write it again as UTF-8") from e


def _stamp(ws: Workspace, b: dict) -> int | None:
    p = ws.path(b["result"])
    return p.stat().st_mtime_ns if p.exists() else None


def answered(ws: Workspace, state: dict) -> list[str]:
    """Open batches with an answer to import: new, or corrected since the last import."""
    return [n for n, b in state["open"].items() if (t := _stamp(ws, b)) is not None and t != b.get("rejected")]


def rejected(ws: Workspace, state: dict) -> list[str]:
    """Open batches whose answer left items out or had bad lines, and nobody has corrected it yet."""
    return [n for n, b in state["open"].items() if b.get("rejected") and _stamp(ws, b) == b["rejected"]]


def reject(ws: Workspace, state_file: str, state: dict, name: str) -> None:
    state["open"][name]["rejected"] = _stamp(ws, state["open"][name])
    ws.save_json(state_file, state)


def close(ws: Workspace, state_file: str, state: dict, name: str) -> None:
    b = state["open"].pop(name)
    ws.save_json(state_file, state)  # before the files move: a crash in between leaves files behind, not a lost batch
    for f in (ws.path(b["file"]), ws.path(b["result"])):
        if f.exists():
            done = f.parent / "done"
            done.mkdir(exist_ok=True)
            try:
                shutil.move(str(f), done / f.name)
            except OSError:
                pass  # still open in an editor; nobody reads it again


def drop_unanswered(ws: Workspace, state_file: str) -> int:
    """Forget the open batches nobody has answered, because what they ask is out of date (a labeling batch carries the
    area list). The next `prepare` writes their items again."""
    state = load(ws, state_file)
    stale = [n for n, b in state["open"].items() if _stamp(ws, b) is None]
    for name in stale:
        ws.path(state["open"].pop(name)["file"]).unlink(missing_ok=True)
    if stale:
        ws.save_json(state_file, state)
    return len(stale)


def recycle(ws: Workspace, state_file: str, state: dict) -> int:
    """Close the batches that will not be answered any more, so that `prepare` queues their open items again."""
    lost = [n for n, b in state["open"].items() if not ws.path(b["file"]).exists() and _stamp(ws, b) is None]
    names = {*rejected(ws, state), *lost}
    for name in names:
        close(ws, state_file, state, name)
    return len(names)
