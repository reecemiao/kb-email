"""Workspace layout, configuration and small persistent-state helpers.

A *workspace* is the folder you open in VS Code. It holds your private data
(exported mail, state, knowledge base) and the Copilot prompt files. The tool
code itself lives in the kbmail package, so the workspace can be its own
private git repository.

Configuration precedence (highest first):
  1. command-line flags
  2. environment variables   KBMAIL_<SECTION>__<KEY>=value
  3. kbmail.yaml
  4. DEFAULT_CONFIG below
Every CLI option that is not a one-off action (ids, paths, --force) has a
config key, so every default can be set in kbmail.yaml.
"""

from __future__ import annotations

import copy
import difflib
import json
import os
import re
import time
from datetime import date
from pathlib import Path

import yaml

from kbmail.textutil import now_iso

CONFIG_NAME = "kbmail.yaml"
OTHERS = "others"
ENV_PREFIX = "KBMAIL_"
ENV_WORKSPACE = "KBMAIL_WORKSPACE"
# Environment variables that are not settings (secrets, file locations).
ENV_SECRETS = {"KBMAIL_DIRECTORY_PASSWORD", "KBMAIL_DIRECTORY_CONFIG"}
# Company-specific directory settings live in their own (git-ignored) file, merged into `directory`.
DIRECTORY_FILE = "config/directory.yaml"
# Older versions read KBMAIL_* settings from this file; it is no longer read (see stale_env_files).
ENV_FILE = ".env"

DEFAULT_CONFIG: dict = {
    "me": {"name": "", "emails": []},
    "areas": [],
    "outlook": {
        "days": 30,
        "folders": ["inbox", "sent"],
        "include_subfolders": False,
        "extra_folders": [],
        "all_folders": False,
        "calendar": True,
        "calendar_future_days": 14,
        "save_html": True,
        "save_attachments": True,
        "attachment_max_mb": 25,
        "overlap_hours": 24,
        "max_body_chars": 60000,
        "skip_meeting_responses": True,
        "strip_join_info": True,
        "boilerplate_lines": [
            "(?i)(internal|public|confidential|restricted|highly restricted)",
        ],
        "tag": False,
        "category_ingested": "KB",
        "category_selected": "KB queued",
    },
    "labeling": {
        "batch_size": 40,
        "limit": None,
        "preview_chars": 1000,
        "inherit_thread": True,
        "discover_threads": 150,
        "discover_preview_chars": 200,
    },
    "cleanup": {"boilerplate": True, "extra_patterns": []},
    "review": {"source": "proposed", "order": "confidence", "accept_above": None},
    "calibration": {"after_corrections": 10, "min_correction_rate": 0.1},
    "kb": {"include_auto_labels": True, "message_chars": 6000, "select_batch_threads": 8},
    "copilot": {"vision": False},
    "images": {"min_bytes": 6000},
    "convert": {"sniff_content": False},
    "privacy": {"redact": True, "extra_patterns": []},
    "questions": {"fetch_links": True},
    "people": {"top_n": 80},
    "triage": {"days": 14, "follow_up_after_days": 3},
    "mail": {"search_limit": 15},
    "style": {"samples": 40},
    "teams": {"day_first": None},
    "sync": {"export": True, "skip_export_within_hours": 0, "warn_after_days": 2},
    "wiki": {
        "half_life_days": {"fast": 30, "normal": 180, "slow": 730},
        "stale_below": 0.35,
        "search_limit": 10,
        "search_raw": False,
        "graph_depth": 1,
    },
    "directory": {
        "enabled": False,
        "server": "",
        "port": 636,
        "use_ssl": True,
        "validate_cert": True,
        "ca_certs_file": "",
        "auth": "ntlm",
        "user": "",
        "search_base": "",
        "scope": "subtree",
        "email_filter": "(|(mail={email})(proxyAddresses=smtp:{email}))",
        "id_filter": "(|(employeeID={id})(cn={id}))",
        "fields": {
            "name": ["displayName"],
            "email": ["mail"],
            "title": ["title"],
            "department": ["department"],
            "company": ["company"],
            "office": ["physicalDeliveryOfficeName"],
            "country": ["co"],
            "employee_id": ["employeeID"],
            "employee_type": ["employeeType"],
        },
        "relations": {
            "manager": {"dn": ["manager"], "id": [], "name": []},
            "assistant": {"dn": ["assistant"], "id": [], "name": []},
        },
        "digest_fields": ["title", "department", "company", "office", "country"],
        "attributes": [],
        "view": "",
        "views": {},
        "computed": {},
        "chain_depth": 3,
        "cache_days": 30,
        "max_lookups": 300,
        "connect_timeout": 10,
        "receive_timeout": 30,
    },
}

# One-line help per key.
CONFIG_HELP: dict[str, str] = {
    "me.name": "your display name (used in drafts)",
    "me.emails": "all your SMTP addresses, comma-separated",
    "areas": "area names (comma-separated) or a YAML list of {name, description, keywords}",
    "outlook.days": "first export window in days; later runs are deltas (export --days)",
    "outlook.folders": "folders to export: inbox, sent, or paths like Inbox/Projects (export --folder)",
    "outlook.include_subfolders": "also export subfolders (export --include-subfolders)",
    "outlook.extra_folders": "additional folders, e.g. archives",
    "outlook.all_folders": "every mail folder of the default store, subfolders included (export --all-folders)",
    "outlook.calendar": "export the calendar too (export --[no-]calendar)",
    "outlook.calendar_future_days": "calendar look-ahead in days",
    "outlook.save_html": "keep HTML bodies (tables, inline images) for KB conversion",
    "outlook.save_attachments": "save attachments",
    "outlook.attachment_max_mb": "skip attachments larger than this",
    "outlook.overlap_hours": "delta export re-reads this much before the last watermark",
    "outlook.max_body_chars": "truncate longer plain-text bodies",
    "outlook.skip_meeting_responses": "don't export meeting responses (accept/decline/tentative) and cancellations "
    "that have no comment",
    "outlook.strip_join_info": "remove Teams/Zoom/Webex join blocks (links, meeting ids, passcodes, dial-ins) from "
    "mail and calendar text, and meeting links from calendar locations, at export (body.html keeps the original)",
    "outlook.boilerplate_lines": "regexes for whole lines that are not a comment (e.g. classification labels)",
    "outlook.tag": "show in Outlook which mail is in the knowledge base: `kbmail sync` and `kbmail kb add` set the two "
    "categories below (`kbmail kb tag` does it once)",
    "outlook.category_ingested": "category for mail that is in the wiki (empty = none)",
    "outlook.category_selected": "category for mail that is selected and not in the wiki yet (empty = none)",
    "labeling.batch_size": "messages per Copilot labeling batch (label prepare --batch-size)",
    "labeling.limit": "max messages to queue per `label prepare` (empty = all) (--limit)",
    "labeling.preview_chars": "preview per message in labeling batches (own text, then quoted mail not exported)",
    "labeling.inherit_thread": "a reply in a mail thread whose confirmed labels all agree gets them without Copilot",
    "labeling.discover_threads": "threads in the digest Copilot proposes areas from (areas discover --threads)",
    "labeling.discover_preview_chars": "preview per thread in that digest",
    "cleanup.boilerplate": "drop signatures, disclaimers, external-sender banners and meeting-join blocks "
    "before Copilot and raw/ see the text",
    "cleanup.extra_patterns": "extra regexes; a paragraph matching one is dropped as boilerplate (YAML list)",
    "review.source": "proposed | auto | all (review --source)",
    "review.order": "confidence | date (review --order)",
    "review.accept_above": "bulk-confirm proposals with confidence >= X first (review --accept-above)",
    "calibration.after_corrections": "area calibration is due after this many corrected Copilot labels...",
    "calibration.min_correction_rate": "...if they are at least this share of the reviewed Copilot labels",
    "kb.include_auto_labels": "mail labeled like its thread (not reviewed itself) can feed the KB",
    "kb.message_chars": "max characters per message in KB selection batches (lower it if they get too large)",
    "kb.select_batch_threads": "threads per KB selection batch (kb prepare --batch-threads)",
    "copilot.vision": "true if Copilot may look at images",
    "images.min_bytes": "ignore smaller images (logos, signature icons)",
    "convert.sniff_content": "let markitdown detect file types from content (magika/onnxruntime); off because "
    "it can crash on Windows where security software loads an old msvcp140.dll",
    "privacy.redact": "strip passwords/tokens/keys before raw/ and wiki/",
    "privacy.extra_patterns": "extra regexes to redact (YAML list)",
    "questions.fetch_links": "fetch URLs found in answers into raw/web (questions ingest --[no-]fetch); only from "
    "hosts listed in ~/.kbmail/allowed_hosts.txt",
    "people.top_n": "contacts listed in the people digest",
    "triage.days": "look-back window for triage (triage --days)",
    "triage.follow_up_after_days": "flag my unanswered questions after N days",
    "mail.search_limit": "results for `kbmail mail` (-n)",
    "style.samples": "sent messages collected by `kbmail style` (-n)",
    "teams.day_first": "true if your Teams writes 5 November as 05/11, false for 11/05; only needed when a copied chat "
    "has no date that shows it (empty = guess, and say so)",
    "sync.export": "export from Outlook during `kbmail sync` (--[no-]export)",
    "sync.skip_export_within_hours": "skip the export when the last one finished less than this many hours ago "
    "(--skip-export-within; 0 = always export)",
    "sync.warn_after_days": "status warns when the last successful mail export is older than this (0 = never)",
    "wiki.half_life_days.fast": "confidence half-life for decay: fast",
    "wiki.half_life_days.normal": "confidence half-life for decay: normal",
    "wiki.half_life_days.slow": "confidence half-life for decay: slow",
    "wiki.stale_below": "lint flags pages whose effective confidence is below this",
    "wiki.search_limit": "results for `kbmail wiki search` (-n)",
    "wiki.search_raw": "include raw/ sources in wiki search (--[no-]raw)",
    "wiki.graph_depth": "neighbourhood depth for `kbmail wiki graph` (--depth)",
    "directory.enabled": "look people up in the corporate directory (LDAP/AD) during `kbmail sync`",
    "directory.server": "directory host name, e.g. ldap.example.com (LDAPS); it must also be listed in "
    "~/.kbmail/allowed_hosts.txt",
    "directory.port": "636 for LDAPS, 3269 for an AD global catalog over SSL",
    "directory.use_ssl": "connect with TLS (LDAPS)",
    "directory.validate_cert": "verify the server certificate",
    "directory.ca_certs_file": "PEM truststore with your company's CA certificates",
    "directory.auth": "ntlm (DOMAIN\\user + password) | kerberos (Windows sign-in, no password) | simple | anonymous",
    "directory.user": "ntlm/simple user (empty = %USERDOMAIN%\\%USERNAME%); the password is prompted for, "
    "or read from the KBMAIL_DIRECTORY_PASSWORD environment variable",
    "directory.search_base": "where people live, e.g. OU=People,DC=example,DC=com",
    "directory.scope": "subtree | level (one level below search_base) | base",
    "directory.email_filter": "LDAP filter to find a person by e-mail ({email} is escaped)",
    "directory.id_filter": "LDAP filter to find a person by id, for id-based relations ({id} is escaped)",
    "directory.digest_fields": "directory fields shown in the people digest (keep phone numbers out of the wiki)",
    "directory.attributes": "extra LDAP attributes to request (views request what they use automatically)",
    "directory.view": "default view for `kbmail directory lookup` (empty = the plain record)",
    "directory.views": "named output layouts (see config/directory.example.yaml)",
    "directory.computed": "named helper values used by views as {=name}",
    "directory.chain_depth": "how many manager levels above you to resolve",
    "directory.cache_days": "re-fetch a person after this many days",
    "directory.max_lookups": "max directory lookups per run",
    "directory.connect_timeout": "seconds",
    "directory.receive_timeout": "seconds",
}


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class WorkspaceError(RuntimeError):
    pass


_WAITS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.5, 2.0)  # seconds


def _patiently(path: Path, done: str, fn):
    """Read or replace a file that another program may have open at this moment: a virus scanner, a backup client, a
    second kbmail command. Windows refuses then, nearly always for a fraction of a second."""
    for wait in (*_WAITS, None):
        try:
            return fn()
        except PermissionError as e:
            if wait is None:
                raise WorkspaceError(
                    f"{path} can't be {done} ({e.strerror}): another program has it open, or it is protected. "
                    "Close it there and run the command again."
                ) from e
            time.sleep(wait)


def read_file(path: Path) -> str | None:
    """The text of a file, or None when there is no such file."""
    try:
        return _patiently(path, "read", lambda: path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def read_bytes(path: Path) -> bytes | None:
    """The content of a file as it is, or None when there is no such file."""
    try:
        return _patiently(path, "read", path.read_bytes)
    except FileNotFoundError:
        return None


def write_file(path: Path, text: str) -> None:
    """Replace a text file (UTF-8, LF) as a whole, so nobody ever finds half of it, not even after a crash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # The process id: commands that don't take the workspace lock may write the same cache at the same time.
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        _patiently(path, "saved", lambda: os.replace(tmp, path))
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


# ---------------------------------------------------------------- settings files

# Sections whose keys are names the user makes up, with what a value looks like (None = anything).
_OWN_NAMES: dict = {
    "directory.fields": [],
    "directory.relations": {"dn": [], "id": [], "name": []},
    "directory.views": None,
    "directory.computed": None,
    "wiki.half_life_days": 0,
}
_AREA_KEYS = ("name", "description", "keywords")
_PATTERNS = ("outlook.boilerplate_lines", "cleanup.extra_patterns", "privacy.extra_patterns")  # may contain commas


def _unknown(name: str, known) -> str:
    close = difflib.get_close_matches(name.rsplit(".", 1)[-1], known, 1, 0.75)
    return name + (f" (did you mean {close[0]}?)" if close else "")


def _checked(value, default, key: str, unknown: list[str]):
    """A value from a settings file in the type of its default: `emails: a@b.c` without brackets becomes a list, and
    a section without settings is not set. Adds the names kbmail doesn't know to `unknown`; raises WorkspaceError
    for a value it can't use."""
    if isinstance(default, dict):
        if not isinstance(value, dict):
            raise WorkspaceError(f"{f'below `{key}`' if key else 'here'}, kbmail expects `name: value` lines")
        out = {}
        for k, v in value.items():
            name = f"{key}.{k}" if key else str(k)
            if key in _OWN_NAMES:  # an empty value switches the default of that name off
                shape = _OWN_NAMES[key]
                out[k] = v if v is None or shape is None else _checked(v, shape, name, unknown)
            elif k not in default:
                unknown.append(_unknown(name, default))
            elif v is not None:
                out[k] = _checked(v, default[k], name, unknown)
        return out
    if isinstance(default, list):
        if isinstance(value, dict):
            raise WorkspaceError(f"`{key}` must be a list")
        if isinstance(value, str) and key not in _PATTERNS:
            value = coerce(value, default, f"`{key}`")  # split at commas, as in an environment variable
        items = [x for x in (value if isinstance(value, list) else [value]) if x is not None]
        if key == "areas":
            for a in (x for x in items if isinstance(x, dict)):
                unknown += [_unknown(f"areas.{a.get('name')}.{k}", _AREA_KEYS) for k in a if k not in _AREA_KEYS]
        return [x if isinstance(x, dict) else str(x) for x in items]
    if isinstance(value, dict | list):
        raise WorkspaceError(f"`{key}` must be a single value")
    if isinstance(default, str):
        return str(value)
    if isinstance(value, str):
        return coerce(value, default, f"`{key}`")
    if isinstance(default, bool):
        if value not in (0, 1):
            raise WorkspaceError(f"`{key}` must be true or false")
        return bool(value)
    if default is not None and (isinstance(value, bool) or not isinstance(value, int | float)):
        raise WorkspaceError(f"`{key}` must be a number")
    return value


def read_settings(path: Path, section: str = "") -> tuple[dict, list[str]]:
    """(settings, warnings) from kbmail.yaml, or from a file that holds one section of it (`directory`)."""
    if not path.exists():
        return {}, []
    unknown: list[str] = []
    try:
        with path.open(encoding="utf-8") as f:  # as a file, so that a YAML error names it with the line
            data = yaml.safe_load(f)
        if section and isinstance(data, dict):
            data = data.get(section, data)
        if data is not None:
            data = _checked(data, DEFAULT_CONFIG[section] if section else DEFAULT_CONFIG, section, unknown)
    except UnicodeDecodeError as e:
        raise WorkspaceError(f"{path} is not UTF-8 text. Save it again with the encoding UTF-8.") from e
    except (OSError, yaml.YAMLError, WorkspaceError) as e:
        raise WorkspaceError(f"{path}: {e}") from e
    if unknown:
        names = ", ".join(unknown)
        unknown = [f"ignoring unknown setting(s) in {path.name}: {names}; see `kbmail config show` for valid names"]
    return data or {}, unknown


# ---------------------------------------------------------------- environment

_TRUE = {"1", "true", "yes", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n"}


def _leaf_paths(d: dict, prefix: tuple = ()) -> list[tuple[str, ...]]:
    out = []
    for k, v in d.items():
        if isinstance(v, dict) and v:
            out += _leaf_paths(v, (*prefix, k))
        else:
            out.append((*prefix, k))
    return out


def env_name(path: tuple[str, ...] | str) -> str:
    parts = path.split(".") if isinstance(path, str) else path
    return ENV_PREFIX + "__".join(p.upper() for p in parts)


def read_env() -> dict[str, tuple[str, str]]:
    """KBMAIL_* environment variables -> (value, source)."""
    return {k: (v, "environment") for k, v in os.environ.items() if k.startswith(ENV_PREFIX)}


_ENV_LINE = re.compile(r"^\s*(?:export\s+)?(KBMAIL_\w+)\s*=", re.M)


def stale_env_files(root: Path | None = None) -> list[tuple[Path, list[str]]]:
    """.env files (workspace root, current directory) that still set KBMAIL_* variables kbmail no longer reads."""
    files = [Path(root) / ENV_FILE] if root is not None else []
    cwd_env = Path.cwd() / ENV_FILE
    if not files or cwd_env.resolve() != files[0].resolve():
        files.append(cwd_env)
    out = []
    for f in files:
        if f.is_file():
            names = _ENV_LINE.findall(f.read_text(encoding="utf-8", errors="replace"))
            if names:
                out.append((f, names))
    return out


def coerce(raw: str, default, var: str):
    """Parse an environment string using the type of the default value."""
    text = raw.strip()
    try:
        if isinstance(default, bool):
            low = text.lower()
            if low in _TRUE:
                return True
            if low in _FALSE:
                return False
            raise ValueError("expected true/false")
        if isinstance(default, int):
            return int(text)
        if isinstance(default, float):
            return float(text)
        if isinstance(default, list):
            if text.startswith("["):
                val = yaml.safe_load(text)
                if not isinstance(val, list):
                    raise ValueError("expected a list")
                return val
            return [x.strip() for x in text.split(",") if x.strip()]
        if isinstance(default, dict):
            val = yaml.safe_load(text)
            if not isinstance(val, dict):
                raise ValueError("expected a mapping like {a: 1}")
            return val
        if isinstance(default, str):
            return raw
        return yaml.safe_load(text)  # default None: a number or bool
    except (ValueError, yaml.YAMLError) as e:
        raise WorkspaceError(f"{var}={raw!r}: {e}") from e


def env_overrides(root: Path | None = None) -> tuple[dict, dict[str, str], list[str]]:
    """Return (nested overrides, {dotted key: source}, warnings) from KBMAIL_* variables."""
    known = {env_name(p): p for p in _leaf_paths(DEFAULT_CONFIG)}
    sections = {env_name((k,)): (k,) for k, v in DEFAULT_CONFIG.items() if isinstance(v, dict)}
    overrides: dict = {}
    sources: dict[str, str] = {}
    warnings = []
    for var, (raw, src) in sorted(read_env().items()):
        if var == ENV_WORKSPACE or var in ENV_SECRETS or not raw.strip():
            continue  # an empty value (KEY=) means "not set"
        path = known.get(var) or sections.get(var)
        if path is None:
            warnings.append(f"ignoring unknown setting {var} (from {src}); see `kbmail config show` for valid names")
            continue
        default = DEFAULT_CONFIG
        for part in path:
            default = default[part]
        cur = overrides
        for part in path[:-1]:
            cur = cur.setdefault(part, {})
        cur[path[-1]] = coerce(raw, default, var)
        sources[".".join(path)] = src
    for f, names in stale_env_files(root):
        shown = ", ".join(names[:3]) + (" ..." if len(names) > 3 else "")
        warnings.append(f"{f} is no longer read ({shown}); move these settings to {CONFIG_NAME}")
    return overrides, sources, warnings


def _check_path(path: Path | str) -> None:
    from kbmail.hosts import check_path  # imports this module

    check_path(path)


class Workspace:
    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        self._config: dict | None = None
        self.config_sources: dict[str, str] = {}
        self.config_warnings: list[str] = []

    # ------------------------------------------------------------ discovery
    @classmethod
    def find(cls, start: str | Path | None = None) -> Workspace:
        if start is None:
            env = read_env().get(ENV_WORKSPACE)
            if env:
                start = env[0]
        if start:  # from the command line, the environment or a hook; the current folder is open already
            _check_path(start)
        here = Path(start or Path.cwd()).resolve()
        for p in [here, *here.parents]:
            if (p / CONFIG_NAME).exists():
                return cls(p)
        hint = ""
        if any(ENV_WORKSPACE in names for _, names in stale_env_files()):
            hint = f" ({ENV_WORKSPACE} in a .env file is no longer read; set it in the environment.)"
        raise WorkspaceError(
            f"No {CONFIG_NAME} found in {here} or its parents. Run `kbmail init <folder>` first, "
            f"or pass --workspace / set {ENV_WORKSPACE}.{hint}"
        )

    # ------------------------------------------------------------ paths
    def path(self, *parts: str) -> Path:
        p = self.root.joinpath(*parts)
        if p.drive != self.root.drive:  # an absolute path, from state/ or front matter that Copilot can edit too
            _check_path(p)
        return p

    def rel(self, p: Path | str) -> str:
        p = Path(p)
        try:
            return p.resolve().relative_to(self.root).as_posix()
        except ValueError:
            return p.as_posix()

    def ensure_dirs(self) -> None:
        for d in (
            "config",
            "data/messages",
            "data/calendar",
            "state",
            "work",
            "review/images",
            "raw/email",
            "raw/teams",
            "raw/web",
            "raw/notes",
            "raw/docs",
            "raw/inbox",
            "wiki",
            "drafts",
        ):
            self.path(d).mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ config
    @property
    def config(self) -> dict:
        if self._config is None:
            user, warnings = read_settings(self.path(CONFIG_NAME))
            dfile, more = read_settings(self.path(DIRECTORY_FILE), "directory")
            env, env_sources, env_warnings = env_overrides(self.root)
            self.config_warnings = [*warnings, *more, *env_warnings]
            self._config = deep_merge(deep_merge(deep_merge(DEFAULT_CONFIG, user), {"directory": dfile}), env)
            self.config_sources = {".".join(k): "default" for k in _leaf_paths(DEFAULT_CONFIG)}
            for k in _leaf_paths(user):
                self.config_sources[".".join(k)] = CONFIG_NAME
            for k in _leaf_paths({"directory": dfile}):
                self.config_sources[".".join(k)] = DIRECTORY_FILE
            self.config_sources.update(env_sources)
        return self._config

    def opt(self, value, dotted: str):
        """A CLI value if given, else the configured default (kbmail.yaml / environment)."""
        return self.cfg(dotted) if value is None else value

    def cfg(self, dotted: str, default=None):
        cur = self.config
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    @property
    def areas(self) -> list[dict]:
        out = []
        for n, a in enumerate(self.config.get("areas") or [], 1):
            if isinstance(a, str):
                a = {"name": a}
            if not a.get("name"):
                raise WorkspaceError(f"{CONFIG_NAME}: area {n} has no `name`")
            keywords = a.get("keywords") or []
            if isinstance(keywords, str):
                keywords = [k.strip() for k in keywords.split(",") if k.strip()]
            out.append(
                {"name": str(a["name"]).strip(), "description": a.get("description") or "", "keywords": keywords}
            )
        return out

    @property
    def area_names(self) -> list[str]:
        return [a["name"] for a in self.areas]

    @property
    def labels_allowed(self) -> list[str]:
        return [*self.area_names, OTHERS]

    def normalize_label(self, label: str) -> str | None:
        want = str(label).strip().lower()
        for name in self.labels_allowed:
            if name.lower() == want:
                return name
        return None

    @property
    def me_emails(self) -> set[str]:
        return {e.lower() for text in self.cfg("me.emails") or [] for e in re.split(r"[,;\s]+", text) if e}

    # ------------------------------------------------------------ json state
    def load_json(self, rel: str, default=None):
        text = read_file(self.path(rel))
        if text is None:
            return copy.deepcopy(default) if default is not None else {}
        return json.loads(text)

    def save_json(self, rel: str, obj) -> Path:
        p = self.path(rel)
        write_file(p, json.dumps(obj, ensure_ascii=False, indent=1, default=str))
        return p

    def load_yaml(self, rel: str, default=None, as_text: bool = False):
        """A YAML file the user or Copilot edits by hand, so what is wrong with it is said by line. With `as_text`,
        a value is the text that stands there: `No` is not false, and `1.10` is not 1.1."""
        try:
            data = yaml.load(read_file(self.path(rel)) or "", yaml.BaseLoader if as_text else yaml.SafeLoader)
        except UnicodeDecodeError as e:
            raise WorkspaceError(f"{rel} is not UTF-8 text. Save it again with the encoding UTF-8.") from e
        except yaml.YAMLError as e:
            mark = getattr(e, "problem_mark", None)
            where = f", line {mark.line + 1}" if mark else ""
            raise WorkspaceError(
                f"{rel} is not valid YAML{where}: {getattr(e, 'problem', None) or e}. "
                "A text with a colon, # or quotes in it needs quotes around it."
            ) from e
        return data if data is not None else copy.deepcopy(default)

    def save_yaml(self, rel: str, obj) -> Path:
        p = self.path(rel)
        write_file(p, yaml.safe_dump(obj, sort_keys=False, allow_unicode=True, width=120))
        return p

    # ------------------------------------------------------------ run log
    def record_run(self, step: str, **info) -> None:
        runs = self.load_json("state/runs.json", {})
        entry = {"last_run": now_iso(), **info}
        runs[step] = entry
        hist = runs.setdefault("_history", [])
        hist.append({"step": step, **entry})
        runs["_history"] = hist[-500:]
        self.save_json("state/runs.json", runs)

    def last_run(self, step: str) -> dict | None:
        return self.load_json("state/runs.json", {}).get(step)


# ---------------------------------------------------------------- init

TEMPLATE_DIR = Path(__file__).parent / "templates" / "workspace"
# Hidden folders can't be shipped reliably as package data, so they are stored with a
# leading underscore and renamed on copy.
_RENAMES = {
    "_github": ".github",
    "_vscode": ".vscode",
    "_githooks": ".githooks",
    "_gitignore": ".gitignore",
    "_gitattributes": ".gitattributes",
}
# Files holding a kbmail-managed block: only that block is replaced on upgrade, user lines stay.
_MANAGED_BLOCK_FILES = {".gitignore", ".gitattributes"}
_BLOCK_START = "# >>> kbmail managed"
_BLOCK_END = "# <<< kbmail managed <<<"
# Files the user is expected to edit: never overwritten by `init --upgrade`.
_USER_OWNED = {
    CONFIG_NAME,
    "config/people.yaml",
    "config/areas_journal.md",
    "wiki/index.md",
    "wiki/log.md",
    "wiki/overview.md",
    "wiki/glossary.md",
}


# Files shipped by earlier versions and replaced since (prompt files -> skills,
# copilot-instructions.md -> AGENTS.md, the /kb-format skill -> raw files assembled by kbmail).
# Removed on upgrade only if they are still ours.
_ENV_TEMPLATE_MARKER = "# kbmail settings. Copy to .env"
_OBSOLETE = {
    # Settings are kbmail.yaml (or real environment variables) only; .env files are no longer read.
    ".env.example": _ENV_TEMPLATE_MARKER,
    ".github/copilot-instructions.md": "# Copilot instructions for this kbmail workspace",
    # /kb-format is gone: kbmail assembles raw files itself and the wiki episode page holds the summary.
    ".github/skills/kb-format/raw-template.md": "---\ntitle: <specific title>",
    ".github/skills/kb-format/summary-template.md": "---\ntitle: <specific, searchable title",
    ".github/skills/kb-format/SKILL.md": '---\nname: "kb-format"',
    # Keyword rules are gone: Copilot labels everything, /kb-calibrate tunes the areas instead.
    # config/rules.yaml and config/rules_journal.md are yours and stay; kbmail no longer reads them.
    ".github/skills/kb-rules/SKILL.md": '---\nname: "kb-rules"',
    ".github/skills/kb-rules/rules-format.md": "# config/rules.yaml format",
    **{
        f".github/prompts/{n}.prompt.md": "---"
        for n in (
            "kb-ask",
            "kb-draft",
            "kb-format",
            "kb-images",
            "kb-label",
            "kb-people",
            "kb-rules",
            "kb-select",
            "kb-start",
            "kb-style",
            "kb-suggest",
            "kb-svg",
            "kb-sync",
            "kb-wiki-ingest",
            "kb-wiki-lint",
        )
    },
}


def _remove_obsolete(target: Path) -> list[str]:
    removed = []
    for rel, marker in _OBSOLETE.items():
        p = target / rel
        if p.is_file() and p.read_text(encoding="utf-8", errors="replace").startswith(marker):
            p.unlink()
            removed.append(rel)
    # The all-commented .env that `kbmail init` used to write; one you edited is kept (and warned about).
    env = target / ENV_FILE
    if env.is_file():
        text = env.read_text(encoding="utf-8", errors="replace")
        if text.startswith(_ENV_TEMPLATE_MARKER) and not _ENV_LINE.search(text):
            env.unlink()
            removed.append(ENV_FILE)
    for rel in (".github/prompts", ".github/skills/kb-format", ".github/skills/kb-rules"):
        d = target / rel
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    return removed


def merge_managed_block(existing: str, template: str) -> str:
    """Replace the kbmail block in `existing` with the one from `template`; keep all other lines."""
    block = template.strip("\n")
    start, end = existing.find(_BLOCK_START), existing.find(_BLOCK_END)
    if start != -1 and end > start:
        end += len(_BLOCK_END)
        return existing[:start] + block + existing[end:]
    # No block yet (older workspace or a hand-made file): keep the user's lines after ours.
    rest = existing.strip("\n")
    return block + ("\n\n# Your rules\n" + rest if rest else "") + "\n"


def init_workspace(target: Path, upgrade: bool = False) -> list[str]:
    target = Path(target).resolve()
    target.mkdir(parents=True, exist_ok=True)
    written = []
    if upgrade:
        written += [f"removed {r}" for r in _remove_obsolete(target)]
    for src in sorted(TEMPLATE_DIR.rglob("*")):
        if src.is_dir() or src.name == "__pycache__" or src.suffix == ".pyc":
            continue
        rel_parts = [_RENAMES.get(p, p) for p in src.relative_to(TEMPLATE_DIR).parts]
        rel = "/".join(rel_parts)
        dst = target.joinpath(*rel_parts)
        if rel in _MANAGED_BLOCK_FILES and dst.exists():
            old = dst.read_text(encoding="utf-8")
            new = merge_managed_block(old, src.read_text(encoding="utf-8"))
            if new != old:
                dst.write_text(new, encoding="utf-8", newline="\n")
                written.append(rel)
            continue
        if dst.exists() and (not upgrade or rel in _USER_OWNED):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        # Templates are all text. Read with universal newlines and write LF, so a Windows clone of
        # kbmail checked out with CRLF still gives the workspace LF files (no `git add` warnings,
        # and the pre-commit hook's shebang line works in Git for Windows' sh).
        text = src.read_text(encoding="utf-8")
        if src.suffix == ".md":
            text = text.replace("{{TODAY}}", date.today().isoformat())
        dst.write_text(text, encoding="utf-8", newline="\n")
        if rel.startswith(".githooks/"):
            dst.chmod(0o755)  # git runs hooks only when executable (ignored on Windows)
        written.append(rel)
    ws = Workspace(target)
    ws.ensure_dirs()
    return written
