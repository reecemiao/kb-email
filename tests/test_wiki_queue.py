"""`kbmail wiki mark` records only what was in the queue somebody worked through."""

import pytest

from kbmail import wiki
from kbmail.cli import main

quiet = lambda *a, **k: None


def _raw(ws, name, text):
    p = ws.path("raw/docs", f"{name}.md")
    p.write_text(text, encoding="utf-8")
    return p


def _queue(ws):
    """Write the queue; returns the id that QUEUE.md tells Copilot to use."""
    wiki.write_queue(ws, log=quiet)
    text = ws.path(wiki.QUEUE).read_text(encoding="utf-8")
    return text.split("wiki mark --queue ")[1].split()[0]


def _mark(ws, *args):
    return main(["-w", str(ws.root), "wiki", "mark", *map(str, args)])


def _waiting(ws):
    return {k: [rel.removeprefix("raw/docs/") for rel in v] for k, v in wiki.compute_queue(ws).items() if v}


def test_what_arrives_while_copilot_works_stays_queued(ws, capsys):
    _raw(ws, "a", "A")
    _raw(ws, "b", "B")
    queue = _queue(ws)
    _raw(ws, "b", "B, with one more message")
    _raw(ws, "late", "converted by the scheduled sync")
    assert _queue(ws) != queue  # the sync writes a new queue, too
    assert _mark(ws, "--queue", queue, "--all") == 1
    out = capsys.readouterr().out
    assert "raw/docs/b.md" in out and "2 raw file(s) are still waiting" in out
    assert _waiting(ws) == {"new": ["b.md", "late.md"]}
    assert _mark(ws, "--queue", queue, "raw/docs/b.md") == 1  # the same for a single file
    assert _waiting(ws) == {"new": ["b.md", "late.md"]}

    assert _mark(ws, "--queue", _queue(ws), "--all") == 0
    assert _waiting(ws) == {}


def test_marking_file_by_file_and_then_all(ws, capsys):
    gone = _raw(ws, "gone", "old")
    assert _mark(ws, "--queue", _queue(ws), "--all") == 0
    gone.unlink()
    _raw(ws, "a", "A")
    _raw(ws, "b", "B")
    queue = _queue(ws)
    assert _mark(ws, "--queue", queue, "raw/docs/a.md") == 0
    assert _waiting(ws) == {"new": ["b.md"], "deleted": ["gone.md"]}
    for _ in range(2):  # the second time there is nothing left to do
        assert _mark(ws, "--queue", queue, "--all") == 0
        assert _waiting(ws) == {}
    ops = [line.split('"op": ')[1] for line in ws.path(wiki.AUDIT).read_text(encoding="utf-8").splitlines()]
    assert [o.split('"')[1] for o in ops] == ["ingest", "ingest", "ingest", "forget"]


def test_all_needs_the_queue(ws, capsys):
    _raw(ws, "a", "A")
    _queue(ws)
    assert _mark(ws, "--all") == 2 and "--queue <id>" in capsys.readouterr().err
    assert _mark(ws) == 2
    assert _mark(ws, "--queue", "nosuch", "--all") == 2 and "kbmail wiki queue" in capsys.readouterr().err
    assert _waiting(ws) == {"new": ["a.md"]}


@pytest.mark.parametrize("typed", ["{abs}", "raw/docs/a.md", "./raw/docs/a.md", ".\\raw\\docs\\a.md"])
def test_a_path_can_be_typed_in_any_form(ws, typed):
    p = _raw(ws, "a", "A")
    assert _mark(ws, typed.format(abs=p)) == 0
    assert _waiting(ws) == {} and list(ws.load_json(wiki.MANIFEST)) == ["raw/docs/a.md"]


def test_a_path_that_is_no_raw_file_is_reported(ws, capsys):
    ws.path("raw/docs/scan.png").write_bytes(b"png")
    assert _mark(ws, "raw/docs/typo.md", "raw/docs/scan.png", "wiki/index.md", ws.root.parent / "x.md") == 1
    out = capsys.readouterr().out
    assert "Marked 0" in out and "raw/docs/typo.md, raw/docs/scan.png, wiki/index.md" in out
    assert _waiting(ws) == {}


def test_absolute_paths_recorded_by_earlier_versions_are_dropped(ws):
    p = _raw(ws, "a", "A")
    ws.save_json(wiki.MANIFEST, {p.as_posix(): {"sha256": "x", "ingested_at": "2026-12-01T09:00:00+00:00"}})
    snapshot = ws.path(wiki.SNAPDIR, "0123456789abcdef.md")
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text("A", encoding="utf-8")
    assert _waiting(ws) == {"new": ["a.md"]}  # it was "deleted" as well, for ever
    assert _mark(ws, "raw/docs/a.md") == 0
    assert list(ws.load_json(wiki.MANIFEST)) == ["raw/docs/a.md"] and not snapshot.exists()
