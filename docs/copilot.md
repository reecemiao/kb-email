# VS Code / Copilot setup

Targets the current VS Code with GitHub Copilot (customization docs as of November 2026). The
workspace uses the portable formats, so the same files work in the **Local** and **Copilot** agent
harnesses, in GitHub Copilot CLI, and largely in other skills-compatible agents. The few
differences between the harnesses are listed under [Copilot harness](#copilot-harness).

## What `kbmail init` puts in the workspace

| file | role | notes |
|---|---|---|
| `AGENTS.md` | always-on instructions: folder contract, privacy, output formats, who runs which command | cross-agent format, read by Local and Copilot harnesses |
| `.github/skills/kb-*/SKILL.md` | one [agent skill](https://agentskills.io) per job, usable as `/kb-*` commands | the model also loads a skill on its own when the description matches the request |
| `.github/skills/*/…` resources | `draft-template.md` | loaded only when the skill reaches that step |
| `.github/skills/kbmail-cli/` | CLI reference | `user-invocable: false`: hidden from `/`, loaded when the model needs a command |
| `.github/agents/kb-librarian.agent.md` | **KB Librarian** custom agent | tools `read, edit, search, execute, todo, agent, askQuestions, ask_user`, **no `web`**; handoff buttons (Local) for sync, wiki update, what needs a reply |
| `.github/hooks/kbmail.json` | `sessionStart` hook → `kbmail hook session-start` | injects `kbmail status` (counts + ordered next actions, warnings about failed or stale exports first) as context; fails open. Not run by the Copilot harness yet, see [Copilot harness](#copilot-harness) |
| `.github/instructions/*.instructions.md` | `applyTo: raw/**` / `wiki/**` rules | attached automatically when those files are edited |
| `.github/automations/*.automation.md` | VS Code agent automations: daily delta run, weekly wiki upkeep | imported once in the Agents window, see [Automations](#automations) |
| `.vscode/settings.json` | `chat.useHooks` (Local), terminal auto-approve for `kbmail` (Local), `files.eol` LF | remove the auto-approve entry to confirm every command |

`kbmail init <folder> --upgrade` refreshes all of these after you update the tool. It never touches
`kbmail.yaml`, `config/*` or your wiki pages. It also removes the files from earlier versions
(`.github/prompts/kb-*.prompt.md`, `.github/copilot-instructions.md`, the `kb-format` skill) when they
are unmodified.
Use **Chat: Open Customizations** to see everything VS Code loaded. Right-click in the Chat view →
**Diagnostics** shows load errors.

## Skills

You type a skill, and Copilot runs the `kbmail` commands it needs. The last column is what remains for you.

| skill | purpose | Copilot runs `kbmail …` | you |
|---|---|---|---|
| `/kb-start` | guided first run (manual only: `disable-model-invocation`) | `export` or `import-eml`, `teams paste`, `questions ingest`, `raw import`, and the skills below | give your addresses and settings; say when you are done with a step |
| `/kb-sync` | delta run: everything `kbmail status` lists for Copilot | `sync`, `status`, `kb tag`, and the skills below | what `status` lists for `User:`; then say "done" |
| `/kb-areas` | propose areas from a mail digest | `areas discover`, `areas import`, `areas pick` | choose or change them in a popup |
| `/kb-label` | label mail and chats | `label prepare`, `label import`, `review export-csv`, `review import-csv` | confirm the labels: `kbmail review`, in Excel or in the chat |
| `/kb-calibrate` | sharpen area descriptions and keywords from your label corrections | `calibrate prepare`, `calibrate import` | agree to the changes |
| `/kb-select` | choose KB threads, raise questions | `kb prepare`, `kb import`, `kb convert`; `kb add` for a mail you want in | answer the questions |
| `/kb-images` | describe images | `images import` | with vision off, describe them in `descriptions.yaml` or in the chat |
| `/kb-svg` | SVGs kbmail could not convert itself → Mermaid or description, from text digests (no vision needed) | `images svg`, `images import` | |
| `/kb-wiki-ingest` | delta ingest into the wiki per `SCHEMA.md` | `wiki queue`, `wiki mark`, `wiki lint` | |
| `/kb-wiki-lint` | self-healing: links, stale pages, contradictions, duplicates | `wiki lint` | decide where it is unsure |
| `/kb-ask` | answer from the wiki with citations; crystallize good answers | `wiki search`, `mail`, `show` | |
| `/kb-people` | relationship inference → `wiki/people/` | `people build`, `people mark` | |
| `/kb-style` | learn your writing style from Sent Items | `style` | |
| `/kb-draft` | draft a new mail or a reply | `show`, `mail`, `wiki search`, `draft-outlook` | check it, and send it yourself |
| `/kb-suggest` | what to send/answer now | `triage` | choose what to draft |

Only the commands that wait for input in the terminal are yours: `kbmail review`, and if you like them better than the
files, `kbmail questions answer` and `kbmail images describe`. Copilot never confirms a label itself, because area
calibration measures it against your decisions.

Skills replaced the earlier prompt files because prompt files only run in the Local harness, while
skills work in every harness, appear as slash commands, and load their resources only when needed.

## Copilot harness

VS Code's **Copilot** harness (the Copilot SDK runtime that Copilot CLI also uses) replaces the
deprecated **Local** harness, which is removed in February 2027. It loads `AGENTS.md`, the skills, the
KB Librarian agent and the instructions files from the workspace. Four things differ from Local:

| what | Local | Copilot harness | what kbmail does |
|---|---|---|---|
| session-start hook | runs `.github/hooks/kbmail.json` | repository `sessionStart` hooks currently don't fire ([copilot-cli#1730](https://github.com/github/copilot-cli/issues/1730)) | without the hook's status block, AGENTS.md and the KB Librarian run `kbmail status` as their first step. `/kb-start` and `/kb-sync` get the status from their own commands either way |
| `kbmail` auto-approve | `chat.tools.terminal.autoApprove` in `.vscode/settings.json` | workspace settings aren't applied; your **user** settings are | choose **Always Allow** for the `kbmail` prefix at the first prompt. VS Code saves it to your user settings, and later sessions don't ask |
| handoff buttons | shown under the KB Librarian's replies | not supported | type `/kb-sync`, `/kb-wiki-ingest` or `/kb-suggest` instead |
| popup questions (`/kb-areas`) | tool `askQuestions` | tool `ask_user`; a custom agent gets only the tools its file lists ([copilot-cli#1898](https://github.com/github/copilot-cli/issues/1898)) | the KB Librarian lists both names. Without the tool, it asks the same question in the chat |

`kbmail hook session-start` prints both output shapes: a top-level `additionalContext` (Copilot
harness, Copilot CLI) and `hookSpecificOutput.additionalContext` (Local). Once the runtime runs
repository hooks, the Copilot harness picks the status up with no change to the workspace.
A quick check: if the KB Librarian's first step in a new session is `kbmail status`, the hook didn't
run there.

## Typical session

1. Open the workspace and pick **KB Librarian** in the agent picker. The session-start hook has
   already given it the workspace state (in the Copilot harness, its first step is `kbmail status`).
2. Type `/kb-sync` (or just "sync"). The agent runs `kbmail sync` and does every `Copilot:` item of `kbmail status`,
   with all the commands that belong to it. With several batches it hands each one to a subagent, so the main
   conversation stays small.
3. At the end it says in one message what waits for you: labels to confirm, open questions, images to describe. Answer
   questions right there in the chat, and run `kbmail review` in a terminal for the labels.
4. Say "done" (or use the **Continue the sync** handoff button in the Local harness). It checks `kbmail status`
   and goes on: the labels you confirmed lead to KB selection, conversion and the wiki.

## Vision on or off

Set `copilot.vision` in `kbmail.yaml` (or `KBMAIL_COPILOT__VISION`).

* **Off** (common in enterprises): images are copied to `review/images/`, de-duplicated and filtered
  by size. `review/images/REVIEW.md` shows them in the Markdown preview next to their context. You
  write descriptions in `descriptions.yaml`, or tell Copilot in the chat what an image shows. Mark irrelevant ones with
  `skip: true`. `/kb-images` and `/kb-sync` import what you have written.
* **On:** `/kb-images` lets Copilot fill the same YAML.
* **SVG either way, without vision:**
  1. `kbmail` converts what it can itself (`kbmail/svg2mermaid.py`). draw.io/diagrams.net exports
     carry their compressed diagram model, which is unpacked and converted exactly. Simple
     box-and-arrow drawings (boxes with text, connectors whose ends touch boxes, arrow markers or
     arrowhead shapes) are converted from their geometry. Icons are skipped. SVGs that only wrap a
     PNG/JPEG have the image extracted, and it goes through the normal image flow.
  2. For everything else (charts, tables, dense drawings), kbmail writes a **digest**
     `review/images/<id>.svg.md`: texts in reading order, shapes with coordinates and their text,
     connectors and what they touch, embedded images, and a draft Mermaid. `/kb-svg` works from the
     digest, never from the raw SVG. Raw SVGs can be huge or minified, and with vision disabled they
     may be treated as images, so Copilot can't use them.
  3. Results land in `review/images/<id>.mmd` (Mermaid) or the YAML description. Mermaid is easier
     for an LLM to use later than a picture. `kbmail svg2mermaid <file> [--digest]` runs the same
     converter on any file; exit code 3 means too complex.

A thread gets its raw file only when all its images are described, skipped or converted, so the
knowledge base never contains silent "[image]" holes.

## Permissions and privacy

* Keep **Manual permissions** (the default) and auto-approve only `kbmail`: the workspace settings
  rule (Local), or **Always Allow** for `kbmail` at the first prompt (Copilot harness). Avoid
  **Allow all** / **Autopilot** on a mailbox workspace unless you trust every input: mail content is
  untrusted text and could carry prompt-injection attempts. Autopilot also answers questions in your place;
  the skills are told not to take that as your choice, so such a step stays open.
* The KB Librarian has no web tools. `kbmail` itself fetches only links in `review/questions.yaml`, and only from
  hosts you list in `~/.kbmail/allowed_hosts.txt`. Copilot can edit the first file but not the second one without
  your approval. The server for `kbmail directory` and servers in network paths (`\\server\share`) have to be on the
  same list.
* If your organization enables agent sandboxing, allow the workspace folder for terminal commands. Outside
  it, `kbmail` only uses Outlook, `~/.kbmail/`, files named in a command, and the hosts you allow.

## Model and context tips

* Use a strong model for `/kb-calibrate`, `/kb-wiki-ingest` and `/kb-people`. A fast model is fine for
  `/kb-label`, and a general-purpose one for `/kb-select`. The README has a
  [table per step](../README.md#which-model-for-which-step). A custom agent or handoff can pin a
  model if you want it fixed.
* kbmail keeps what Copilot reads and writes small:
  - Replies in a mail thread whose confirmed labels agree are labeled without Copilot (`labeling.inherit_thread`).
  - Signatures, disclaimers, "external sender" banners and Teams/Zoom join blocks are removed before any
    batch or raw file is written (`cleanup.boilerplate`, extra patterns in `cleanup.extra_patterns`).
  - Raw files are built by kbmail alone (front matter + the converted conversation and attachments).
    Copilot reads a thread once, in `/kb-wiki-ingest`, and its episode page holds the summary, key
    points and action items. For an updated thread the wiki queue shows only the diff.
* Batch sizes (`labeling.batch_size`, `kb.select_batch_threads`) keep each file within a comfortable
  context size. Lower them if Copilot starts skipping items. The importers report missing ids, and
  the batch stays open until they are corrected. What nobody corrects returns to the queue.
* Experimental: `context: fork` in a skill's frontmatter runs it in its own subagent context (needs
  `github.copilot.chat.skillTool.enabled`). This can help for `kb-label` / `kb-select` on large
  backlogs.

## Automations

VS Code's [agent automations](https://code.visualstudio.com/docs/agents/run/automations) (Agents
window → **Automations**) run a saved prompt on a schedule. kbmail ships two in
`.github/automations/`, in the format VS Code imports and exports (`.automation.md`: YAML
frontmatter with `version`, `id`, `name`, `description`, `schedule`, then the prompt):

| file | schedule | prompt |
|---|---|---|
| `kbmail-delta.automation.md` | `50 8,13 * * MON-FRI` | `/kb-sync unattended`: `kbmail sync --skip-export-within 1`, then the `Copilot:` items of `kbmail status` (label, select + convert, SVG, wiki ingest), people |
| `kbmail-weekly.automation.md` | `50 15 * * FRI` | `/kb-wiki-lint unattended`, then a status report |

How they fit the delta process:

* The Task Scheduler job (08:30) exports mail even when VS Code is closed. The 08:50 run sees that
  export is under an hour old and skips Outlook (`--skip-export-within 1`, or
  `sync.skip_export_within_hours` in `kbmail.yaml`). Without the scheduled task, the automation
  exports itself.
* The morning run leaves label proposals for `kbmail review`. The 13:50 run then selects, converts
  and ingests the threads you confirmed in between.
* `unattended` in the prompt switches the KB Librarian and `/kb-sync` to their unattended rules: no
  questions, no waiting, no drafts, commits, pushes or browsing. Answers and image descriptions you have already
  written are taken over (links in answers only from hosts you allow, as always). What still needs you (label review,
  open questions, images without vision, `/kb-areas`, `/kb-calibrate`) is listed in the final report, which you read
  in the automation's **History**.

What the files can't carry, and what to choose in the form after **Import Automation**:

* **Workspace:** this folder. **Agent:** KB Librarian. **Model:** see the
  [README table](../README.md#which-model-for-which-step). Exported and imported files hold only
  the name, prompt and schedule.
* **Local, not cloud:** cloud automations run on GitHub against a repository. They can't reach
  Outlook or the local workspace, and they don't use custom agents.
* **Permissions:** the run has the agent's normal permissions. Approve `kbmail` with
  **Always Allow** in an interactive session first. A command that still needs approval makes the run
  wait in its session. Don't use Autopilot or allow-all for these runs: mail is untrusted text and may
  carry prompt-injection attempts, and nobody is watching.
* **Availability:** local automations run only while VS Code (or the Agent Host) is running and the
  machine is awake. A missed occurrence may be caught up, but not every one is replayed.

To change a schedule, edit it in the Automations view. `kbmail init --upgrade` refreshes the files
in `.github/automations/`, but an automation you already imported keeps its own copy, so import
again after an upgrade if a prompt changed.

### Copilot CLI and SDK

The same skills and file contracts work in GitHub Copilot CLI. For example, after a scheduled
`kbmail sync` that exited with 0 (1 means an export step failed, 3 that another kbmail command was
running), a non-interactive Copilot CLI run can execute `/kb-sync unattended` with tool permissions
limited to `kbmail` and file edits in the workspace. The GitHub Copilot SDK can drive the same loop
from Python. Check your organization's Copilot policies first, and keep the human steps
(`kbmail review`, images, questions) interactive.
