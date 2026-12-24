"""The `changed` column of the people digest: what /kb-people still has to look at."""

from datetime import datetime, timedelta

import pytest

from kbmail import people
from kbmail.cli import main
from kbmail.importers import import_eml
from tests.conftest import make_eml

quiet = lambda *a, **k: None


def _mail_from(ws, tmp_path, n, name):
    p = tmp_path / f"{n}.eml"
    make_eml(
        p,
        subject=f"Mail {n}",
        frm=f"{name.title()} <{name}@contoso.com>",
        to=["taro@contoso.com"],
        body="Hi.",
        date=datetime.now().astimezone() - timedelta(days=9 - n),
    )
    import_eml(ws, [str(p)], log=quiet)


@pytest.fixture
def three(ws, tmp_path):
    for n, name in enumerate(("sarah", "ken", "hanako")):
        _mail_from(ws, tmp_path, n, name)
    return ws


def _changed(ws):
    """The names marked in the digest's `changed` column."""
    rows = [ln.split(" | ") for ln in ws.path(people.DIGEST).read_text(encoding="utf-8").splitlines() if "<" in ln]
    return {r[0].strip("| ").split()[0] for r in rows if r[-2].strip() == "*"}


def test_changed_people_stay_marked_until_they_are_dealt_with(three, tmp_path):
    ws = three
    for _ in range(3):  # the scheduled sync, /kb-sync, and /kb-people, which starts with `kbmail people build`
        people.build(ws, log=quiet)
        assert _changed(ws) == {"Sarah", "Ken", "Hanako"}
    assert main(["-w", str(ws.root), "people", "mark", "Sarah@contoso.com", "ken@contoso.com"]) == 0
    assert _changed(ws) == {"Hanako"}
    _mail_from(ws, tmp_path, 7, "ken")
    people.build(ws, log=quiet)
    assert _changed(ws) == {"Hanako", "Ken"}
    assert main(["-w", str(ws.root), "people", "mark", "--all"]) == 0
    people.build(ws, log=quiet)
    assert _changed(ws) == set()


def test_mark_needs_people_and_knows_aliases(three, capsys):
    ws = three
    ws.path("config/people.yaml").write_text(
        "people:\n  sarah@contoso.com:\n    aliases: [s.tanaka@contoso.net]\n", encoding="utf-8"
    )
    people.build(ws, log=quiet)
    assert main(["-w", str(ws.root), "people", "mark"]) == 2
    assert main(["-w", str(ws.root), "people", "mark", "nobody@contoso.com"]) == 1
    assert "nobody@contoso.com" in capsys.readouterr().out
    assert main(["-w", str(ws.root), "people", "mark", "s.tanaka@contoso.net"]) == 0
    assert _changed(ws) == {"Ken", "Hanako"}
