# kb-email (`kbmail`)

Turn your Outlook mailbox (and calendar, and optionally Teams chats) into a **reviewed, area-labeled,
continuously updated knowledge base** that GitHub Copilot in VS Code can use to answer questions,
suggest which emails need attention, and draft replies in your own style.

* **Python (`kbmail` CLI)** does everything deterministic: export via pywin32, de-duplication and
  delta tracking, labeling queues and area calibration, markitdown conversion, redaction, queues, wiki bookkeeping
  (diffs, lint, confidence decay, search, graph), relationship statistics.
* **Copilot** (latest VS Code) does the parts that need judgement, through
  [agent skills](https://agentskills.io) that also work as `/` commands (`/kb-label`, `/kb-calibrate`,
  `/kb-select`, `/kb-wiki-ingest`, `/kb-draft`, ...). Each one reads a file kbmail
  prepared and writes a result file in a fixed format, which kbmail validates and imports. A **KB
  Librarian** custom agent ties them together, and a session-start hook gives it the current state.
* **You** type a skill and decide: which areas to keep, whether the labels are right, what an image shows when Copilot
  vision is off, and the answers to open questions. Copilot runs the `kbmail` commands.

Nothing needs an API key: the only LLM is the Copilot you already have in VS Code.

```mermaid
flowchart LR
  OL["Outlook (pywin32)"] -->|kbmail export| D["data/messages + state/index.jsonl"]
  TM["Teams (copied chats)"] -->|kbmail teams paste| D
  D -->|/kb-label| L{labels}
  L -->|kbmail review| C[confirmed labels]
  C -->|"corrections, /kb-calibrate"| A["kbmail.yaml areas + config/areas_journal.md"]
  A -.next run.-> L
  C -->|/kb-select| S[selected threads]
  S -->|"kbmail kb convert (markitdown, images, redaction)"| W["work/convert"]
  W -->|kbmail kb assemble| RAW["raw/"]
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
uv tool install -e .            # puts `kbmail` on PATH
kbmail init C:\kb               # creates your private workspace (config, skills, agent, wiki skeleton)
```

`uv tool install -e` keeps the install linked to the clone, so `git pull` updates it (rerun the command
when dependencies change). Then run `kbmail init C:\kb --upgrade` to refresh the workspace's skills,
agent, hook and schema (your config and wiki pages are never overwritten).

Then open `C:\kb` in VS Code. In the Chat view, pick the **KB Librarian** agent and type `/kb-start`. Copilot asks for
your mail addresses and the few other settings it needs, exports your mail, and walks you through the first run. (If you
prefer, fill in `C:\kb\kbmail.yaml` yourself first: `me.emails`, `areas`, `copilot.vision`.)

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
   uv tool install -e . --reinstall
   ```
2. If writing `.exe` files under `%APPDATA%` is blocked as well, install with plain pip into a venv,
   then make `kbmail` callable through a `.cmd` shim. A `.cmd` file is a text script, not an
   executable, so those rules don't apply to it. The workspace hook and skills call `kbmail`, so it
   must be on PATH:
   ```powershell
   py -3.12 -m venv C:\PYTHON\kbmail-venv      # or: uv venv --seed C:\PYTHON\kbmail-venv
   C:\PYTHON\kbmail-venv\Scripts\python -m pip install -e .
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
  the wiki manifest and snapshots, the areas before each calibration

The raw mail export (`data/`), generated queues (`work/`) and images extracted from mail stay out.

```powershell
kbmail git setup          # git init + pre-commit check that blocks mail exports, tokens and secrets
gh repo create <owner>/<name> --private --source . --remote origin
kbmail git check          # what would be pushed, and any problems
git add -A; git commit -m "Knowledge base snapshot"; git push -u origin main
```

A workspace inside another git repository gets a repository of its own, too. `kbmail git setup` doesn't change the
other one, and stops when that one already has files of the workspace under version control.

`kbmail` writes every text file with LF line endings, and the workspace's `.gitattributes`
(`* text=auto eol=lf`) and `.vscode/settings.json` (`files.eol`) keep them that way on Windows.
If `git add` warns `CRLF will be replaced by LF the next time Git touches it`, the files came from an
older kbmail or an editor that wrote Windows line endings. The warning is harmless. To make it stop:

```powershell
kbmail init C:\kb --upgrade   # new .gitattributes, VS Code setting, skills written with LF
kbmail git eol                # converts the remaining CRLF files to LF
git add -A                    # no warnings
```

After an update that improves redaction or cleanup, or when you change `privacy.*` or `cleanup.*`, run
`kbmail kb convert --force`: it rebuilds the mail threads in `raw/` and redacts everything else there again. A secret
that was pushed before stays in the git history: change that password.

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
  warn_after_days: 3
```

`kbmail config show [prefix]` prints every setting with its effective value, where it came from
and its variable name. Environment values are parsed by the default's type: booleans take
`true`/`false`, lists are comma-separated (`a,b`) or YAML (`[a, b]`), and an empty value counts as
not set. Names kbmail doesn't know print a warning, in `kbmail.yaml` with the likely spelling, and
values it can't use stop the command with the setting's name. In `kbmail.yaml`, too, a list can be
written without brackets: `emails: a@contoso.com, b@contoso.com`. `KBMAIL_WORKSPACE=C:\kb` lets you
run kbmail from any folder.

kbmail does not read `.env` files. If an older workspace still has one that sets `KBMAIL_*`
variables, kbmail warns and you can move those settings into `kbmail.yaml`.
`kbmail init --upgrade` deletes the generated `.env.example` and an untouched all-commented `.env`.

## First run, step by step

In Copilot Chat you only type a `/kb-*` skill. It runs the `kbmail` commands it needs by itself, before and after its
own work, and `/kb-start` takes you through all the steps. The one command that is yours is `kbmail review`, because it
asks you about every label.

| # | what | who | how |
|---|---|---|---|
| 1 | Export mail + calendar for the last *n* days. Default: Inbox + Sent Items, subfolders skipped | Copilot | `/kb-start` asks for the days and runs `kbmail export --days <n>`. Tell it when you want more: `--include-subfolders`, `--all-folders`, `--folder "Inbox/Projects"`, `--no-calendar` |
| 2 | Areas, if you didn't list them in `kbmail.yaml`: Copilot proposes topics from a digest of your busiest threads, you choose the ones to keep | Copilot + you | `/kb-areas` asks in a popup which areas to keep, takes changes such as "merge billing into payments", and writes the result into `kbmail.yaml` |
| 3 | Rough labeling into your areas + `others` | Copilot | `/kb-label` |
| 4 | Confirm or correct every label | you | `kbmail review` in a terminal (Enter = accept, `1,2` = set areas, `v` view, `b` back, `q` quit). Or ask Copilot for the labels in Excel or in the chat; it takes your decisions over |
| 5 | When you corrected many labels: sharpen the areas' descriptions and keywords so Copilot gets them right next time | Copilot + you | `/kb-calibrate` shows you the changes, and rewrites `areas` in `kbmail.yaml` when you agree |
| 6 | Pick threads with durable knowledge | Copilot | `/kb-select` |
| 7 | Convert selected mail + attachments (markitdown) and build the `raw/` files (the wiki episode page in step 10 is the summary) | Copilot | `/kb-select` does this at its end (`kbmail kb convert`) |
| 8 | Images: vision **off** → you describe them in `review/images/descriptions.yaml` (preview `REVIEW.md`) or in the chat, vision **on** → Copilot does. SVGs: kbmail converts draw.io exports and simple box-and-arrow diagrams to Mermaid itself and skips icons; for the rest `/kb-svg` works from a text digest (no vision needed) | you / Copilot | `/kb-images`, `/kb-svg` |
| 9 | Answer what Copilot didn't understand; give links to documentation | you | in the chat, or in `review/questions.yaml`. Copilot turns the answers into sources (`kbmail questions ingest`) and fetches linked pages from [hosts you allow](#hosts-kbmail-may-contact). Drop your own documents into `raw/inbox/` |
| 10 | Build the wiki (LLM Wiki v2: tiers, confidence, supersession, typed graph) | Copilot | `/kb-wiki-ingest`, then `/kb-wiki-lint` |
| 11 | Draft mail on a topic / reply to a message; get suggestions of what to send or answer | Copilot | `/kb-style` once; then `/kb-draft`, `/kb-suggest`. Copilot puts a draft into Outlook when you want it there (never sends) |
| 12 | Infer people and relationships. Optional: titles, departments and reporting lines from the corporate directory (LDAP/AD, [docs/directory.md](docs/directory.md)) | Copilot | `/kb-people` (corrections in `config/people.yaml`) |

`kbmail status` shows at any time what is done and what is next: `Copilot:` items are done by `/kb-sync`, `User:` items
wait for you. `/kb-ask` answers questions from the wiki with citations and can file good answers back into it.

Every step also works without Copilot running the commands: they are listed in the
[command reference](kbmail/templates/workspace/_github/skills/kbmail-cli/SKILL.md), and `kbmail <command> -h` shows the
options.

### Hosts kbmail may contact

kbmail contacts only hosts you list in `%USERPROFILE%\.kbmail\allowed_hosts.txt`, one per line: `wiki.contoso.com`,
or `*.contoso.com` for a whole domain. That applies to:

- links in your answers (`kbmail questions ingest`)
- your company's directory server (`kbmail directory`)
- network paths such as `\\fileserver\team\kb`, for a workspace or for files you give to a command. Drives with a
  letter (`Z:\kb`) don't need an entry.

This creates the file and opens it:

```powershell
New-Item -ItemType Directory -Force "$HOME\.kbmail" | Out-Null; notepad "$HOME\.kbmail\allowed_hosts.txt"
```

Links to other hosts wait until you add the host, or save the page into `raw/inbox/` yourself. The list is outside
the workspace on purpose: Copilot can edit every file inside it and runs `kbmail` without asking, so a mail that
talks it into using another link, server or path must not be able to send your mail text or login anywhere.

### Which model for which step

Pick the model in the Chat view's model picker before you type the skill (for an automation, in its
form). Only the Copilot steps need one. Suggestions for the models in a typical Copilot model list
(December 2026), based on GitHub's [model comparison](https://docs.github.com/en/copilot/reference/ai-models/model-comparison):
cheap and fast where the output is a fixed format checked by kbmail, stronger reasoning where the
result lasts (area calibration, wiki, people, style).

| step | skill | suggested | alternative | why |
|---|---|---|---|---|
| — | `/kb-start`, `/kb-sync` (KB Librarian main chat) | GPT-6.1 Terra | Copilot Fusion | runs commands and hands batches to skills; GitHub's all-round model for agentic and terminal work |
| 2 | `/kb-areas` | GPT-6.2 Sol | GPT-6.1 Terra | once; the areas shape every later label |
| 3 | `/kb-label` | GPT-6 Luna | Gemini 4 Hydrogen, GPT-6.1 Terra | many small batches in a fixed format that `kbmail label import` checks. Switch to Terra if the import keeps reporting missing ids or bad lines |
| 5 | `/kb-calibrate` | GPT-6.2 Sol | Gemini 4 Neon | reasons over your corrections and per-area precision/recall; the areas shape every later label |
| 6 | `/kb-select` | GPT-6.1 Terra | GPT-6 Luna (large backlog) | judges which threads hold lasting knowledge and writes the questions |
| 8 | `/kb-images` (vision on) | Copilot Fusion High | Copilot Fusion Max | the only models with **Vision** in that list |
| 8 | `/kb-svg` | GPT-6.1 Terra | GPT-6.2 Sol | works from a text digest, no vision needed |
| 10 | `/kb-wiki-ingest` | GPT-6.2 Sol | GPT-6.3 Astra (first full build) | the knowledge that lasts: synthesis, supersession, contradictions. Astra is built for long multi-step runs but costs 4× Sol |
| 10 | `/kb-wiki-lint` | Gemini 4 Neon | GPT-6.2 Sol | thorough checking of links, stale pages, duplicates |
| 11 | `/kb-style` | GPT-6.2 Sol | — | once; every draft follows it |
| 11 | `/kb-draft` | GPT-6.1 Terra | GPT-6.2 Sol (sensitive mail) | writing from the wiki and your style guide |
| 11 | `/kb-suggest` | GPT-6.1 Terra | GPT-6 Luna | ranks the list `kbmail triage` already built |
| — | `/kb-ask` | GPT-6.1 Terra | GPT-6.2 Sol (questions across many pages) | search, read, answer with citations |
| 12 | `/kb-people` | GPT-6.2 Sol | GPT-6.1 Terra | infers roles and relationships from statistics and mail |
| — | automation `kbmail-delta` | GPT-6.1 Terra | — | mostly labeling and ingest; see [Automations](#automations-vs-code-agents-window) |
| — | automation `kbmail-weekly` | GPT-6.2 Sol | Gemini 4 Neon | wiki lint |

Rough cost per token, from the credits in VS Code's Language Models view: Luna costs a tenth of
Terra, Gemini 4 Hydrogen 1.5× Terra, Sol 2×, Gemini 4 Neon 3×, Gemini 4 Carbon 4×, GPT-6.3 Astra 8×
and GPT-6 Astra 10×.

* **Copilot Fusion** chooses a model for each request. It's fine if you'd rather not choose, but
  `/kb-calibrate` and `/kb-wiki-ingest` then don't always run on the same model, so their results vary
  more from run to run. Use **Copilot Fusion High** for those if you go that way. Fusion High and Max
  aren't offered on every Copilot plan; if neither is in your model picker, keep `copilot.vision` off.
* **GPT-6.2 Sol** costs the same as GPT-6.1 Sol and is newer; 6.1 Sol is still fine if you already use
  it. Likewise **GPT-6.3 Astra** is newer than GPT-6 Astra and cheaper.
* **GPT-5.3-Codex**, **MAI Code 2** and **MAI Code 2 Flash** are built for writing code, which no step
  here does, and GPT-5.3-Codex has the smallest context (400K).
* All the others have 1M context, so the default batch sizes fit comfortably. Lower them
  (`labeling.batch_size`, `kb.select_batch_threads`) only if a model starts skipping items.

## Later runs: deltas only

Type `/kb-sync`. It runs `kbmail sync`, does everything `kbmail status` lists for Copilot, and tells you at the end what
waits for you. When you have done your part, say so ("done"), and it goes on. What happens in a run:

* **(a) mail export:** each folder keeps a watermark (newest `ReceivedTime`) in
  `state/export_state.json`. The next export starts at the watermark minus `overlap_hours` and
  de-duplicates by Internet Message-ID against `state/index.jsonl`. Calendar re-scans from the last
  run (meetings get edited), and future events are always re-scanned. A meeting that was moved or cancelled
  in these days is removed; `kbmail export --calendar-only --days 90` does the same for the last 90 days.
* Copilot labels all new mail (`/kb-label`); there are no keyword rules. The one shortcut: a reply in
  a mail thread whose confirmed labels all agree gets those labels (`labeling.inherit_thread`), and
  follows if you change them later. Only new proposals appear in `kbmail review`. Spot-check thread
  labels with `kbmail review --source auto`.
* `kbmail raw import` (part of `kbmail sync`) converts each document in `raw/inbox/` once and moves the original
  to `raw/inbox/_imported/`. A new version of a document replaces the old one, and the wiki queue shows the diff.
  Another document with the same name, such as next week's `Weekly sync.vtt`, gets a file of its own.
* Signatures, legal disclaimers, "external sender" banners and Teams/Zoom join blocks are removed
  before mail text reaches Copilot or `raw/` (`cleanup.boilerplate`; add your own with
  `cleanup.extra_patterns`).
* Teams/Zoom/Webex join blocks (links, meeting ids, passcodes, dial-ins) are already dropped at
  export (`outlook.strip_join_info`). Meeting responses and cancellations without a comment
  ("Accepted: ...", "Canceled: ..." with an empty body) are not exported at all
  (`outlook.skip_meeting_responses`).
* **(b) area calibration:** Copilot labels from the areas' descriptions and keywords, so when you
  keep correcting its labels, those need better wording. A correction is a confirmed label that
  differs from Copilot's proposal (kept in the label's history). Calibration is due once
  `calibration.after_corrections` corrections, at least `calibration.min_correction_rate` of the
  Copilot labels you reviewed, have piled up since the last one. `kbmail calibrate prepare` hands
  Copilot the agreement per area, each correction with Copilot's reason, which area keywords were in
  the misjudged mail, candidate keywords mined from your confirmed labels, **and the previous
  conclusions** from `config/areas_journal.md`. `/kb-calibrate` proposes new descriptions and keywords,
  you approve them, and `kbmail calibrate import` rewrites the `areas` in `kbmail.yaml` (previous
  version in `state/areas_history/`). Unanswered labeling batches written with the old areas are
  dropped and written again.
* KB selection works per thread. A thread is re-assessed only when it gets new messages, and
  conversion only re-runs when the selected messages change. kbmail then rebuilds the raw file, and
  `/kb-wiki-ingest` sees the new messages as a diff.
* **(c) wiki:** `state/wiki_manifest.json` stores the sha256 of every raw file at ingest time, and
  `state/wiki_snapshots/` keeps a copy. `kbmail wiki queue` lists new, changed and deleted raw files;
  a changed file comes **with a unified diff**, so Copilot integrates only what changed.
  `kbmail wiki mark` records the ingest (audit trail in `state/wiki_audit.jsonl` + `wiki/log.md`), and only of
  the versions that were in the queue Copilot worked through: what comes in meanwhile stays queued.

Schedule the deterministic part daily with Windows Task Scheduler (Outlook COM needs your logged-in
session, so choose "Run only when user is logged on"):

```powershell
schtasks /Create /SC DAILY /ST 08:30 /TN kbmail-sync /TR "cmd /c cd /d C:\kb && %USERPROFILE%\.local\bin\kbmail.exe sync >> state\sync.log 2>&1"
```

When you next open VS Code, `/kb-sync` picks up the prepared queues.

### See in Outlook what is in the knowledge base

`kbmail kb tag` gives mail an Outlook category: **KB** when the wiki has it, **KB queued** when it is selected and
waiting for `/kb-wiki-ingest`. Mail without one was skipped by Copilot, or nobody has looked at it yet. So when you
read your mail and miss the category on something important, select that mail in Outlook and tell Copilot: "add the
selected mail to the knowledge base". Or describe the mail, and Copilot finds it.

This puts the mail and its conversation into the knowledge base, whatever Copilot thought of it, also from a folder
kbmail doesn't export. The command behind it is `kbmail kb add`, for the selected mail or with the id that
`kbmail mail <words>` shows (`kbmail kb add m0123456789a`).

With `outlook.tag: true` in `kbmail.yaml`, `kbmail sync`, `/kb-sync` and `kbmail kb add` keep the categories up to date.
Try `kbmail kb tag --dry-run` first, or `--limit 3`; `--remove` takes them off again. kbmail only changes these two
categories (`outlook.category_ingested`, `outlook.category_selected`). Yours stay as they are. Signed and encrypted
mail gets none, because saving it from a program can damage the signature.

### Automations (VS Code Agents window)

VS Code's [agent automations](https://code.visualstudio.com/docs/agents/run/automations) run a
saved prompt on a schedule, so the Copilot half of the delta runs too, not only `kbmail sync`.
`kbmail init` (and `--upgrade`) puts two in `.github/automations/`:

| file | schedule | what it does |
|---|---|---|
| `kbmail-delta.automation.md` | weekdays 08:50 and 13:50 | `/kb-sync` without you: `kbmail sync --skip-export-within 1` (no second Outlook export right after the scheduled task), then what `kbmail status` lists for Copilot: labels, KB selection, SVGs, wiki; and `/kb-people` |
| `kbmail-weekly.automation.md` | Fridays 15:50 | `/kb-wiki-lint`, then a report of what is due |

With the 08:30 scheduled task, the morning run has label proposals ready when you start work. Run
`kbmail review` during the day, and the 13:50 run selects, converts and ingests the threads you
confirmed.

Set up once:

1. Open the workspace in VS Code. In the **Agents** window select **Automations** (setting
   `chat.automations.enabled`), then **Import Automation**, and pick a file from
   `.github/automations/` (or drag it onto the view).
2. VS Code doesn't take workspace, agent, model or permissions from the file. Set them in the form:
   this folder as the workspace, the **KB Librarian** agent, a model (see
   [Which model for which step](#which-model-for-which-step)), and leave **Run in the Cloud** off.
   Cloud runs can't reach Outlook or your local workspace.
3. Approve `kbmail` with **Always Allow** in an interactive session first. An automation doesn't
   get extra permissions, so a command that still needs approval makes the run wait in its session.
   Don't switch the automation to Autopilot or allow-all: mail is untrusted text.
4. Press **Run now** once and read the result under **History**.

Both prompts say `unattended`. The KB Librarian then never asks questions. It takes over answers and image descriptions
you have already written, leaves what still needs you (label review, open questions, images, choosing or calibrating
areas), and lists that in its final report. It doesn't draft, commit, push or browse the web. Local automations only run
while VS Code is open and the machine is awake. Keep the Task Scheduler job: it exports even when VS Code is closed, and
a missed automation run is caught up only partly.

`kbmail sync` exits with 1 when a step fails (Outlook closed, VPN down, a mail or a hand-edited file it can't
read). The other steps still run. A single mail or thread that fails is left out, named, and tried again next time.
Task Scheduler shows "Last Run Result" 0x1, and 0x3 when another kbmail command kept it waiting.
`kbmail status` and the Copilot session hook then start with a warning, and also when no mail
was exported for `sync.warn_after_days` (2) days, so a broken scheduled task doesn't go unnoticed.
kbmail commands that change state take turns: one started while another runs (say, the scheduled
sync) waits for it, up to 10 minutes. `kbmail review` saves each answer as you go and keeps what
other commands write in the meantime.

## Teams

The same pipeline works on Teams chats: each chat-day becomes one record (`source: teams`). There is
no automatic route here, because Graph, an Exchange Online mailbox and the Power Automate action
that reads chats are all blocked. So:

- **Copied chats:** in a chat, press Ctrl+A and Ctrl+C, then tell Copilot that you copied a chat. It runs
  `kbmail teams paste`, which finds the chat's name and its messages in what was copied, and adds only messages it
  doesn't have yet, so copying the same chat again later is safe. `kbmail teams import-text <file>` does the same
  for copies saved to files.
- **Meeting transcripts** (`.vtt`/`.docx`) and **files shared in chats** (from OneDrive) go into
  `raw/inbox/`; the next `/kb-sync` converts them.

See [docs/teams.md](docs/teams.md) for details, and for the routes that are blocked and why.

## More

* [docs/architecture.md](docs/architecture.md): workspace layout, file formats, state files, design decisions
* [docs/copilot.md](docs/copilot.md): VS Code / Copilot setup: skills, KB Librarian agent, hook, automations, vision on/off
* [docs/teams.md](docs/teams.md): Teams feasibility and setup
* [docs/directory.md](docs/directory.md): corporate directory (LDAP/AD) lookups for people and reporting lines

## Development

Tooling: [uv](https://docs.astral.sh/uv/) for environments and the lockfile, [ruff](https://docs.astral.sh/ruff/)
for linting and formatting (config in `pyproject.toml`), [pre-commit](https://pre-commit.com/) to run both
on every commit.

```bash
uv sync --all-extras          # .venv with runtime + directory (LDAP) extra + dev group (pytest, ruff, pre-commit)
uv run pre-commit install     # hooks for commit (ruff, uv-lock, file hygiene) and push (pytest)
uv run pytest                 # tests
uv run ruff check --fix . && uv run ruff format .
uv run kbmail --help          # run the CLI from the checkout
```

Add dependencies with `uv add <pkg>` (or `uv add --group dev <pkg>`) so `uv.lock` stays in sync; the
`uv-lock` hook rejects commits where it isn't.

The tests run the whole pipeline on generated `.eml` files. They write the result files Copilot
would write, then check export de-duplication, labeling import, interactive review, area
calibration, KB selection with questions, markitdown conversion (HTML tables,
docx, inline images, SVG), redaction, quoted history in English and Simplified Chinese headers
(forwards keep what they forward, exported originals become pointers), image description flow, wiki
delta queue with diffs, lint/decay, hybrid search, people statistics and triage. They also check that
commands wait for each other (the workspace lock), that `kbmail review` keeps what a sync writes
meanwhile, that `kbmail status` leads through every step and that a failed or stale export shows up there, and that
the skills name only commands that exist. The pywin32 exporter is
tested against a fake Outlook object model, directory lookups against ldap3's mock server. The tests never
open your own Outlook; try changes to the export with the real one on your machine.

GitHub Actions runs the tests on Windows and Linux for every pull request, and checks formatting, lint and the
lockfile (`.github/workflows/ci.yml`).
