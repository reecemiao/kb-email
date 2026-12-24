"""Settings precedence: CLI > environment > kbmail.yaml > defaults. .env files are not read."""

import os

import pytest
import yaml

from kbmail.cli import main
from kbmail.workspace import (
    DEFAULT_CONFIG,
    Workspace,
    WorkspaceError,
    _leaf_paths,
    init_workspace,
)


@pytest.fixture
def root(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("KBMAIL_"):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)  # keep a stray .env in the repo's cwd out of the tests
    r = tmp_path / "ws"
    init_workspace(r)
    (r / "kbmail.yaml").write_text(yaml.safe_dump({"outlook": {"days": 10}, "triage": {"days": 5}}), encoding="utf-8")
    return r


def test_precedence_yaml_environment_cli(root, monkeypatch):
    ws = Workspace(root)
    assert ws.cfg("outlook.days") == 10 and ws.config_sources["outlook.days"] == "kbmail.yaml"
    assert ws.config_sources["labeling.batch_size"] == "default"
    monkeypatch.setenv("KBMAIL_OUTLOOK__DAYS", "30")
    ws = Workspace(root)
    assert ws.cfg("outlook.days") == 30 and ws.config_sources["outlook.days"] == "environment"
    assert ws.cfg("triage.days") == 5  # untouched keys keep their own source
    # an explicit CLI value beats everything
    assert ws.opt(3, "outlook.days") == 3 and ws.opt(None, "outlook.days") == 30


def test_dotenv_files_are_not_read_but_warned_about(root, monkeypatch):
    (root / ".env").write_text("# old\nKBMAIL_OUTLOOK__DAYS=20\nexport KBMAIL_TRIAGE__DAYS=7\n", encoding="utf-8")
    (root.parent / ".env").write_text("# KBMAIL_OUTLOOK__DAYS=25\n", encoding="utf-8")  # commented: silent
    ws = Workspace(root)
    assert ws.cfg("outlook.days") == 10 and ws.cfg("triage.days") == 5
    assert ws.config_sources["outlook.days"] == "kbmail.yaml"
    [w] = [w for w in ws.config_warnings if ".env" in w]
    assert "no longer read" in w and "KBMAIL_OUTLOOK__DAYS" in w and "KBMAIL_TRIAGE__DAYS" in w


def test_types_are_taken_from_defaults(root, monkeypatch):
    env = {
        "KBMAIL_OUTLOOK__INCLUDE_SUBFOLDERS": "yes",
        "KBMAIL_OUTLOOK__FOLDERS": "inbox, sent, Inbox/Projects",
        "KBMAIL_ME__EMAILS": "[a@x.com, b@x.com]",
        "KBMAIL_REVIEW__ACCEPT_ABOVE": "0.9",
        "KBMAIL_WIKI__STALE_BELOW": "0.5",
        "KBMAIL_WIKI__HALF_LIFE_DAYS__FAST": "10",
        "KBMAIL_AREAS": "payments,infra",
        "KBMAIL_ME__NAME": "Taro Yamada",
        "KBMAIL_LABELING__LIMIT": "",  # empty = not set
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    ws = Workspace(root)
    assert ws.cfg("outlook.include_subfolders") is True
    assert ws.cfg("outlook.folders") == ["inbox", "sent", "Inbox/Projects"]
    assert ws.cfg("me.emails") == ["a@x.com", "b@x.com"] and ws.me_emails == {"a@x.com", "b@x.com"}
    assert ws.cfg("review.accept_above") == 0.9 and ws.cfg("wiki.stale_below") == 0.5
    assert ws.cfg("wiki.half_life_days") == {"fast": 10, "normal": 180, "slow": 730}
    assert ws.area_names == ["payments", "infra"]
    assert ws.cfg("me.name") == "Taro Yamada"
    assert ws.cfg("labeling.limit") is None


def test_unknown_and_invalid_values(root, monkeypatch):
    monkeypatch.setenv("KBMAIL_OUTLOOK__DAYZ", "3")
    ws = Workspace(root)
    ws.config  # noqa: B018
    assert any("KBMAIL_OUTLOOK__DAYZ" in w for w in ws.config_warnings)
    monkeypatch.setenv("KBMAIL_COPILOT__VISION", "maybe")
    with pytest.raises(WorkspaceError, match="KBMAIL_COPILOT__VISION"):
        Workspace(root).config  # noqa: B018


def test_workspace_location_from_environment(root, tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    (elsewhere / ".env").write_text(f"KBMAIL_WORKSPACE={root}\n", encoding="utf-8")
    with pytest.raises(WorkspaceError, match=r"KBMAIL_WORKSPACE in a \.env file is no longer read"):
        Workspace.find()
    monkeypatch.setenv("KBMAIL_WORKSPACE", str(root))
    assert Workspace.find().root == root.resolve()


def test_every_setting_has_an_env_name_in_config_show(root, capsys):
    assert main(["-w", str(root), "config", "show"]) == 0
    out = capsys.readouterr().out
    for path in _leaf_paths(DEFAULT_CONFIG):
        assert "KBMAIL_" + "__".join(p.upper() for p in path) + "]" in out, path


def test_init_writes_no_env_files_and_upgrade_removes_generated_ones(root, capsys, monkeypatch):
    assert not (root / ".env.example").exists() and not (root / ".env").exists()
    template = "# kbmail settings. Copy to .env (or set real environment variables) and uncomment what you need.\n"
    (root / ".env.example").write_text(template + "# KBMAIL_OUTLOOK__DAYS=30\n", encoding="utf-8")
    (root / ".env").write_text(template + "# KBMAIL_OUTLOOK__DAYS=30\n", encoding="utf-8")
    written = init_workspace(root, upgrade=True)
    assert "removed .env.example" in written and "removed .env" in written
    assert not (root / ".env.example").exists() and not (root / ".env").exists()
    # a .env the user edited is kept (kbmail warns about it instead)
    (root / ".env").write_text(template + "KBMAIL_OUTLOOK__DAYS=60\n", encoding="utf-8")
    init_workspace(root, upgrade=True)
    assert (root / ".env").exists()
    monkeypatch.setenv("KBMAIL_MAIL__SEARCH_LIMIT", "3")
    assert main(["-w", str(root), "config", "show", "mail"]) == 0
    captured = capsys.readouterr()
    assert "mail.search_limit = 3" in captured.out and "environment; KBMAIL_MAIL__SEARCH_LIMIT" in captured.out
    assert "no longer read" in captured.err


# ---------------------------------------------------------------- mistakes in kbmail.yaml


def _load(root, text, name="kbmail.yaml"):
    (root / name).write_text(text, encoding="utf-8")
    ws = Workspace(root)
    ws.config  # noqa: B018
    return ws


@pytest.mark.parametrize(
    "emails", ["A@x.com, b@x.com", "[A@x.com, b@x.com]", "['A@x.com; b@x.com']", "\n    - A@x.com\n    - b@x.com"]
)
def test_addresses_can_be_written_with_or_without_brackets(root, emails):
    assert _load(root, f"me:\n  emails: {emails}\n").me_emails == {"a@x.com", "b@x.com"}


def test_a_list_setting_with_one_value(root):
    ws = _load(root, "outlook:\n  folders: Inbox/Projects\nprivacy:\n  extra_patterns: 'PRJ-\\d{4,6}'\nareas: infra\n")
    assert ws.cfg("outlook.folders") == ["Inbox/Projects"] and ws.area_names == ["infra"]
    assert ws.cfg("privacy.extra_patterns") == [r"PRJ-\d{4,6}"]  # the comma belongs to the pattern
    ws = _load(root, "areas:\n  - name: payments\n    keywords: invoice, sepa\n")
    assert ws.areas == [{"name": "payments", "description": "", "keywords": ["invoice", "sepa"]}]


def test_misspelled_settings_are_named(root, capsys):
    text = "labelling:\n  batch_size: 5\noutlook:\n  include_subfolder: true\nareas:\n  - {name: a, keyword: [x]}\n"
    (warning,) = _load(root, text).config_warnings
    assert "labelling (did you mean labeling?)" in warning and "kbmail.yaml" in warning
    assert "outlook.include_subfolder (did you mean include_subfolders?)" in warning
    assert "areas.a.keyword (did you mean keywords?)" in warning
    assert main(["-w", str(root), "label", "counts"]) == 0
    assert capsys.readouterr().err.count("labelling") == 1
    (warning,) = _load(root, "sync:\n  teams: true\nrules:\n  a: 1\n").config_warnings  # from earlier versions
    assert "sync.teams, rules;" in warning


def test_own_names_are_not_misspelled(root):
    (root / "kbmail.yaml").write_text("wiki:\n  half_life_days: {permanent: 9999}\n", encoding="utf-8")
    fields = (
        "fields: {name: cn, badge: [x-badge], office: }\nrelations: {boss: {id: x-boss}}\nviews: {card: {A: '{cn}'}}\n"
    )
    ws = _load(root, fields + "serach_base: x\n", "config/directory.yaml")
    assert ws.config_warnings == [
        "ignoring unknown setting(s) in directory.yaml: directory.serach_base (did you mean search_base?); "
        "see `kbmail config show` for valid names"
    ]
    d = ws.config["directory"]
    assert d["fields"]["name"] == ["cn"] and d["fields"]["badge"] == ["x-badge"] and d["fields"]["office"] is None
    assert d["fields"]["title"] == ["title"] and d["relations"]["boss"] == {"id": ["x-boss"]}
    assert ws.cfg("wiki.half_life_days")["permanent"] == 9999 and ws.cfg("wiki.half_life_days")["fast"] == 30


def test_the_templates_have_no_unknown_settings(root):
    example = (root / "config/directory.example.yaml").read_text(encoding="utf-8")
    assert _load(root, example, "config/directory.yaml").config_warnings == []
    init_workspace(root.parent / "new")
    ws = Workspace(root.parent / "new")
    assert ws.config and ws.config_warnings == []


def test_empty_settings_are_not_set(root):
    ws = _load(root, "outlook:\n  # days: 60\nlabeling:\n  limit:\n  batch_size:\nareas:\n")
    assert ws.cfg("outlook.days") == 30 and ws.cfg("labeling.batch_size") == 40 and ws.areas == []
    assert ws.config_sources["labeling.batch_size"] == "default"


@pytest.mark.parametrize(
    "text, problem",
    [
        ("me:\n  emails: [a@x.com\nareas: [a]\n", "line 3"),
        ("outlook:\n  days: soon\n", "`outlook.days`='soon'"),
        ("outlook:\n  days: yes\n", "`outlook.days` must be a number"),
        ("copilot:\n  vision: 5\n", "`copilot.vision` must be true or false"),
        ("outlook: 30\n", "below `outlook`"),
        ("me:\n  name: [a, b]\n", "`me.name` must be a single value"),
        ("areas:\n  payments: x\n", "`areas` must be a list"),
        ("areas:\n  - description: x\n", "area 1 has no `name`"),
        ("just text\n", "name: value"),
    ],
)
def test_a_setting_that_cannot_be_used_is_an_error_with_its_name(root, capsys, text, problem):
    (root / "kbmail.yaml").write_text(text, encoding="utf-8")
    assert main(["-w", str(root), "areas", "list"]) == 2
    err = capsys.readouterr().err
    assert "kbmail.yaml" in err and problem in err and "Traceback" not in err


def test_a_settings_file_in_another_encoding_is_named(root, capsys):
    (root / "kbmail.yaml").write_text("me:\n  name: 张伟\n", encoding="gbk")
    assert main(["-w", str(root), "status"]) == 2
    assert "kbmail.yaml is not UTF-8 text" in capsys.readouterr().err
