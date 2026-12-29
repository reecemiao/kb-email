# Architecture

## Principles

1. **Split by capability.** Python does what must be exact and repeatable: COM export, IDs, dedup,
   watermarks, diffs, validation, scoring, redaction. Copilot does what needs language understanding:
   labeling, area calibration, selection, wiki compilation, drafting.
2. **File contracts between them.** Every Copilot step reads a generated Markdown work file and writes
   a result in a fixed format (JSON Lines, YAML, or Markdown with required front matter). kbmail
   validates and imports it. Bad lines are reported, and a labeling or selection batch stays open until every
   item has a valid one. What nobody corrects goes back to the queue with the next `prepare`. Nothing
   depends on a particular LLM API, so the same contracts work with Copilot Chat, Copilot CLI, or any
   other agent.
3. **Deltas everywhere.** Each stage keeps its own state, so a rerun only touches new or changed items.
4. **Human in the loop where it matters.** Choosing the areas, label confirmation, area calibration, image descriptions
   without vision, answers to open questions, relationship overrides. The user decides, and Copilot runs the commands:
   all but the few that wait for input in the terminal ("Who runs the commands" in `AGENTS.md`).
5. **Private data stays in the workspace.** The tool repo holds no data. The workspace holds data,
   state and the agent customizations (skills, agent, hook).

## Settings

`DEFAULT_CONFIG` in `kbmail/workspace.py` is the single source of truth for setting names and types.
It is overlaid by `kbmail.yaml` (and `config/directory.yaml` for `directory.*`), then real `KBMAIL_*`
environment variables, and finally CLI flags (`Workspace.opt`). Variable names map nested keys with a
double underscore (`outlook.include_subfolders` → `KBMAIL_OUTLOOK__INCLUDE_SUBFOLDERS`). Values are
coerced to the default's type, those in the files as well (`read_settings`): a single value becomes a list where a list
is expected, a value that can't be meant is an error, and a name that isn't in `DEFAULT_CONFIG` a warning. Sections
whose keys the user makes up (`directory.fields`, `views`, ...) are listed in `_OWN_NAMES`. `.env` files are not read; a leftover one that still sets `KBMAIL_*`
variables triggers a warning. `KBMAIL_WORKSPACE` selects the workspace like `--workspace`.

## Workspace layout

```
kbmail.yaml                 configuration (areas, me, export defaults, vision, privacy, teams)
config/
  areas_journal.md          what each area calibration changed and why (read at the next one)
  people.yaml               relationship overrides / aliases / ignore list
data/                       kbmail-owned exports (read-only for Copilot)
  messages/outlook/YYYY-MM/<YYYYMMDD-HHMM>_<id>.md     one message, YAML front matter + body
  messages/outlook/YYYY-MM/<id>_files/                 attachments + body.html
  messages/teams/YYYY-MM/...                           one record per chat per day
  messages/teams/_raw/<chat>/<day>.json                merged raw chat messages
  calendar/YYYY-MM/<...>.md                            one event (attendees, organizer, agenda)
state/                      kbmail-owned state (JSON)
  index.jsonl               message ledger (id, thread, from/to, folder, attachments, path)
  calendar_index.jsonl
  export_state.json         per-folder watermarks (delta export)
  outlook_tags.json         categories set in Outlook by `kbmail kb tag`
  labels.json               id -> labels, status (proposed|auto|confirmed), source, confidence, history
  label_batches.json        open labeling batches
  areas_history/            kbmail.yaml areas before each calibration
  kb_selection.json         thread -> select/skip, title, topics, assessed message ids
  kb_convert.json           thread -> signature, raw target, images, hash of the rendered thread
  images.json               image registry (dedup by hash, status, description)
  people.json               relationship statistics
  directory.json            corporate directory cache (titles, managers; personal data, git-ignored)
  wiki_manifest.json        raw file -> sha256 at ingest
  wiki_snapshots/           ingested copy of each raw file (for diffs)
  wiki_graph.json           typed graph (front-matter relations + wikilinks)
  wiki_audit.jsonl          ingest/update/forget log
  runs.json                 last run + history of every step (drives "due" logic; sync.problems)
  history.json              quoted-history fingerprints per message
  .kbmail.lock(.json)       workspace lock and who holds it (see Concurrency and failures)
work/                       generated queues for Copilot
  labeling/batch_NNN.md (+ .result.jsonl)
  areas/DISCOVER.md, CALIBRATE.md (+ .result.jsonl)
  kb_select/batch_NNN.md (+ .result.jsonl)
  convert/<thread>/thread.src.md, thread.md
  wiki/QUEUE.md, LINT.md
  wiki/queues.json          file versions listed by the last queues, for `kbmail wiki mark --queue <id>`
  people/PEOPLE_DIGEST.md, triage/TRIAGE.md, style/SAMPLES.md
review/                     things for the human
  labels_review.csv         labels to confirm in Excel or in the chat (`kbmail review export-csv` / `import-csv`)
  images/                   pending images, descriptions.yaml, REVIEW.md, <id>.mmd
  questions.yaml            open questions + answers
raw/                        knowledge sources for the wiki
  email/<area>/, teams/<area>/   mail and chat threads (`kbmail kb assemble`)
  notes/                    the user's answers (authoritative)
  web/                      pages fetched from links in answers
  docs/                     user documents converted from raw/inbox/
  inbox/                    drop zone (pdf, docx, pptx, xlsx, html, ...) -> `kbmail raw import`
wiki/                       the knowledge base (SCHEMA.md, index.md, log.md, people/, projects/, ...)
drafts/                     email drafts (Markdown + front matter); `kbmail draft-outlook` -> Outlook Drafts
AGENTS.md                   always-on agent instructions (folder contract, privacy, output formats)
.github/skills/<name>/      SKILL.md per job (/kb-* commands) + bundled templates; kbmail-cli reference
.github/agents/             kb-librarian.agent.md (tools without web, handoffs)
.github/hooks/kbmail.json   sessionStart -> `kbmail hook session-start` (status as context)
.github/instructions/       raw.instructions.md, wiki.instructions.md (applyTo globs)
.github/automations/        VS Code agent automations to import (daily delta, weekly wiki lint)
.vscode/settings.json       Local harness: hooks on, auto-approves `kbmail` terminal commands; LF line endings
README.md                   workspace guide, incl. version control (what is tracked and why)
.gitignore, .gitattributes  kbmail-managed block (refreshed on upgrade) + your own rules; text is LF (eol=lf)
.githooks/pre-commit        `kbmail git check --staged` (enable: `kbmail git setup`)
```

## Identifiers

* message id `m` + sha1(Internet Message-ID or EntryID)[:11]. The same mail found in two folders is
  exported once.
* thread id `t` + sha1(ConversationID)[:11] (Outlook), chat id (Teams), or normalized subject as
  fallback.
* image id `img_` + sha256(content)[:10]. The same logo in 200 mails is one image, and images below
  `images.min_bytes` are ignored.

## Outlook export details (pywin32)

* Items are sorted by `ReceivedTime` (descending) and iteration stops at the cut-off. No
  `Items.Restrict` date strings, which are locale-dependent and a common source of bugs.
* pywin32 returns Outlook's local wall-clock times tagged as UTC. kbmail re-reads them as local time.
* Exchange senders/recipients (`EX` addresses) are resolved to SMTP via `PR_SMTP_ADDRESS` /
  `PR_SENDER_SMTP_ADDRESS` / `GetExchangeUser()`.
* HTML bodies are saved (`body.html`), so tables and inline images (`cid:`) survive conversion.
  Inline images are matched to attachments by Content-ID.
* Calendar uses `IncludeRecurrences` + `Restrict` (required for recurring series). `Restrict` takes dates as text and
  reads 01/02/2027 as 1 February with many regional settings, so its range starts and ends on a day after the 12th;
  the exact range is checked in Python, and if `Restrict` fails, all events are walked. Teams / Zoom / Webex join
  blocks are removed from agendas (see below).
* `data/calendar` mirrors Outlook. An event's id includes its start, so a moved meeting is a new event. Events in the
  exported window that Outlook doesn't have any more, or shows as cancelled, are removed. That only happens when
  the whole window could be read.
* Defaults: Inbox + Sent Items, no subfolders. `--include-subfolders`, `--all-folders` (every mail
  folder in the default store with its subfolders, except Deleted/Junk/Outbox/Drafts/Sync Issues), `--folder` (repeatable;
  `inbox`, `sent`, `Inbox/Sub/Folder`, or `\\Store Name\Folder`), `outlook.extra_folders` for archives.
* An item that can't be exported is reported and left out. The folder's watermark stays before it, so the next
  runs try it again, for up to `outlook.days`.
* Meeting responses (`IPM.Schedule.Meeting.Resp.*`, "X forwarded your meeting", subjects such as
  `Accepted:` or `已接受:` / `已拒绝:` / `暂定:`; in `.eml` files a
  `text/calendar` part with `METHOD:REPLY`) and cancellations (`IPM.Schedule.Meeting.Canceled`,
  `Canceled:` / `Cancelled:` / `已取消:`; in `.eml` files `METHOD:CANCEL`) are not exported when they
  carry no comment. Not a comment: the copied invitation (`-----Original Appointment-----` /
  `-----原始约会-----`), the meeting's join block, lines matching `outlook.boilerplate_lines`
  (classification labels such as `INTERNAL`), and a bare "Thanks" / "OK" / "Noted". A response or
  cancellation with a real comment ("Declined - on leave, please send the notes", "Moving to next
  week") is exported like any mail. Who accepted or declined is kept in the calendar export: each
  attendee has a `response` (accepted / declined / tentative / organizer) for meetings you organize.
  Responses and cancellations exported earlier are labeled `others` (source `noise`) by
  `kbmail label prepare` instead of going to Copilot, and they are left out of KB threads. Turn it
  off with `outlook.skip_meeting_responses: false`. Invitations are always exported: their subject,
  people and date say what the meeting is about even when the body is only a join block.
* Join blocks (Teams, Zoom, Webex, Google Meet: join links, meeting ids, passcodes, dial-in numbers)
  are removed from the mail and calendar text at export. A link someone pasted into a sentence is
  not a block and stays. The calendar keeps an `[online meeting join info removed]` line and
  `is_online`, and a meeting link in Location becomes the platform's name (`Zoom`). `body.html` is
  saved as Outlook has it; `kb convert` removes the block again after converting it. Turn it off
  with `outlook.strip_join_info: false`. Mail exported before is cleaned when it is rendered for
  Copilot, `review` and `raw/`.

## The knowledge base seen from Outlook

`kb.where()` says which messages are in the knowledge base. "Ingested" are those in the version of the raw file that
`kbmail wiki mark` has recorded (its snapshot), so a new mail in an ingested conversation counts as "selected" until
the wiki has it, too. `kbmail kb tag` shows both states as Outlook categories:

* Only mail whose state has changed is opened (`state/outlook_tags.json`), and only saved when its categories really
  change. Categories that aren't kbmail's are never touched, and kbmail's own are left out of the export, because
  area calibration looks for categories that predict an area.
* A mail that was moved has a new EntryID. It is looked up by its Internet Message-ID in all mail folders, and the
  index gets the new one. What isn't found, or can't be changed, is reported once and tried again when its state changes.
* Mail that is signed, encrypted or has restricted permissions is left alone: saving it through the object model can
  break the signature. When the categories of a mail can't be read, nothing is written.
* Outlook separates categories with the list separator of the Windows regional settings, not always with a comma.

`kbmail kb add` selects a mail on the user's word: it goes to `kb_selection.json` like a decision by Copilot, with its id
under `added`. When the conversation goes on, Copilot assesses it again, but can't drop what the user has added.

## What is next: `kbmail status`

The "Next" list is worked out from the state files each time. Copilot follows it in `/kb-sync`, so every item says whose
it is: `Copilot:` names the skill or command it runs, `User:` what only the user knows or decides, and `WARNING:` (first)
what is broken. Two rules keep a run from stopping early or never ending:

* What is left to do is counted with the same code the commands use. `kb.status()` lists a thread as `to_convert` only
  when `kb convert` would do something for it, and `questions.counts()` counts an answer as soon as it is in the file,
  whatever its `status` says.
* An item goes away once it is done. A thread that waits for the description of an image is an item for whoever
  describes the image, not one for `kb convert`. An image Copilot can't read gets a description that says so and a
  question to the user: left empty, it would hold up its thread and come back in every run.

`review/questions.yaml` and `review/images/descriptions.yaml` are edited by hand. A typo there is a warning with the
line, and the other items are still listed. Answers are read as the text that was typed (`answer: No` is an answer), and
an entry added by hand gets the `id` and `status` it lacks.

`review/labels_review.csv` is the way to confirm labels without the terminal. `kbmail review export-csv` keeps the
decisions that are already in it, and `import-csv` takes an "ok" only for the label the user saw: when the proposal has
changed since, it is reported. Importing the same list again changes nothing.

## Labeling and area calibration

Labels have a status: `proposed` (Copilot), `auto` (the thread, or a meeting response without a
comment), `confirmed` (you). Confirmed labels are never overwritten. There are no keyword rules:
every message that is not `auto` goes to Copilot, which labels it from the area list in the batch
file (each area's name, description and keywords from `kbmail.yaml`). Workspaces from before this
change still hold `auto` labels with source `rule`; `kbmail label prepare` sends that mail to Copilot.

Thread labels (`labeling.inherit_thread`, on by default): before `kbmail label prepare` writes batches,
unlabeled mail in a thread whose confirmed labels all agree gets those labels (`auto`, source
`thread`). Only threads with a real conversation id count (Outlook ConversationID, `References` in
`.eml`): grouping by subject alone can join unrelated mail, and a Teams chat covers many topics over
its days. Copilot proposals are left alone. Thread labels are recomputed on every
run: they follow when you change the confirmed labels, and go back to the Copilot queue when the
thread's confirmed labels stop agreeing.

Area calibration (`kbmail/calibrate.py`) measures the area list by your review. When you confirm a
label, the label's `history` keeps Copilot's proposal (labels, confidence, reason). A confirmed label
that differs from it is a correction. Only proposals made after the last calibration count, so each
calibration is judged by its own results. It is due when `calibration.after_corrections` corrections
make up at least `calibration.min_correction_rate` of those reviewed proposals. `kbmail calibrate
prepare` writes `work/areas/CALIBRATE.md`: agreement per area (agreed / proposed wrongly / missed,
precision, recall), each correction with Copilot's reason and the area keywords found in the text it
saw, a per-keyword table (in how many reviewed messages it appears, how many truly belong to the
area, how often it came with a wrong proposal), candidate keywords mined from all confirmed labels
(subject words, sender and participant domains, categories with support >= 3 and purity >= 0.8),
and the tail of `config/areas_journal.md`. `/kb-calibrate` writes one JSON line per changed area. `kbmail
calibrate import` validates all lines before changing anything, snapshots the old areas to
`state/areas_history/`, rewrites only the `areas` block of `kbmail.yaml`, appends a journal entry,
drops unanswered labeling batches that carry the old area list (`kbmail areas pick` does, too), and (with
`--requeue`) sends unreviewed Copilot proposals back to the queue. Thread labels never count, being copies
of your own decisions.

## Boilerplate cleanup

`kbmail/noise.py` `strip_boilerplate()` runs on mail text before it goes into labeling and selection
batches, `kbmail review`, and the converted thread (so into `raw/`). It removes:
- the signature block after a closing ("Best regards,", "Thanks, Sarah", an RFC 3676 `-- ` line),
  keeping the closing and the name;
- the lines of legal disclaimers, "this email originated from outside the organization" banners and "consider the
  environment before printing" (plain-text mail often has no blank lines, so the paragraph around them may be the
  whole mail), and any paragraph matching `cleanup.extra_patterns`;
- Teams / Zoom / Webex / Google Meet join blocks (join links, meeting ids, passcodes, dial-in numbers),
  including company templates that start with "Host:" / "Meeting ID:" fields rather than a "Join"
  line, in Outlook's text form and in Markdown tables converted from `body.html`;
- whole lines matching `outlook.boilerplate_lines` (classification labels).

Each part between quoted-history markers is cleaned on its own. It errs on the side of keeping
text: a closing on the first line ("Thanks! Here is ...") is content, and the block after a closing
is kept when it has a sentence, a question, a list, a P.S., a line over 100 characters, or more than 10 lines. A
disclaimer needs two phrases of a legal footer: "please treat this email as confidential: ..." is content, and so is
"Join the meeting on Friday: ...". Turn it off with
`cleanup.boilerplate: false`.

## Quoted history (replies and forwards)

`kbmail/history.py` splits every body into its own text and the quoted messages below it: Outlook
`From/Sent/To/Cc/Subject` blocks (English or Simplified Chinese clients:
`发件人/发送时间/收件人/抄送/主题`, with `:` or the full-width `：`; also on one line, as HTML mail
renders them), `-----Original Message-----` / `-----原始邮件-----`, and `On ... wrote:` /
`... 写道:`, also when the mail program has wrapped that line. A quote marked with `>` ends where the marks end, so an
answer below it is the sender's own text. Answers between quoted lines stay where they are, together with these
lines, and so does quoted text that no known header introduces.

For each quoted message it checks whether that message is exported on its own. A match needs three things:
- **sender:** the same e-mail address, or the same name in any order ("MORGAN, Alex" = "Alex MORGAN");
- **time:** the quoted time ("30 July 2026 15:48", "Thursday, July 30, 2026 3:48 PM",
  "2026年7月30日 星期四 下午3:48") is the exported
  message's time in some time zone (whole or half hours, a few minutes' tolerance). A copy from
  another day never matches;
- **text:** the exported message's own text is found in the quote (letters and digits only, so line
  wrapping, markdown and links don't matter).

`state/history.json` keeps a small fingerprint per message (rebuilt for new or changed messages only).
Wherever mail text is shown (labeling batches, `kbmail review`, `kbmail mail`, `kbmail show`,
KB selection and conversion), a message is its own text, plus quoted messages that are not exported,
as `--- quoted: sender | date | subject ---` blocks, plus a one-line pointer for those that are. A
forward that says only "FYI" therefore carries what it forwards. Within a thread, the same quoted
text is shown once. KB conversion counts a quote as "exported" only when the original is converted
in the same thread, so nothing is lost when Copilot drops messages from a selection. If the time or
the text doesn't fit, the quote is kept: duplicated text is cheaper than lost text. Replies also
record who was added compared with the message they answer (`[added to the conversation here: ...]`).
`kbmail history` reports counts and `kbmail history show <id>` explains one message.

## KB conversion

For each selected thread: HTML body → Markdown (markitdown); quoted history handled as below;
attachments converted with markitdown (docx, pptx,
xlsx, pdf, msg, html, ...); images inside docx/pptx/xlsx are extracted from the zip media folder;
images and SVGs are registered and replaced by markers; secrets are redacted (`privacy.*`). Pending
SVGs then go through `svg2mermaid`, which tries three things in order: the draw.io model when present
(exact), then geometry for simple diagrams, and otherwise a digest for Copilot. `.svgz` is
decompressed. Embedded `data:` images are extracted into the image registry, and an SVG counts as
resolved only when those are too.
`thread.md` is re-rendered whenever image descriptions change. A thread is "assembled" when its raw
file's front matter carries the current `source_version`.

Raw files are built by kbmail alone; no Copilot step sits between selection and the wiki.
`kbmail kb assemble` (run by `kb convert` and after `images import`) writes the front matter (title
and topics from `/kb-select`, thread, `source_version`, areas, period, participants, message ids), a
`<!-- kbmail: ... -->` line, and `## Conversation` built from `thread.md`. There, each message becomes
a `###` entry, attachments are `####` and their headings are pushed below them, and pointers to text
already in the thread are left out. A code block that a mail leaves open ends with that mail, and a
line in a mail that looks like one of kbmail's own headings gets a backslash. A thread waits until all
its images are described. A raw file is rebuilt when the thread gets new messages, or when its rendered
text changes (an image description or Mermaid diagram added or fixed); `kb_convert.json` keeps a hash of
the rendered thread for that. A new value of `kb.LAYOUT` has all of them rebuilt once.

After a restore from git, the export only has recent mail. When a raw file has messages that aren't exported here,
its text is kept word for word and new messages are added below it (`kept` in `kb_convert.json`). Once the older
mail is exported too, the file is built from the mail again.

The summary, key points and action items of a thread live on its wiki episode page, written by
`/kb-wiki-ingest`. Earlier versions also had Copilot write them into the raw file (`/kb-format`), so
every thread was read in full twice. Raw files from those versions keep that summary until their thread
changes; then it is dropped, and the wiki diff shows it as removed lines above `## Conversation`.
`kbmail kb assemble --force` rebuilds them all at once.

markitdown runs with content sniffing (magika/onnxruntime) off unless `convert.sniff_content` is
true. The extension is always known, and onnxruntime crashes where security software has loaded an
old `msvcp140.dll`. Conversion runs (`kb convert`, `raw import`, link fetching) enable faulthandler and
record the file in progress in `state/convert_crash.json`. A native crash leaves that entry
behind, and later runs skip the file. `kb convert` saves `kb_convert.json` after every thread, so a
crash loses at most the thread in progress.

## Wiki (LLM Wiki v2)

`wiki/SCHEMA.md` is the contract: page types, memory tiers (episodic → semantic → procedural), front
matter with `confidence`, `decay`, `last_confirmed`, `sources`, typed `relations`, claim-level
citations, supersession instead of overwrite, and the ingest/query/lint operations. kbmail provides:

* **delta ingest queue** with diffs (manifest + snapshots). A queue has an id, and `kbmail wiki mark --queue <id>` only
  marks files that are still as that queue listed them. A sync may write new files and a new queue while Copilot
  works through the old one; without the id they would count as ingested although nobody has read them.
* **lint**: required front matter, broken links/relations, missing sources, orphans, pages missing
  from the index, supersession without `superseded_by`, and **stale pages**.
  Effective confidence = `confidence × 0.5^(age / half-life)` with half-lives per `decay` class
  (`wiki.half_life_days`)
* **hybrid search**: BM25 plus one-hop graph expansion, combined with reciprocal rank fusion and down-weighted by
  effective confidence and supersession
* **graph** from relations and wikilinks, with Mermaid neighbourhood rendering (`kbmail wiki graph --page ...`)
* **audit trail** (`state/wiki_audit.jsonl`) next to the human-readable `wiki/log.md`

Vector search is intentionally left out to avoid an embedding service. The search function is the
place to add one (e.g. a local sentence-transformers index) if the wiki grows past a few hundred pages.

## Concurrency and failures

* State files are read, changed and written back whole, so two commands at once would drop each
  other's changes. Every command that changes state holds an OS file lock on `state/.kbmail.lock`
  (flock / msvcrt, released by the OS even after a crash; `state/.kbmail.lock.json` names the
  holder). Others wait up to 10 minutes, then exit with 3. Read-only commands (`status`, `show`,
  `mail`, `wiki search`, the session hook, ...) never wait.
* The interactive `kbmail review` doesn't hold the lock for the whole session. Each answer is
  written under the lock into a fresh copy of `labels.json`, so thread labels and Copilot proposals
  written meanwhile are kept, and the user's confirmations are never overwritten.
* Every step of `kbmail sync` runs on its own: a failed one is recorded in `state/runs.json` (`sync.problems`),
  the others still run, and the exit code is 1. In the export and in KB conversion, one damaged mail or
  attachment is left out and reported, not the whole run. `kbmail status` lists the problems first, plus a warning
  when the last mail export is
  older than `sync.warn_after_days`. "Outlook not available" (not Windows) is not a failure.
* JSON and YAML state is written to a temporary file and renamed, so a crash never leaves a
  half-written file. Windows refuses that while a virus scanner, a backup client or another kbmail
  command has the file open; kbmail then tries again for about five seconds, for reading as well.

## Privacy

* Redaction before raw/: passwords and PINs (`password: x`, `Password is x2`, `PW: x`,
  `Password=x;` in connection strings), API keys/tokens (AWS, GitHub, Slack,
  OpenAI-style, Bearer, HTTP Basic), credentials in URLs (`https://user:x@host`), Azure `AccountKey`
  and SAS `sig=`, JWTs, private keys, card numbers, plus your own `privacy.extra_patterns`. Names count with a prefix
  (`DB_PASSWORD`, `adminPassword`), quotes or emphasis (`"password": "x"`, `**Password:** x`), a full-width colon,
  as 密码, and in tables: the cell after "Password" and the column below it. Everything Copilot reads in `work/`
  (batches, digests, triage, writing samples) is redacted the same way. `kbmail git check` looks for the same
  patterns, but not at text that is redacted already. A card number must pass the Luhn check, start
  with an issuer prefix, and be written in groups (`4111 1111 1111 1111`) or follow a word such as
  "card": a bare run of digits passes the Luhn check one time in ten, and order or
  tracking numbers are knowledge worth keeping. After "is", only a value with a digit or
  symbol counts as a password, so "the password is required" keeps its text.
* Copilot instructions forbid sending content to external services and storing non-work personal data.
* `kbmail` never sends mail. `draft-outlook` only saves to Drafts, and `kb tag` changes nothing but kbmail's own two
  categories.
* `kbmail questions ingest` and `kbmail directory` contact only hosts in `~/.kbmail/allowed_hosts.txt`
  (`kbmail/hosts.py`). Redirects are checked too, and LDAP referrals are not followed. The list can't be a setting,
  because Copilot can edit everything in the workspace.
* Windows contacts a server as soon as a program looks at `\\server\share`, and may offer it your login. So network
  paths need their server on the same list: `main()` checks the arguments in `PATH_ARGS`, `Workspace.find()` the
  workspace, and `Workspace.path()` absolute paths from state files and front matter. New arguments that name files
  belong in `PATH_ARGS`; a test fails for one that isn't classified.
