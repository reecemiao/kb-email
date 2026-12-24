"""Documents dropped into raw/inbox: imported once, and never at the cost of another document."""

from pathlib import Path

from kbmail import wiki

quiet = lambda *a, **k: None


def _drop(ws, name, text):
    ws.path("raw/inbox", name).write_text(text, encoding="utf-8")


def _transcript(said):
    return f"WEBVTT\n\n00:00:01.000 --> 00:00:04.000\n<v Dan>{said}</v>\n"


def _docs(ws):
    return {p.name: p.read_text(encoding="utf-8") for p in ws.path("raw/docs").glob("*.md")}


def _originals(ws):
    return sorted(p.read_text(encoding="utf-8") for p in ws.path(wiki.IMPORTED).iterdir())


def test_an_imported_document_is_not_imported_again(ws):
    _drop(ws, "spec.txt", "Retry budget is three attempts.")
    assert wiki.raw_import(ws, log=quiet) == 1
    wiki.write_queue(ws, log=quiet)
    wiki.mark(ws, [], all_queued=True, log=quiet)
    before = _docs(ws)
    assert wiki.raw_import(ws, log=quiet) == 0  # every `kbmail sync` runs this
    assert _docs(ws) == before
    assert wiki.compute_queue(ws) == {"new": [], "changed": [], "deleted": []}


def test_another_document_with_the_same_name_keeps_both(ws):
    for week in ("We chose vendor A.", "The budget is approved.", "Go-live moves to May."):
        _drop(ws, "Weekly sync.vtt", _transcript(week))
        assert wiki.raw_import(ws, log=quiet) == 1
    docs = _docs(ws)
    assert len(docs) == 3 and "weekly-sync.md" in docs
    assert {"We chose vendor A.", "The budget is approved.", "Go-live moves to May."} == {
        said for said in ("We chose vendor A.", "The budget is approved.", "Go-live moves to May.") if said in str(docs)
    }
    assert "We chose vendor A." in docs["weekly-sync.md"] and len(_originals(ws)) == 3


def test_a_new_version_replaces_the_document_and_the_wiki_gets_a_diff(ws):
    lines = [f"Rule {i}: keep it." for i in range(10)]
    _drop(ws, "Policy.md", "\n".join(lines))
    wiki.raw_import(ws, log=quiet)
    wiki.write_queue(ws, log=quiet)
    wiki.mark(ws, [], all_queued=True, log=quiet)
    out = []
    _drop(ws, "Policy.md", "\n".join([*lines[:9], "Rule 9: changed in March."]))
    assert wiki.raw_import(ws, log=out.append) == 1
    assert list(_docs(ws)) == ["policy.md"] and "a new version" in out[0]
    assert wiki.write_queue(ws, log=quiet) == {"new": 0, "changed": 1, "deleted": 0}
    assert "+Rule 9: changed in March." in ws.path(wiki.QUEUE).read_text(encoding="utf-8")
    assert len(_originals(ws)) == 2  # the first original is not overwritten either

    _drop(ws, "Policy.md", "\n".join([*lines[:9], "Rule 9: changed in March."]))  # dropped once more, unchanged
    before = _docs(ws)
    assert wiki.raw_import(ws, log=quiet) == 0 and _docs(ws) == before


def test_a_document_that_is_still_open_does_not_stop_the_others(ws, monkeypatch):
    move = Path.replace

    def locked(self, target):
        if self.name == "a.txt":
            raise PermissionError(13, "in use")
        return move(self, target)

    _drop(ws, "a.txt", "First document.")
    _drop(ws, "b.txt", "Second document.")
    _drop(ws, "~$a.txt", "lock file")
    monkeypatch.setattr(Path, "replace", locked)
    assert wiki.raw_import(ws, log=quiet) == 2
    assert wiki.raw_import(ws, log=quiet) == 0  # a.txt is still in the inbox, but known
    monkeypatch.undo()
    wiki.raw_import(ws, log=quiet)
    assert not ws.path("raw/inbox/a.txt").exists() and sorted(_docs(ws)) == ["a.md", "b.md"]
