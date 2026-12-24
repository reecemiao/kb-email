"""Secrets stay out of raw/, out of the work files Copilot reads, and out of git, in the forms mail really has them."""

import shutil
from datetime import datetime, timedelta

import pytest
import yaml

from kbmail import areas, assist, gitops, kb, wiki
from kbmail.importers import import_eml
from kbmail.labels import load_labels, prepare_batches, save_labels, set_label
from kbmail.records import message_index
from kbmail.redact import redact, secret_lines
from kbmail.workspace import Workspace
from tests.conftest import make_eml

quiet = lambda *a, **k: None
PW = "Hunter2secret"


@pytest.mark.parametrize(
    "text",
    [
        # HTML mail converted to Markdown
        f"**Password:** {PW}",
        f"**Password**: {PW}",
        f"Password: **{PW}**",
        f"DB\\_PASSWORD={PW}",
        # configuration and code
        f'"password": "{PW}"',
        f"DB_PASSWORD={PW}",
        f"adminPassword: {PW}",
        f"spring.datasource.password={PW}",
        f'"apiKey": "{PW}{PW}"',
        f"ACCESS_TOKEN={PW}{PW}",
        f"AWS_SECRET_ACCESS_KEY={PW}{PW}",
        # prose
        f"The password is: {PW}",
        f"Password (temporary): {PW}",
        f"Password -> {PW}",
        f"passphrase: {PW}",
        # Chinese keyboards and clients
        f"Password\uff1a{PW}",
        f"密码: {PW}",
        f"登录password\uff1a{PW}",
        # tables: next to the label, under a column title, and as Outlook's plain text renders them
        f"| Password | {PW} |",
        f"| **Password:** | {PW} |\n| --- | --- |\n| Host | db1 |",
        f"| System | User | Password |\n| --- | --- | --- |\n| SAP | jdoe | {PW} |\n| CRM | jdoe | {PW} |",
        f"Password\t{PW}",
        f"Password:\n{PW}\nHost: db1",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0." + PW,
    ],
)
def test_secrets_are_found_in_the_forms_mail_has_them(text):
    out, n = redact(text)
    assert PW not in out and n >= 1, out
    assert redact(out) == (out, 0)  # text that is redacted already is not a secret
    assert secret_lines(text) and not secret_lines(out)


@pytest.mark.parametrize(
    "text",
    [
        "The password is required.",
        "password: [REDACTED]",
        "**Password:** [REDACTED]",
        "The password is [REDACTED].",
        "Password: ********",
        "I will send you the password:\n\nBest regards,\nKen",
        "Password:\n\n## Message m0123456789a\n\n- date: 2026-12-01",
        "Password:\n- at least 12 characters",
        "Password reset\nhttps://wiki.example.com/pw",
        "max_tokens: 4096",
        "| Password policy | 12 characters, rotated |",
        "| Token | Meaning |\n| --- | --- |\n| color-primary | the brand blue |",
        "| Field | Password | Notes |\n| --- | --- | --- |\n| length | see policy | ask Ken |",
    ],
)
def test_text_about_passwords_and_redacted_text_stay(text):
    assert redact(text) == (text, 0) and not secret_lines(text)


def _confirm_all(ws):
    labels = load_labels(ws)
    for rec in message_index(ws).all():
        set_label(labels, rec["id"], ["infra"], "confirmed", "user", 1.0, "test")
    save_labels(ws, labels)


def _raw_text(ws):
    return "\n".join(p.read_text(encoding="utf-8") for p in ws.path("raw/email").rglob("*.md"))


def _select_and_convert(ws, **kw):
    _confirm_all(ws)
    recs = message_index(ws).all()
    sel = {r["thread_id"]: {"decision": "select", "title": "", "messages": "all", "assessed_ids": []} for r in recs}
    for r in recs:
        sel[r["thread_id"]]["assessed_ids"].append(r["id"])
    ws.save_json(kb.SELECTION, sel)
    return kb.convert(ws, log=quiet, **kw)


@pytest.fixture
def credentials_mail(ws, tmp_path):
    d = tmp_path / "eml"
    d.mkdir()
    make_eml(
        d / "1.eml",
        subject="Staging access",
        frm="Dan <dan@contoso.com>",
        to=["taro@contoso.com"],
        date=datetime.now().astimezone() - timedelta(days=1),
        body=f"Could you test it? The password: {PW}\nTicket PRJ-SECRET-4711",
        html=f"<p>Could you test it?</p><p><b>User:</b> svc<br><b>Password:</b> {PW}</p><table><tr><th>System</th>"
        f"<th>Password</th></tr><tr><td>SAP</td><td>{PW}</td></tr></table><p>Ticket PRJ-SECRET-4711</p>",
    )
    make_eml(
        d / "2.eml",
        subject=f"Billing database, password: {PW}",
        frm="Taro <taro@contoso.com>",
        to=["dan@contoso.com"],
        date=datetime.now().astimezone() - timedelta(days=5),
        body=f"Hi Dan, please use the password: {PW} for PRJ-SECRET-4711. Could you confirm that it works?",
    )
    import_eml(ws, [str(d)], log=quiet)
    return ws


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_credentials_in_html_mail_never_reach_raw_and_git_check_agrees(credentials_mail):
    ws = credentials_mail
    assert _select_and_convert(ws)["converted"] == 2
    raw = _raw_text(ws)
    assert PW not in raw and "[REDACTED]" in raw and "| SAP |" in raw
    assert not any(PW.lower() in p.name for p in ws.path("raw/email").rglob("*.md"))  # named after the subject

    gitops.setup(ws, log=quiet)
    assert gitops.check(ws, log=quiet) == 0  # what kbmail redacted itself doesn't block the commit
    page = ws.path("wiki/systems/sap.md")
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(f"# SAP\n\n| User | Password |\n| --- | --- |\n| jdoe | {PW} |\n", encoding="utf-8")
    pem = "PRIVATE KEY-----"  # in two parts, or the detect-private-key hook of this repository finds it here
    ws.path("wiki/systems/key.md").write_text(f"# Key\n-----BEGIN {pem}\nMIIabc\n-----END {pem}\n", encoding="utf-8")
    out = []
    assert gitops.check(ws, log=out.append) == 1
    assert any("sap.md" in m and "line(s) 5" in m for m in out) and any("key.md" in m for m in out)


def _with_extra_pattern(ws):
    p = ws.path("kbmail.yaml")
    cfg = yaml.safe_load(p.read_text(encoding="utf-8"))
    cfg["privacy"] = {"extra_patterns": [r"PRJ-SECRET-\d+"]}
    p.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return Workspace(ws.root)


def test_every_work_file_for_copilot_is_redacted_with_the_users_patterns_too(credentials_mail):
    ws = _with_extra_pattern(credentials_mail)
    areas.discover(ws, log=quiet)
    prepare_batches(ws, log=quiet)
    assist.style_samples(ws, log=quiet)
    assist.triage(ws, log=quiet)
    _confirm_all(ws)
    kb.prepare_select(ws, log=quiet)
    files = {
        p.relative_to(ws.path("work")).as_posix(): p.read_text(encoding="utf-8") for p in ws.path("work").rglob("*.md")
    }
    assert {"areas/DISCOVER.md", "labeling/batch_001.md", "style/SAMPLES.md", "triage/TRIAGE.md"} <= files.keys()
    assert "kb_select/batch_001.md" in files
    for name, text in files.items():
        assert PW not in text and "PRJ-SECRET-4711" not in text, name
        assert "[REDACTED]" in text, name


def test_convert_force_applies_a_new_pattern_to_raw(credentials_mail):
    ws = credentials_mail
    _select_and_convert(ws)
    assert "PRJ-SECRET-4711" in _raw_text(ws)
    doc = ws.path("raw/docs/runbook.md")
    doc.write_text("---\nsource_file: 'Password: runbook.txt'\n---\n\nUse PRJ-SECRET-4711.\n", encoding="utf-8")
    wiki.write_queue(ws, log=quiet)
    wiki.mark(ws, [], all_queued=True, log=quiet)
    ws = _with_extra_pattern(ws)
    kb.convert(ws, force=True, log=quiet)
    assert "PRJ-SECRET-4711" not in _raw_text(ws)
    assert doc.read_text(encoding="utf-8") == "---\nsource_file: 'Password: runbook.txt'\n---\n\nUse [REDACTED].\n"
    # The snapshots are in git too, and what only got redacted is not work for Copilot.
    snapshots = [p.read_text(encoding="utf-8") for p in ws.path(wiki.SNAPDIR).iterdir()]
    assert len(snapshots) == 3 and "PRJ-SECRET-4711" not in str(snapshots)
    assert wiki.compute_queue(ws) == {"new": [], "changed": [], "deleted": []}
