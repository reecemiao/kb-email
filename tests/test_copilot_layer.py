"""The VS Code / Copilot customization files shipped in the workspace template are well-formed."""

import json
import re
import shlex
from pathlib import Path

import pytest

from kbmail import status
from kbmail.cli import build_parser, main
from kbmail.textutil import parse_frontmatter
from kbmail.workspace import init_workspace

REPO = Path(__file__).parents[1]


@pytest.fixture
def ws_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "ws"
    init_workspace(root)
    return root


def _skills(root: Path) -> dict[str, tuple[dict, str, Path]]:
    out = {}
    for p in sorted((root / ".github/skills").glob("*/SKILL.md")):
        meta, body = parse_frontmatter(p.read_text(encoding="utf-8"))
        out[p.parent.name] = (meta, body, p)
    return out


def test_skills_follow_the_agent_skills_spec(ws_root):
    skills = _skills(ws_root)
    assert {"kb-sync", "kb-label", "kb-draft", "kbmail-cli"} <= set(skills)
    assert not (ws_root / ".github/prompts").exists()
    for folder, (meta, body, path) in skills.items():
        assert meta["name"] == folder, path
        assert re.fullmatch(r"[a-z0-9-]{1,64}", meta["name"]), path
        assert 20 < len(meta["description"]) <= 1024, path
        assert "use " in meta["description"].lower(), f"{path}: description should say when to use it"
        assert "${input" not in body, f"{path}: ${{input:}} is a prompt-file feature"
        for link in re.findall(r"\]\((\.{1,2}/[^)]+)\)", body):
            assert (path.parent / link).resolve().exists(), f"{path}: broken link {link}"
    assert skills["kbmail-cli"][0]["user-invocable"] is False
    assert skills["kb-start"][0]["disable-model-invocation"] is True


def test_cli_skill_documents_every_command(ws_root):
    body = _skills(ws_root)["kbmail-cli"][1]
    commands = build_parser()._subparsers._group_actions[0].choices
    for name in commands:
        assert f"`kbmail {name}" in body, f"kbmail {name} missing from the kbmail-cli skill"


def test_agent_hook_and_instructions(ws_root):
    meta, _ = parse_frontmatter((ws_root / ".github/agents/kb-librarian.agent.md").read_text(encoding="utf-8"))
    assert meta["name"] == "KB Librarian"
    assert "execute" in meta["tools"] and "web" not in meta["tools"]
    assert all(h["agent"] == "KB Librarian" and h["prompt"].startswith("/kb-") for h in meta["handoffs"])
    assert (ws_root / "AGENTS.md").exists() and not (ws_root / ".github/copilot-instructions.md").exists()
    hook = json.loads((ws_root / ".github/hooks/kbmail.json").read_text(encoding="utf-8"))
    assert hook["version"] == 1 and hook["hooks"]["sessionStart"][0]["command"] == "kbmail hook session-start"
    for p in (ws_root / ".github/instructions").glob("*.instructions.md"):
        assert parse_frontmatter(p.read_text(encoding="utf-8"))[0]["applyTo"]


def _commands(text: str) -> list[list[str]]:
    """The kbmail commands in a text, as words for the parser: `kbmail export --days <n>` -> export --days 1."""
    found = (re.sub(r"<[^>]+>", "1", c) for c in re.findall(r"`kbmail ([^`]+)`", " ".join(text.split())))
    return [shlex.split(c) for c in found if not c.startswith(("...", "workspace ..."))]


def test_every_command_and_skill_that_is_named_exists(ws_root):
    skills, commands = set(_skills(ws_root)), build_parser()._subparsers._group_actions[0].choices
    files = [p for p in ws_root.rglob("*.md") if not p.is_relative_to(ws_root / "wiki")]
    files += [Path(status.__file__), *(REPO / "docs").glob("*.md"), REPO / "README.md"]
    for p in files:
        text = p.read_text(encoding="utf-8")
        named = set(re.findall(r"`/(kb-[a-z-]+)", text)) - {"kb-format"}  # the docs say what earlier versions did
        assert named <= skills, f"{p}: {named - skills}"
        if p.parent.name == "kbmail-cli" or p.is_relative_to(REPO / "docs") or p.name == "README.md":
            continue  # there, `a|b` and `[--option]` show the choices
        for words in _commands(text):
            assert words[0] in commands, f"{p}: kbmail {words[0]}"
            if len(words) > 1 and "{" not in " ".join(words):
                _, extra = build_parser().parse_known_args(words)  # exits when it can't be run like this
                assert not [x for x in extra if x.startswith("-")], f"{p}: kbmail {shlex.join(words)}"


# What a skill runs by itself, in this order: the user types `/kb-...`, never one of these.
RUNS = {
    "kb-sync": ["sync", "status"],
    "kb-start": ["export", "import-eml", "teams paste", "questions ingest", "raw import"],
    "kb-areas": ["areas discover", "areas import", "areas pick"],
    "kb-label": ["label prepare", "label import", "review export-csv", "review import-csv"],
    "kb-calibrate": ["calibrate prepare", "calibrate import"],
    "kb-select": ["kb prepare", "kb import", "kb convert", "kb add"],
    "kb-images": ["images import"],
    "kb-svg": ["images svg", "images import"],
    "kb-wiki-ingest": ["wiki queue", "wiki mark", "wiki lint"],
    "kb-wiki-lint": ["wiki lint"],
    "kb-people": ["people build", "people mark"],
    "kb-style": ["style"],
    "kb-suggest": ["triage"],
    "kb-draft": ["draft-outlook"],
}
ASKS_IN_THE_TERMINAL = {"review", "questions answer", "images describe"}  # Copilot can't run these


@pytest.mark.parametrize("skill", RUNS)
def test_a_skill_runs_the_commands_it_needs_by_itself(ws_root, skill):
    commands = iter(" ".join(c) + " " for c in _commands(_skills(ws_root)[skill][1]))
    for name in RUNS[skill]:
        assert any(c.startswith(f"{name} ") for c in commands), f"{name} is missing, or comes too early"


def test_only_the_main_conversation_runs_the_commands_of_a_batch(ws_root):
    for skill, step in (("kb-label", "label prepare"), ("kb-select", "kb prepare")):
        intro = _skills(ws_root)[skill][1].split("\n1. ")[0]
        assert "do only step 2 for that batch" in " ".join(intro.split()), skill
        assert f"\n1. Run `kbmail {step}`" in _skills(ws_root)[skill][1]


def test_agents_md_says_who_runs_the_commands(ws_root):
    text = (ws_root / "AGENTS.md").read_text(encoding="utf-8")
    section = " ".join(text.split("\n## Who runs the commands\n")[1].split("\n## ")[0].split())
    assert "`Copilot:` items" in section and "`User:` items" in section
    assert all(f"`kbmail {c}`" in section for c in ASKS_IN_THE_TERMINAL)
    agent = (ws_root / ".github/agents/kb-librarian.agent.md").read_text(encoding="utf-8")
    assert '"Who runs the commands" in AGENTS.md' in agent


def test_areas_are_chosen_with_the_question_tool(ws_root):
    # It has a different name in each harness, and an agent gets only the tools its file lists.
    meta, _ = parse_frontmatter((ws_root / ".github/agents/kb-librarian.agent.md").read_text(encoding="utf-8"))
    assert {"vscode/askQuestions", "ask_user"} <= set(meta["tools"])
    skills = {name: body for name, (_, body, _) in _skills(ws_root).items()}
    assert "`askQuestions`" in skills["kb-areas"] and "`ask_user`" in skills["kb-areas"]
    assert not [n for n, body in skills.items() if n != "kb-areas" and re.search("askQuestions|ask_user", body)]


def test_session_start_hook_outputs_context(ws_root, capsys, monkeypatch):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(ws_root), "source": "startup"})))
    assert main(["hook", "session-start"]) == 0
    raw = capsys.readouterr().out
    assert raw.isascii()  # survives any Windows console code page
    out = json.loads(raw)
    assert "Next actions" in out["additionalContext"] and "kbmail export" in out["additionalContext"]
    # Copilot harness / Copilot CLI read the top-level key, the Local harness hookSpecificOutput
    assert out["hookSpecificOutput"] == {"hookEventName": "SessionStart", "additionalContext": out["additionalContext"]}
    # outside a workspace it still returns valid JSON instead of failing the session
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(ws_root.parent)})))
    assert main(["hook", "session-start"]) == 0
    assert "status unavailable" in json.loads(capsys.readouterr().out)["additionalContext"]


def test_session_start_hook_does_not_wait_for_an_open_stdin(ws_root, capsys, monkeypatch):
    import threading

    class OpenStdin:  # a runtime that never closes the hook's stdin
        def isatty(self):
            return False

        def read(self):
            threading.Event().wait(30)
            return ""

    monkeypatch.setattr("sys.stdin", OpenStdin())
    monkeypatch.setattr("kbmail.cli.HOOK_STDIN_TIMEOUT", 0.1)
    monkeypatch.chdir(ws_root)
    assert main(["hook", "session-start"]) == 0
    assert "Next actions" in json.loads(capsys.readouterr().out)["additionalContext"]


def test_session_start_hook_with_a_non_utf8_code_page(tmp_path):
    # A real pipe, a workspace path the console code page can't represent (Windows: cp1252, cp936...).
    import os
    import subprocess
    import sys

    root = tmp_path / "邮件-kb"
    init_workspace(root)
    env = {**os.environ, "PYTHONIOENCODING": "latin-1", "PYTHONUTF8": "0"}
    env.pop("KBMAIL_WORKSPACE", None)
    res = subprocess.run(
        [sys.executable, "-m", "kbmail", "hook", "session-start"],
        input=json.dumps({"cwd": str(root)}, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
        cwd=tmp_path,
        env=env,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.isascii()
    assert f"kbmail workspace {root.resolve()}" in json.loads(res.stdout)["additionalContext"]


def test_agent_runs_status_when_the_hook_context_is_missing(ws_root):
    # The Copilot harness doesn't run repository sessionStart hooks yet: the agent must not rely on them.
    from kbmail.status import hook_context
    from kbmail.workspace import Workspace

    marker = "state at session start"
    assert marker in hook_context(Workspace(ws_root))
    for rel in ("AGENTS.md", ".github/agents/kb-librarian.agent.md"):
        text = " ".join((ws_root / rel).read_text(encoding="utf-8").split())
        assert marker in text and "run `kbmail status` before anything else" in text, rel


def test_upgrade_removes_old_prompt_files_but_keeps_user_ones(ws_root):
    prompts = ws_root / ".github/prompts"
    prompts.mkdir(parents=True)
    (prompts / "kb-label.prompt.md").write_text("---\nagent: agent\n---\nold", encoding="utf-8")
    (prompts / "my-own.prompt.md").write_text("---\n---\nmine", encoding="utf-8")
    (ws_root / ".github/copilot-instructions.md").write_text(
        "# Copilot instructions for this kbmail workspace\nold", encoding="utf-8"
    )
    init_workspace(ws_root, upgrade=True)
    assert not (prompts / "kb-label.prompt.md").exists() and (prompts / "my-own.prompt.md").exists()
    assert not (ws_root / ".github/copilot-instructions.md").exists()


def test_upgrade_removes_the_kb_format_skill(ws_root):
    d = ws_root / ".github/skills/kb-format"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text('---\nname: "kb-format"\ndescription: "old"\n---\nold', encoding="utf-8")
    (d / "summary-template.md").write_text("---\ntitle: <specific, searchable title; optional>\n---\n", "utf-8")
    init_workspace(ws_root, upgrade=True)
    assert not d.exists()
    assert "kb-format" not in _skills(ws_root)
