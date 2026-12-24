"""Version a workspace with git / GitHub without leaking the mailbox.

`kbmail git setup`  - git init (if needed) and enable the workspace's .githooks/pre-commit. A repository
                      around the workspace is somebody else's: kbmail never changes its settings
`kbmail git check`  - refuse raw mail exports, tokens, .env, extracted images, huge files and
                      text that still contains secrets; `--staged` checks what is about to be
                      committed (used by the pre-commit hook), otherwise everything git would track.
`kbmail git eol`    - convert Windows line endings (CRLF) to LF in the text files git would track,
                      so `git add` stops warning "CRLF will be replaced by LF".

The .gitignore written by `kbmail init` already keeps these out; the check also catches files
added with `git add -f` and secrets that slipped into wiki/ or raw/ pages.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path, PurePosixPath

from kbmail.redact import secret_lines
from kbmail.workspace import Workspace

MAX_BYTES = 5_000_000
TEXT_EXT = {".md", ".json", ".jsonl", ".yaml", ".yml", ".txt", ".csv", ".mmd", ".html", ".htm", ".xml", ".svg", ".env"}
DENY: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^data/"), "raw mail/calendar/Teams export"),
    (re.compile(r"^work/"), "generated queue (re-created by `kbmail sync`)"),
    (re.compile(r"(^|/)\.env$"), "local environment file (may contain ids or secrets); put settings in kbmail.yaml"),
    (re.compile(r"^state/msal_cache\.bin$"), "Microsoft sign-in token cache"),
    (
        re.compile(r"^state/(index\.jsonl|calendar_index\.jsonl|export_state\.json|teams_state\.json|people\.json)$"),
        "tied to the local mail export",
    ),
    (re.compile(r"^raw/inbox/"), "original documents (their Markdown in raw/docs/ is tracked)"),
    (
        re.compile(r"^review/images/.+\.(png|jpe?g|gif|bmp|tiff?|webp|emf|wmf|svgz?)$", re.I),
        "image extracted from mail (its description and .mmd are tracked)",
    ),
]


class GitError(RuntimeError):
    pass


def _git(ws: Workspace, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    try:
        res = subprocess.run(["git", "-C", str(ws.root), *args], capture_output=True)
    except FileNotFoundError as e:
        raise GitError("git is not installed or not on PATH") from e
    if check and res.returncode != 0:
        raise GitError(res.stderr.decode("utf-8", "replace").strip() or f"git {' '.join(args)} failed")
    return res


def is_repo(ws: Workspace) -> bool:
    try:
        return _git(ws, "rev-parse", "--is-inside-work-tree", check=False).stdout.strip() == b"true"
    except GitError:
        return False


def _text(ws: Workspace, *args: str) -> str:
    """What a git command prints; "" when it fails."""
    return _git(ws, *args, check=False).stdout.decode("utf-8", "replace").strip()


def _repository_around(ws: Workspace, log) -> None:
    """The workspace is a folder in another repository: say so, and refuse when its files are versioned there."""
    top, folder = _text(ws, "rev-parse", "--show-toplevel"), _text(ws, "rev-parse", "--show-prefix")
    if _text(ws, "config", "--local", "core.hooksPath") == ".githooks" and not Path(top, ".githooks").exists():
        log(
            f"Note: the hooks of {top} are switched off, probably by `kbmail git setup` of an earlier version. "
            f'To switch them on again: git -C "{top}" config --unset core.hooksPath'
        )
    if _text(ws, "ls-files"):
        raise GitError(
            f"{ws.root} belongs to the git repository {top}, which has files of it under version control. kbmail "
            "doesn't change the settings of that repository.\n"
            f'To check its commits, call `kbmail -w "{ws.root}" git check --staged` in its pre-commit hook.\n'
            "To give the workspace a repository of its own, take it out of the other one first (in the workspace: "
            "`git rm -r --cached .`, then commit) and run this command again."
        )
    log(
        f"The workspace is in a folder of the git repository {top}. It gets a repository of its own. Add the line "
        f"/{folder} to the .gitignore there, or `git add` in that repository will stumble over it."
    )


def setup(ws: Workspace, log=print) -> None:
    found = is_repo(ws)
    if found and _text(ws, "rev-parse", "--show-prefix"):  # its top folder is above the workspace
        _repository_around(ws, log)
        found = False
    if not found:
        _git(ws, "init", "-b", "main")
        log(f"Initialized a git repository in {ws.root}")
    _git(ws, "config", "core.hooksPath", ".githooks")
    log("Enabled the kbmail pre-commit check (core.hooksPath = .githooks).")
    log(
        "\nNext steps:\n"
        "  1. Create a PRIVATE repository (ideally in your company's GitHub organization), e.g.\n"
        "       gh repo create <owner>/<name> --private      or on github.com: New repository -> Private\n"
        "  2. git remote add origin https://github.com/<owner>/<name>.git\n"
        "  3. kbmail git check                 # see what would be pushed, and any problems\n"
        '  4. git add -A && git commit -m "Knowledge base snapshot"\n'
        "  5. git push -u origin main\n"
        "Check your company's policy on storing mail-derived content on GitHub first."
    )


def _paths(ws: Workspace, staged: bool) -> list[str]:
    if staged:
        out = _git(ws, "diff", "--cached", "--name-only", "--relative", "--diff-filter=ACMR", "-z").stdout
    else:
        out = _git(ws, "ls-files", "-z", "--cached", "--others", "--exclude-standard").stdout
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def _content(ws: Workspace, path: str, staged: bool) -> bytes | None:
    if staged:
        res = _git(ws, "show", f":./{path}", check=False)
        return res.stdout if res.returncode == 0 else None
    p = ws.path(path)
    return p.read_bytes() if p.is_file() else None


def _crlf_text(data: bytes) -> bool:
    """A text file (UTF-8, no NUL bytes) with at least one CRLF line ending."""
    if b"\r\n" not in data or b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def crlf_files(ws: Workspace) -> list[str]:
    """Files git would track whose working copy still has CRLF line endings."""
    out = []
    for path in _paths(ws, staged=False):
        p = ws.path(path)
        if p.is_file() and p.stat().st_size <= MAX_BYTES and _crlf_text(p.read_bytes()):
            out.append(path)
    return out


def eol(ws: Workspace, log=print) -> int:
    """Rewrite CRLF as LF in every text file git would track; binary files are left alone."""
    if not is_repo(ws):
        log(f"{ws.root} is not a git repository. Run `kbmail git setup` first.")
        return 2
    paths = crlf_files(ws)
    for path in paths:
        p = ws.path(path)
        p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
    if not paths:
        log("kbmail git eol: every text file already uses LF line endings.")
        return 0
    log(f"kbmail git eol: converted {len(paths)} file(s) from CRLF to LF:")
    for path in paths[:20]:
        log(f"  - {path}")
    if len(paths) > 20:
        log(f"  ... and {len(paths) - 20} more")
    log("Next: `git add -A` (no more CRLF warnings); files already committed show up as modified only if")
    log("their committed copy had CRLF too. `git add --renormalize .` fixes those in the index.")
    return 0


def check(ws: Workspace, staged: bool = False, log=print) -> int:
    """Return 0 when everything is fine, 1 when something must not be committed."""
    if not is_repo(ws):
        log(f"{ws.root} is not a git repository. Run `kbmail git setup` first.")
        return 2
    paths = _paths(ws, staged)
    problems: list[str] = []
    for path in paths:
        reason = next((why for rx, why in DENY if rx.search(path)), None)
        if reason:
            problems.append(f"{path}: {reason}")
            continue
        data = _content(ws, path, staged)
        if data is None:
            continue
        if len(data) > MAX_BYTES:
            problems.append(
                f"{path}: {len(data) // 1_000_000} MB (over {MAX_BYTES // 1_000_000} MB; keep big files out)"
            )
            continue
        if PurePosixPath(path).suffix.lower() in TEXT_EXT:
            lines = secret_lines(data.decode("utf-8", "replace"))
            if lines:
                where = ", ".join(map(str, lines[:5])) + (" ..." if len(lines) > 5 else "")
                problems.append(f"{path}: looks like a password/token/key on line(s) {where}")
    scope = "staged file(s)" if staged else "file(s) git would track"
    if problems:
        log(f"kbmail git check: {len(problems)} problem(s) in {len(paths)} {scope}:")
        for p in problems:
            log(f"  - {p}")
        log(
            "Fix: unstage/remove the file (`git rm --cached <file>`), or edit the text "
            "(replace the secret). Bypass once only if you are sure: git commit --no-verify"
        )
        return 1
    log(f"kbmail git check: OK ({len(paths)} {scope}).")
    if not staged:
        crlf = crlf_files(ws)
        if crlf:
            log(
                f"Note: {len(crlf)} file(s) have Windows line endings (CRLF), so `git add` warns "
                '"CRLF will be replaced by LF". Harmless; `kbmail git eol` converts them.'
            )
    return 0
