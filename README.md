# kb-email (`kbmail`)

Turn your Outlook mailbox (and calendar, and optionally Teams chats) into a **reviewed, area-labeled,
continuously updated knowledge base** that GitHub Copilot in VS Code can use to answer questions,
suggest which emails need attention, and draft replies in your own style.

* **Python (`kbmail` CLI)** does everything deterministic: export via pywin32, de-duplication and
  delta tracking, rule-based labeling, markitdown conversion, redaction, queues, wiki bookkeeping
  (diffs, lint, confidence decay, search, graph), relationship statistics.
* **Copilot** (latest VS Code) does the parts that need judgement, through
  [agent skills](https://agentskills.io) that also work as `/` commands (`/kb-label`, `/kb-rules`,
  `/kb-select`, `/kb-format`, `/kb-wiki-ingest`, `/kb-draft`, ...). Each one reads a file kbmail
  prepared and writes a result file in a fixed format, which kbmail validates and imports. A **KB
  Librarian** custom agent ties them together, and a session-start hook gives it the current state.
* **You** confirm labels, describe images when Copilot vision is off, and answer open questions.

Nothing needs an API key: the only LLM is the Copilot you already have in VS Code.

```mermaid
flowchart LR
  OL["Outlook (pywin32)"] -->|kbmail export| D["data/messages + state/index.jsonl"]
  TM["Teams (Graph)"] -->|kbmail teams export| D
  D -->|rules.yaml| L{labels}
  D -->|/kb-label| L
  L -->|kbmail review| C[confirmed labels]
  C -->|/kb-rules| R["config/rules.yaml + rules_journal.md"]
  R -.next run.-> L
  C -->|/kb-select| S[selected threads]
  S -->|"kbmail kb convert (markitdown, images, redaction)"| W["work/convert"]
  W -->|/kb-format| RAW["raw/"]
  Q["review/questions.yaml, review/images"] --> RAW
  RAW -->|"kbmail wiki queue, /kb-wiki-ingest"| WIKI["wiki/ (LLM Wiki v2)"]
  WIKI --> DR["/kb-draft, /kb-suggest, /kb-ask"]
```

## Install (Windows, classic Outlook)

Uses [uv](https://docs.astral.sh/uv/) **0.12.13 or newer** (`winget install astral-sh.uv`; check with
`uv --version`). uv also installs a suitable Python if you don't have one. Older uv versions build the
`kbmail.exe` launcher by editing an `.exe` in `%TEMP%`, which corporate security software often blocks
(see [Troubleshooting](#troubleshooting-windows-install)).

```powershell
git clone https://github.com/reecemiao/kb-email
cd kb-email
uv tool install -e ".[teams]"   # puts `kbmail` on PATH; drop [teams] if you don't need the Teams exporter
kbmail init C:\kb               # creates your private workspace (config, skills, agent, wiki skeleton)
```

`uv tool install -e` keeps the install linked to the clone, so `git pull` updates it (rerun the command
when dependencies change). Then run `kbmail init C:\kb --upgrade` to refresh the workspace's skills,
agent, hook and schema (your config and wiki pages are never overwritten).

Edit `C:\kb\kbmail.yaml` (`me.emails`, `areas` with descriptions/keywords or leave them for Copilot to
propose from your mail, `copilot.vision`), then open
`C:\kb` in VS Code. In the Chat view, pick the **KB Librarian** agent and type `/kb-start`; Copilot
walks you through the first run.

Requirements: Python 3.12+, classic Outlook desktop (the new WebView-based Outlook has no COM API),
current VS Code with GitHub Copilot. Mail content is expected in English; headers and dates that
English or Simplified Chinese Outlook, Gmail and Teams write (`发件人`/`发送时间`, `2026年7月30日 下午3:48`,
`答复:`/`转发:`, `已接受:`) are recognized. Skills, the custom agent and `AGENTS.md` are picked up
automatically, and the hook needs `kbmail` on PATH. In VS Code's Copilot harness, approve `kbmail` once
with **Always Allow** (see [Copilot harness](docs/copilot.md#copilot-harness)). The workspace is separate from this repo, so your
mail never ends up in the tool's git history.
Version the workspace in a *private* repo if you like; that also gives the wiki a full audit history.

On macOS/Linux, or for testing, `kbmail import-eml <folder>` imports saved `.eml` files instead of
exporting from Outlook. Everything else works the same.

### Troubleshooting (Windows install)

**`Failed to update Windows PE resources: …\Temp\…\uv-trampoline-….exe` / `Access is denied`**

The `kbmail` package itself built fine. The failure is uv creating the `kbmail.exe` launcher.
Up to 0.12.12, uv wrote a launcher copy to `%TEMP%` and edited its resources there, which endpoint
security commonly blocks. From 0.12.13 on, uv builds the launcher in memory instead.

1. Update uv, using the same tool you installed it with, and retry:
   ```powershell
   uv self update                 # standalone installer
   winget upgrade astral-sh.uv    # winget
   pip install -U uv              # pip / pipx (pipx upgrade uv)
   uv --version                   # 0.12.13 or newer
   uv tool install -e ".[teams]" --reinstall
   ```
2. If writing `.exe` files under `%APPDATA%` is blocked as well, install with plain pip into a venv,
   then make `kbmail` callable through a `.cmd` shim. A `.cmd` file is a text script, not an
   executable, so those rules don't apply to it. The workspace hook and skills call `kbmail`, so it
   must be on PATH:
   ```powershell
   py -3.12 -m venv C:\PYTHON\kbmail-venv      # or: uv venv --seed C:\PYTHON\kbmail-venv
   C:\PYTHON\kbmail-venv\Scripts\python -m pip install -e ".[teams]"
   # kbmail.cmd in a folder on PATH (uv tool update-shell puts %USERPROFILE%\.local\bin on PATH):
   New-Item -ItemType Directory -Force "$env:USERPROFILE\.local\bin" | Out-Null
   Set-Content "$env:USERPROFILE\.local\bin\kbmail.cmd" '@"C:\PYTHON\kbmail-venv\Scripts\python.exe" -m kbmail %*'
   ```
   `python -m kbmail …` always works without any launcher.
3. If it still fails, ask IT to allow uv/pip to write launchers in your user profile. Name the
   folders: `%APPDATA%\uv\tools` and `%USERPROFILE%\.local\bin`, or the venv's `Scripts` folder.

**`build_system.requires = ["uv-build…"]` does not contain the current uv version**: fixed in
`pyproject.toml`. Run `git pull`.

**`kbmail kb convert` exits silently with `0xC0000005` (access violation), and Event Viewer names
`msvcp140.dll` from McAfee (or another security product) as the faulting module**

Security software often loads its own, older copy of the Visual C++ runtime into every process.
Native libraries built with a newer compiler crash in that copy. The usual victim was onnxruntime,
which markitdown used for content-based file type detection (magika). kbmail now turns that
detection off (`convert.sniff_content: false`, the default) and picks the converter from the file
extension, so onnxruntime is never loaded. Run `git pull` and convert again.

If a crash still happens, the run prints a Python stack (`Windows fatal exception: access violation`)
that names the converter. Threads converted before the crash are kept. The next run warns about the
file it crashed on and skips it from then on. The skipped files are listed in
`state/convert_crash.json`; remove an entry there to retry that file.

To confirm the cause, run `python -c "import onnxruntime"`. If that alone crashes, the conflict is
not in kbmail or in your mail. Updating the [Visual C++ Redistributable](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist)
only helps if the copy in `C:\Windows\System32` is the old one; the event names the module's path.
If it names a copy under the security product's folder (for example
`C:\Program Files\McAfee\Endpoint Security\Threat Prevention\MSVCP140.dll`, version 14.0.24210),
that copy is loaded first and wins. Don't replace or delete it, and don't turn off endpoint protection.
Give IT the Application event (ID 1000) with the module path, versions and fault offset, and let
them fix it through the vendor.

Among kbmail's dependencies, only onnxruntime loads the shared `MSVCP140.dll`. numpy and pandas ship
their own renamed copies, and pywin32's MAPI extension, which also uses it, isn't used by kbmail.

## Version control (GitHub)

The workspace can be its own **private** git repository. You get a reviewable history of every
change Copilot makes to the wiki, a backup, and a way to move to another machine. `kbmail init`
writes a `.gitignore` that tracks what you and Copilot authored:
- `wiki/` and `raw/` (except `raw/inbox/`)
- `config/`, `kbmail.yaml`
- `AGENTS.md`, `.github/`, `.vscode/`, `.githooks/`
- your answers, image descriptions and Mermaid conversions under `review/`
- the state that delta runs need on another machine: labels, KB choices, image descriptions,
  the wiki manifest and snapshots, rules history

The raw mail export (`data/`), generated queues (`work/`), the Teams token cache and
images extracted from mail stay out.

```powershell
kbmail git setup          # git init + pre-commit check that blocks mail exports, tokens and secrets
gh repo create <owner>/<name> --private --source . --remote origin
kbmail git check          # what would be pushed, and any problems
git add -A; git commit -m "Knowledge base snapshot"; git push -u origin main
```

The workspace's own `README.md` has the full table of what is tracked and why, the routine, and
how to restore on another machine.

## Settings: `kbmail.yaml`

Every setting has a built-in default, and every CLI option that isn't a one-off action (ids, paths,
`--force`) reads its default from a setting. Set them in `kbmail.yaml`, which is tracked in the
workspace repo, so your setup moves with it. For a one-off run or a script, a
`KBMAIL_<SECTION>__<KEY>` environment variable overrides the file. Precedence, highest first:

1. command-line flag, e.g. `kbmail export --include-subfolders`
2. environment variable, e.g. `$env:KBMAIL_OUTLOOK__DAYS = "60"`
3. `kbmail.yaml`
4. built-in default

```yaml
me:
  emails: [taro.yamada@contoso.com, t.yamada@contoso.net]
outlook:
  days: 60
  folders: [inbox, sent, Inbox/Projects]
review:
  accept_above: 0.95
sync:
  teams: true
```

`kbmail config show [prefix]` prints every setting with its effective value, where it came from
and its variable name. Environment values are parsed by the default's type: booleans take
`true`/`false`, lists are comma-separated (`a,b`) or YAML (`[a, b]`), and an empty value counts as
not set. Unknown `KBMAIL_*` names print a warning, and invalid values stop the command with the
variable's name. `KBMAIL_WORKSPACE=C:\kb` lets you run kbmail from any folder.

kbmail does not read `.env` files. If an older workspace still has one that sets `KBMAIL_*`
variables, kbmail warns and you can move those settings into `kbmail.yaml`.
`kbmail init --upgrade` deletes the generated `.env.example` and an untouched all-commented `.env`.

## First run, step by step

| # | what | who | command / skill |
|---|---|---|---|
| 1 | Export mail + calendar for the last *n* days. Default: Inbox + Sent Items, subfolders skipped | kbmail | `kbmail export --days 30` (`--include-subfolders`, `--all-folders`, `--folder "Inbox/Projects"`, `--no-calendar`) |
| 2 | Areas, if you didn't list them in `kbmail.yaml`: Copilot proposes topics from a digest of your busiest threads, you pick the ones to keep | Copilot + you | `kbmail areas discover` → `/kb-areas` → `kbmail areas pick 1 3 5` (writes them into `kbmail.yaml`) |
| 3 | Rough labeling into your areas + `others` | Copilot | `kbmail label prepare` → `/kb-label` → `kbmail label import` |
| 4 | Confirm or correct every label | you | `kbmail review` (Enter = accept, `1,2` = set areas, `v` view, `b` back, `q` quit) or `kbmail review export-csv` / `import-csv` for Excel |
| 5 | Turn confirmed labels into deterministic rules | Copilot | `kbmail rules prepare` → `/kb-rules` (edits `config/rules.yaml`, iterates with `kbmail rules evaluate`, then `kbmail rules commit`) |
| 6 | Pick threads with durable knowledge | Copilot | `kbmail kb prepare` → `/kb-select` → `kbmail kb import` |
| 7 | Convert selected mail + attachments (markitdown), summarize them; kbmail builds the `raw/` file | kbmail + Copilot | `kbmail kb convert` → `/kb-format` (writes `summary.md`) → `kbmail kb assemble` |
| 8 | Images: vision **off** → you describe them in `review/images/descriptions.yaml` (preview `REVIEW.md`), vision **on** → `/kb-images`. SVGs: kbmail converts draw.io exports and simple box-and-arrow diagrams to Mermaid itself and skips icons; for the rest `/kb-svg` works from a text digest (no vision needed) | you / Copilot | `kbmail images import` (or `kbmail images describe`); `kbmail svg2mermaid <file>` for any SVG |
| 9 | Answer what Copilot didn't understand; give links to documentation | you | edit `review/questions.yaml` (or `kbmail questions answer`), then `kbmail questions ingest` (fetches URLs into `raw/web/`). Drop your own documents into `raw/inbox/` → `kbmail raw import` |
| 10 | Build the wiki (LLM Wiki v2: tiers, confidence, supersession, typed graph) | Copilot | `kbmail wiki queue` → `/kb-wiki-ingest` → `kbmail wiki lint` → `/kb-wiki-lint` |
| 11 | Draft mail on a topic / reply to a message; get suggestions of what to send or answer | Copilot | `/kb-style` once; then `/kb-draft`, `/kb-suggest` (uses `kbmail triage`), `kbmail draft-outlook drafts/x.md` puts a draft in Outlook (never sends) |
| 12 | Infer people and relationships. Optional: titles, departments and reporting lines from the corporate directory (LDAP/AD, [docs/directory.md](docs/directory.md)) | kbmail + Copilot | `kbmail directory sync` (optional) → `kbmail people build` → `/kb-people` (corrections in `config/people.yaml`) |

`kbmail status` shows at any time what is done and the next action. `/kb-ask` answers questions from
the wiki with citations and can file good answers back into it.

## Later runs: deltas only

`kbmail sync` (or `/kb-sync` in Copilot, which runs it and then works through the queues):

* **(a) mail export:** each folder keeps a watermark (newest `ReceivedTime`) in
  `state/export_state.json`. The next export starts at the watermark minus `overlap_hours` and
  de-duplicates by Internet Message-ID against `state/index.jsonl`. Calendar re-scans from the last
  run (meetings get edited), and future events are always re-scanned.
* Rules label new mail first (`status: auto`). A reply in a mail thread whose confirmed labels all
  agree gets those labels too (`labeling.inherit_thread`), and follows if you change them later.
  Only what is left goes to `/kb-label`, and only new proposals appear in `kbmail review`.
  Spot-check rule and thread labels with `kbmail review --source auto`.
* Signatures, legal disclaimers, "external sender" banners and Teams/Zoom join blocks are removed
  before mail text reaches Copilot or `raw/` (`cleanup.boilerplate`; add your own with
  `cleanup.extra_patterns`).
* Teams/Zoom/Webex join blocks (links, meeting ids, passcodes, dial-ins) are already dropped at
  export (`outlook.strip_join_info`). Meeting responses and cancellations without a comment
  ("Accepted: ...", "Canceled: ..." with an empty body) are not exported at all
  (`outlook.skip_meeting_responses`).
* **(b) rule refresh:** `state/runs.json` records each `rules commit` (time, confirmed-label count,
  coverage, accuracy). A refresh is due after `rules.refresh_every_days` or
  `rules.refresh_after_new_confirmed` new confirmations. `kbmail rules prepare` hands Copilot the
  evaluation, mistakes, mined signals, labels confirmed since last time **and the previous conclusions**
  from `config/rules_journal.md`. Each committed version is snapshotted in `state/rules_history/`.
* KB selection works per thread. A thread is re-assessed only when it gets new messages, and
  conversion only re-runs when the selected messages change. `/kb-format` then reads only the new
  messages and updates the summary kbmail copied out of the raw file; `kbmail kb assemble` rebuilds it.
* **(c) wiki:** `state/wiki_manifest.json` stores the sha256 of every raw file at ingest time, and
  `state/wiki_snapshots/` keeps a copy. `kbmail wiki queue` lists new, changed and deleted raw files;
  a changed file comes **with a unified diff**, so Copilot integrates only what changed.
  `kbmail wiki mark` records the ingest (audit trail in `state/wiki_audit.jsonl` + `wiki/log.md`).

Schedule the deterministic part daily with Windows Task Scheduler (Outlook COM needs your logged-in
session, so choose "Run only when user is logged on"):

```powershell
schtasks /Create /SC DAILY /ST 08:30 /TN kbmail-sync /TR "cmd /c cd /d C:\kb && %USERPROFILE%\.local\bin\kbmail.exe sync >> state\sync.log 2>&1"
```

When you next open VS Code, `/kb-sync` picks up the prepared queues.

`kbmail sync` exits with 1 when the Outlook, Teams or directory step fails (the other steps still
run; Task Scheduler shows "Last Run Result" 0x1, and 0x3 when another kbmail command kept it waiting). `kbmail status` and the Copilot session hook then start with a warning, and also when no mail
was exported for `sync.warn_after_days` (2) days, so a broken scheduled task doesn't go unnoticed.
kbmail commands that change state take turns: one started while another runs (say, the scheduled
sync) waits for it, up to 10 minutes. `kbmail review` saves each answer as you go and keeps what
other commands write in the meantime.

## Teams

The same pipeline works on Teams chats: each chat-day becomes one record (`source: teams`). No
access to the Entra ID portal is needed:

- **Graph PowerShell** (default): `scripts/teams-export.ps1` signs in with Microsoft's own Graph
  PowerShell app (`Install-Module Microsoft.Graph.Authentication -Scope CurrentUser`, no admin).
  `kbmail teams export` runs it and imports the result, with deltas. Run
  `.\scripts\teams-export.ps1 -Test` first to see whether your tenant allows it.
- **Graph blocked, or mailbox on-premises:** a Power Automate flow that you build once saves your
  recent chats as JSON in a OneDrive folder every few hours, and `teams.via: folder` imports what
  OneDrive syncs down. For older history, IT can export your chats to a PST, which kbmail reads
  through Outlook.
- **No API at all:** "Share to Outlook" for important threads (Exchange Online mailboxes only; they
  arrive as mail), `kbmail teams import-text` for chats copied from the Teams window, and meeting
  transcripts (`.vtt`/`.docx`) dropped into `raw/inbox/`.
- **Also available:** Outlook's hidden Teams folder (`kbmail teams probe-outlook`), or your own app
  registration if IT creates one.

See [docs/teams.md](docs/teams.md) for how to pick a route and what to do if the test fails.

## More

* [docs/architecture.md](docs/architecture.md): workspace layout, file formats, state files, design decisions
* [docs/copilot.md](docs/copilot.md): VS Code / Copilot setup: skills, KB Librarian agent, hook, vision on/off, automation
* [docs/teams.md](docs/teams.md): Teams feasibility and setup
* [docs/directory.md](docs/directory.md): corporate directory (LDAP/AD) lookups for people and reporting lines

## Development

Tooling: [uv](https://docs.astral.sh/uv/) for environments and the lockfile, [ruff](https://docs.astral.sh/ruff/)
for linting and formatting (config in `pyproject.toml`), [pre-commit](https://pre-commit.com/) to run both
on every commit.

```bash
uv sync --all-extras          # .venv with runtime + Teams extras + dev group (pytest, ruff, pre-commit)
uv run pre-commit install     # hooks for commit (ruff, uv-lock, file hygiene) and push (pytest)
uv run pytest                 # tests
uv run ruff check --fix . && uv run ruff format .
uv run kbmail --help          # run the CLI from the checkout
```

Add dependencies with `uv add <pkg>` (or `uv add --group dev <pkg>`) so `uv.lock` stays in sync; the
`uv-lock` hook rejects commits where it isn't.

The tests run the whole pipeline on generated `.eml` files. They write the result files Copilot
would write, then check export de-duplication, labeling import, interactive review, rule
validation/evaluation/snapshots, KB selection with questions, markitdown conversion (HTML tables,
docx, inline images, SVG), redaction, quoted history in English and Simplified Chinese headers
(forwards keep what they forward, exported originals become pointers), image description flow, wiki
delta queue with diffs, lint/decay, hybrid search, people statistics and triage. They also check that
commands wait for each other (the workspace lock), that `kbmail review` keeps what a sync writes
meanwhile, and that a failed or stale export shows up in `kbmail status`. The pywin32 exporter is
tested against a fake Outlook object model. Real Outlook and the Graph (Teams) calls need Windows and a tenant, so test
those on your machine.
