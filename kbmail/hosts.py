"""Hosts kbmail may contact: ~/.kbmail/allowed_hosts.txt, a list only the user edits.

Copilot can edit every file in the workspace and usually runs `kbmail` without asking. It could put a link into
review/questions.yaml, another server into config/directory.yaml, or `\\\\server\\share` where a command expects a file,
and a mail that talks it into that could send mail text or the user's login to any server. So kbmail asks this list
first. It is outside the workspace, where an agent needs the user's approval to write, and that is why it is not a
setting in kbmail.yaml.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from kbmail.batches import read_answer
from kbmail.workspace import WorkspaceError

ON_WINDOWS = os.name == "nt"
_HOST_RE = re.compile(r"(\*\.)?[a-z0-9_]([a-z0-9._$-]*[a-z0-9_$])?")  # Windows server names may have _ and $
_DEVICE_RE = re.compile(r"\\(?:\\[?.]|\?\?)\\")  # \\?\ and \\.\ and \??\


def hosts_file() -> Path:
    return Path.home() / ".kbmail" / "allowed_hosts.txt"


def allowed_hosts() -> list[str]:
    """One host per line, `*.contoso.com` for all hosts of a domain, `#` for comments."""
    p = hosts_file()
    try:
        lines = read_answer(p).splitlines() if p.is_file() else []
    except ValueError as e:
        raise WorkspaceError(f"{p} is not UTF-8 text; save it again as UTF-8") from e
    hosts = (ln.split("#")[0].strip().lower() for ln in lines)
    return [h for h in hosts if _HOST_RE.fullmatch(h)]


def is_allowed(host: str, allowed: list[str]) -> bool:
    host = host.lower()
    return any(host == h or (h.startswith("*.") and host.endswith(h[1:])) for h in allowed)


def server_of(path: str) -> str | None:
    r"""The server a Windows path leads to. None: a local path (also on a mapped drive). "": it could be any server.

    Besides `\\server\share` these reach one: `//server/share`, `\\server@8080\share` (WebDAV), `\\?\UNC\server\share`,
    and more device paths. In those, `..` can lead from a drive or a listed server to any other one, as in
    `\\.\C:\..\UNC\server\share`, so of all others only the plain `\\?\C:\...` is taken as local."""
    p = path.replace("/", "\\")
    if device := _DEVICE_RE.match(p):
        rest = p[device.end() :]
        if ".." in rest:
            return ""
        if path.startswith("\\\\?\\") and re.match(r"[A-Za-z]:\\", rest):
            return None
        if rest[:4].upper() != "UNC\\":
            return ""
        p = "\\\\" + rest[4:]
    if not p.startswith("\\\\"):
        return None
    return p.lstrip("\\").split("\\")[0].split("@")[0].lower()


def check_path(path: str | Path) -> None:
    """Refuse a network path unless its server is on the list. Windows contacts the server as soon as anything looks at
    the path, and may offer it the user's login."""
    server = server_of(str(path)) if ON_WINDOWS else None
    if server is None or is_allowed(server, allowed_hosts()):
        return
    if not server:
        raise WorkspaceError(f"{path}: kbmail opens ordinary paths only, not Windows device paths.")
    raise WorkspaceError(
        f"{path} is on the server {server}, which is not on your list of hosts kbmail may contact. If you trust it, "
        f"add a line with its name to {hosts_file()}"
    )
