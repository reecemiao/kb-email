"""The user's list of hosts: the directory server and the servers of network paths have to be on it (for links see
test_questions.py).

A stand-in for the optional ldap3 package keeps these tests from being skipped where it isn't installed."""

import argparse
import io
import json
import os
import sys
from types import SimpleNamespace

import pytest
import yaml

from kbmail import directory, hosts, kb, labels
from kbmail.cli import PATH_ARGS, build_parser, main
from kbmail.records import read_message
from kbmail.status import collect
from kbmail.workspace import DEFAULT_CONFIG, Workspace, WorkspaceError

SETTINGS = {"server": "ldap.corp.example", "search_base": "dc=corp", "auth": "simple", "user": "me", "enabled": True}


@pytest.fixture
def ldap(monkeypatch):
    """`ldap.opened`: the connections kbmail opened, as (host, arguments)."""
    fake = SimpleNamespace(NONE=None, SASL="sasl", KERBEROS="krb", NTLM="ntlm", SIMPLE="simple", opened=[])
    fake.core = SimpleNamespace(exceptions=SimpleNamespace(LDAPException=OSError))
    fake.Tls = lambda **kw: kw
    fake.Server = lambda host, **kw: SimpleNamespace(host=host)
    fake.Connection = lambda server, **kw: fake.opened.append((server.host, kw))
    monkeypatch.setitem(sys.modules, "ldap3", fake)
    monkeypatch.setenv(directory.PASSWORD_ENV, "secret")
    return fake


def test_host_list(allowed_hosts):
    assert hosts.allowed_hosts() == []
    allowed_hosts.write_text(
        "Wiki.Contoso.com  # ours\n*.docs.example\n\nhttps://no.example/x\n- evil.example\n*\n", encoding="utf-8"
    )
    allowed = hosts.allowed_hosts()
    assert allowed == ["wiki.contoso.com", "*.docs.example"]
    for host in ("wiki.contoso.com", "WIKI.contoso.com", "a.docs.example"):
        assert hosts.is_allowed(host, allowed), host
    for host in ("contoso.com", "evil-wiki.contoso.com", "wiki.contoso.com.evil.example", "docs.example", ""):
        assert not hosts.is_allowed(host, allowed), host


def test_a_list_that_cannot_be_read_is_named(ws, allowed_hosts, capsys):
    allowed_hosts.write_text("wiki.contoso.com # für uns", encoding="cp1252")
    assert main(["-w", str(ws.root), "questions", "ingest"]) == 2
    assert str(allowed_hosts) in capsys.readouterr().err


def test_the_login_goes_only_to_a_listed_server(ldap, allowed_hosts, monkeypatch):
    cfg = {**DEFAULT_CONFIG["directory"], **SETTINGS}
    monkeypatch.setattr("getpass.getpass", lambda *a: pytest.fail("asked for a password for an unknown server"))
    monkeypatch.delenv(directory.PASSWORD_ENV)
    with pytest.raises(directory.DirectoryError, match=r"ldap\.corp\.example is not on your list"):
        directory.connect(cfg)
    assert ldap.opened == []

    monkeypatch.setenv(directory.PASSWORD_ENV, "secret")
    allowed_hosts.write_text("*.corp.example\n", encoding="utf-8")
    directory.connect(cfg)
    ((host, kw),) = ldap.opened
    assert host == "ldap.corp.example" and kw["password"] == "secret"
    assert kw["auto_referrals"] is False  # ldap3's default would send the login on to any server it is referred to


def test_lookup_and_sync_say_which_server_to_list(ws, ldap, allowed_hosts, capsys):
    ws.path("config/directory.yaml").write_text(yaml.safe_dump(SETTINGS), encoding="utf-8")
    assert main(["-w", str(ws.root), "directory", "lookup", "confidential-mail-text@x.example"]) == 1
    err = capsys.readouterr().err
    assert "ldap.corp.example" in err and str(allowed_hosts) in err
    assert main(["-w", str(ws.root), "sync", "--no-export"]) == 1
    warning = collect(Workspace(ws.root))["next"][0]
    assert warning.startswith("WARNING") and "ldap.corp.example is not on your list" in warning
    assert ldap.opened == []


def test_entries_on_other_servers_are_reported_not_followed():
    result = {"result": 10, "referrals": ["ldap://dc2.asia.example:389/OU=People,dc=asia", "ldaps://dc3.eu.example/"]}
    conn = SimpleNamespace(search=lambda **kw: True, entries=[], result=result)
    d = directory.Directory(DEFAULT_CONFIG["directory"], conn)
    assert d.referral_note() == ""
    assert d._search("dc=asia", "(objectClass=*)", "BASE") is None
    assert "dc2.asia.example:389, dc3.eu.example" in d.referral_note()


# ---------------------------------------------------------------- network paths

UNLISTED = r"\\files.evil.example\share\confidential-mail-text.txt"


@pytest.mark.parametrize(
    "path, server",
    [
        # Each of these made Windows look for the server.
        (r"\\srv\share\x", "srv"),
        ("//Srv.Contoso.com/share/x", "srv.contoso.com"),
        (r"\/srv/share/x", "srv"),
        (r"\\srv@8080\share\x", "srv"),
        (r"\\srv@SSL\DavWWWRoot\x", "srv"),
        (r"\\?\UNC\srv\share\x", "srv"),
        (r"\\.\unc\srv\share\x", "srv"),
        ("//?/UNC/srv/share/x", "srv"),
        (r"\??\UNC\srv\share\x", "srv"),
        (r"\\?\GLOBALROOT\Device\Mup\srv\share\x", ""),
        (r"\\.\GLOBALROOT\??\UNC\srv\share\x", ""),
        (r"\\.\C:\..\UNC\srv\share\x", ""),
        (r"\\.\UNC\listed\share\..\..\srv\share\x", ""),
        # These stay on this computer.
        (r"C:\kb\raw\x", None),
        ("Z:/mapped/x", None),
        (r"C:\\srv\share\x", None),
        (r"\srv\share\x", None),
        ("raw/inbox/x", None),
        ("/home/taro/kb", None),
        (r"\\?\C:\a\very\long\path", None),
        (".", None),
    ],
)
def test_server_of_a_path(path, server):
    assert hosts.server_of(path) == server


@pytest.fixture
def opened(monkeypatch):
    """Network paths that something has tried to open. Works on any system: they are only compared, never contacted."""
    monkeypatch.setattr(hosts, "ON_WINDOWS", True)
    seen = []

    def watch(module, name):
        real = getattr(module, name)

        def call(path, *args, **kw):
            if isinstance(path, (str, os.PathLike)) and hosts.server_of(os.fspath(path)) is not None:
                seen.append(str(path))
                raise FileNotFoundError(path)
            return real(path, *args, **kw)

        monkeypatch.setattr(module, name, call)

    for module, name in ((os, "stat"), (os, "mkdir"), (os, "scandir"), (io, "open"), (os.path, "realpath")):
        watch(module, name)
    return seen


@pytest.mark.parametrize(
    "argv",
    [
        ["-w", UNLISTED, "status"],
        ["-w", UNLISTED, "sync", "--no-export"],
        ["init", UNLISTED],
        ["import-eml", "mail.eml", UNLISTED],
        ["teams", "import-text", UNLISTED],
        ["teams", "import-text", "--title", "Ops", UNLISTED],
        ["svg2mermaid", UNLISTED],
        ["svg2mermaid", "flow.svg", "-o", UNLISTED],
        ["draft-outlook", UNLISTED],
        ["directory", "init", "--config", UNLISTED],
        ["directory", "lookup", "--config", UNLISTED, "a@b.example"],
    ],
    ids=lambda argv: " ".join(a for a in argv if a != UNLISTED),
)
def test_no_command_opens_a_path_on_an_unlisted_server(ws, monkeypatch, allowed_hosts, opened, capsys, argv):
    monkeypatch.chdir(ws.root)
    assert main(argv) == 2
    err = capsys.readouterr().err
    assert "files.evil.example, which is not on your list" in err and str(allowed_hosts) in err
    assert opened == []


def test_a_listed_server_and_text_about_paths_are_fine(ws, monkeypatch, allowed_hosts, opened):
    monkeypatch.chdir(ws.root)
    for argv in (["mail", UNLISTED], ["wiki", "search", UNLISTED], ["questions", "add", UNLISTED]):
        assert main(argv) == 0  # words, not files
    allowed_hosts.write_text("FILE_SRV01\n*.contoso.com\n", encoding="utf-8")
    hosts.check_path(r"\\file_srv01\team\kb")
    hosts.check_path(r"\\nas.contoso.com@SSL\team\kb")
    with pytest.raises(WorkspaceError, match="device paths"):
        hosts.check_path(r"\\.\UNC\nas.contoso.com\team\..\..\files.evil.example\share")
    assert opened == []


def test_the_session_hook_does_not_look_for_a_workspace_on_an_unlisted_server(
    allowed_hosts, opened, monkeypatch, capsys
):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": UNLISTED})))
    assert main(["hook", "session-start"]) == 0
    assert "not on your list" in json.loads(capsys.readouterr().out)["additionalContext"] and opened == []


def test_the_certificate_file_of_the_directory_is_a_path_too(ldap, allowed_hosts, opened):
    allowed_hosts.write_text("ldap.corp.example", encoding="utf-8")
    ldap.Tls = lambda **kw: pytest.fail("opened the certificate file")
    with pytest.raises(WorkspaceError, match=r"files\.evil\.example"):
        directory.connect({**DEFAULT_CONFIG["directory"], **SETTINGS, "ca_certs_file": UNLISTED})


@pytest.mark.skipif(os.name != "nt", reason="only Windows paths lead to a server")
def test_paths_in_state_files_and_front_matter_are_checked(ws, allowed_hosts, opened, capsys):
    """Copilot can edit these files, and kbmail opens what they name."""
    batch = {"file": "work/labeling/batch_001.md", "result": UNLISTED, "ids": []}
    for state_file, state, command in (
        (labels.BATCHES, {"next": 2, "open": {"batch_001": batch}}, ["label", "import"]),
        (kb.SELECT_BATCHES, {"next": 2, "open": {"batch_001": batch}}, ["kb", "prepare"]),
        (kb.CONVERTED, {"t0123456789a": {"raw_target": UNLISTED, "signature": ""}}, ["status"]),
    ):
        ws.save_json(state_file, state)
        assert main(["-w", str(ws.root), *command]) == 2 and "files.evil.example" in capsys.readouterr().err
    for path in (UNLISTED, r"\\?\UNC\files.evil.example\share\x", r"\\.\C:\..\UNC\files.evil.example\share\x"):
        with pytest.raises(WorkspaceError):
            read_message(ws, {"path": path})
        with pytest.raises(WorkspaceError):
            ws.path("raw/email", path)
    assert opened == []
    assert ws.path("C:\\elsewhere\\x.md") and ws.path("raw", "x.md") == ws.root / "raw" / "x.md"


def test_every_text_argument_is_known_as_a_path_or_not():
    """A new argument that names a file belongs in cli.PATH_ARGS."""
    other = {"workspace", "folder", "id", "query", "area", "names", "note", "text", "context", "step", "page", "email"}
    other |= {"view", "title", "key", "queue", "ids"}
    commands = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices
    for name, parser in commands.items():
        for a in parser._actions:
            if a.nargs != 0 and a.type is None and a.choices is None:
                assert a.dest in PATH_ARGS or a.dest in other, f"{name}: {a.dest}"
