---
name: "kbmail-cli"
description: "Reference for the kbmail command-line tool used in this workspace (export, labeling, review, area calibration, KB selection and conversion, images, questions, wiki bookkeeping, people, triage, drafts, Teams, settings). Use when you need the exact command or options for a kbmail step."
user-invocable: false
---
# kbmail CLI reference

You run these commands yourself, all but the ones marked *(user)*: those wait for input in the terminal, so the user
runs them. Run commands from the workspace folder (or set `KBMAIL_WORKSPACE`). Every option without a value
falls back to a setting (`kbmail config show` lists them with their `KBMAIL_*` names). Add `-h` to
any command for details.

Exit codes: `0` ok, `1` the step failed or is incomplete (for `sync`: at least one step; the others still ran, and
`kbmail status` shows the warning), `2` no workspace, a bad setting or a network path whose server the user hasn't allowed, `3` another kbmail command
(often the scheduled `kbmail sync`) held the workspace for 10 minutes: tell the user and retry later.
Exception: for `kbmail svg2mermaid`, `3` means "too complex" (it never waits for other commands).
Commands that change state wait for each other, so never run two kbmail commands in parallel.

## State and settings

| command | what it does |
|---|---|
| `kbmail status [--json]` | counts, last runs, and the ordered "Next" list: `Copilot:` items are yours, `User:` items the user's |
| `kbmail config show [prefix]` | effective settings, their source (default / kbmail.yaml / environment) and variable name |
| `kbmail sync [--no-export] [--skip-export-within HOURS]` | delta run of every deterministic step, then status; `--skip-export-within` skips Outlook when the last export is more recent |
| `kbmail hook session-start` | JSON status context for the session-start hook (used by `.github/hooks/kbmail.json`) |
| `kbmail init [path] [--upgrade]` | create a workspace, or refresh skills/agents/schema in it |
| `kbmail git setup` / `kbmail git check [--staged]` / `kbmail git eol` | git init + pre-commit check / list problems (raw exports, tokens, secrets) before a commit / convert CRLF to LF in tracked text files |

## Getting mail in

| command | what it does |
|---|---|
| `kbmail export [--days N] [--include-subfolders] [--all-folders] [--folder F]... [--no-calendar] [--calendar-only] [--force]` | Outlook mail + calendar (Windows); delta by default. Meetings moved or cancelled in the exported days are removed from the calendar |
| `kbmail import-eml <file-or-folder>...` | import saved .eml files; one that can't be read is named and left out |
| `kbmail teams paste [--title T] [--dry-run]` | import the Teams chat on the clipboard (Ctrl+A, Ctrl+C in the chat); adds only messages not imported yet |
| `kbmail teams import-text <file.txt>... [--title T] [--dry-run]` | the same for copied chats saved to text files |

## Reading mail

| command | what it does |
|---|---|
| `kbmail show <message-or-thread-id> [--thread] [--full]` | print a message or whole thread: own text + quoted mail that is not exported elsewhere (`--full` = raw body) |
| `kbmail mail <query> [-n N] [--area A]` | BM25 search over exported mail |
| `kbmail history [status]` / `kbmail history show <message-id>` | quoted mail inside replies/forwards: which quoted messages are already exported (shown as a pointer) and which are kept as text |

## Areas and labeling

| command | what it does |
|---|---|
| `kbmail areas discover [--threads N]` | write `work/areas/DISCOVER.md`, a thread digest Copilot proposes areas from (`/kb-areas`) |
| `kbmail areas import` / `kbmail areas list` | validate and number `work/areas/proposals.result.jsonl` / show the proposals |
| `kbmail areas pick <names>... [--all] [--replace]` | write the proposals the user chose (`/kb-areas` asks them) into `kbmail.yaml` `areas` (added to the existing ones unless `--replace`) |
| `kbmail calibrate [status]` | agreement between Copilot's labels and the user's review since the last calibration; is one due? |
| `kbmail calibrate prepare` | write `work/areas/CALIBRATE.md`: corrections, keyword evidence, candidate keywords (`/kb-calibrate`) |
| `kbmail calibrate import [--note "..."] [--requeue]` | apply `work/areas/calibrate.result.jsonl` to `kbmail.yaml` `areas` (snapshot in `state/areas_history/`, entry in `config/areas_journal.md`); `--requeue` relabels unreviewed proposals |
| `kbmail label prepare [--batch-size N] [--limit N]` | label replies like their confirmed thread, then write `work/labeling/batch_NNN.md` for the rest; running it again only adds what is new (`/kb-label`) |
| `kbmail label import` | validate and import `*.result.jsonl`; a batch stays open until every message has a valid line |
| `kbmail label counts` | label counts by status |
| `kbmail review [--source proposed\|auto\|all] [--area A] [--order confidence\|date] [--accept-above X]` | *(user)* confirm labels one by one |
| `kbmail review export-csv` / `kbmail review import-csv` | the same without a terminal: write the labels to confirm to `review/labels_review.csv` (decisions already in it are kept) / take over the column `decision`. It holds only what the user decided |

## Knowledge base

| command | what it does |
|---|---|
| `kbmail kb prepare [--batch-threads N]` | write `work/kb_select/batch_NNN.md` for threads needing assessment; running it again only adds what is new (`/kb-select`) |
| `kbmail kb import` | import selection results (questions go to `review/questions.yaml`); a batch stays open until every thread has a valid line |
| `kbmail kb add [<message-or-thread-id>...]` | the user puts mail into the knowledge base that was skipped or not assessed yet: selects its conversation and converts it, then `/kb-wiki-ingest` takes it over. Without an id: the mail selected in Outlook. Only when the user asks for it; what they add stays selected |
| `kbmail kb tag [--dry-run] [--limit N] [--remove]` | show in Outlook which mail is in the knowledge base, with the categories `KB` (in the wiki) and `KB queued` (selected); other categories stay |
| `kbmail kb convert [--force]` | markitdown conversion + images + boilerplate cleanup + redaction into `work/convert/`; `--force` applies changed cleanup or privacy settings to everything already in `raw/` |
| `kbmail kb assemble [--force]` | build `raw/` files from the converted mail (run by `kb convert` and `images import`); `--force` rebuilds all |
| `kbmail kb status` | counts |
| `kbmail images import` / `status` / `review` | take over what `review/images/descriptions.yaml` and the `.mmd` files say, and build the raw files that waited for it / counts / refresh the files in `review/images/` |
| `kbmail images describe` | *(user)* describe the pending images one by one |
| `kbmail images svg [--force]` | auto-convert pending SVGs (simple diagrams → `.mmd`, icons skipped, complex → `<id>.svg.md` digest) |
| `kbmail svg2mermaid <file.svg> [-o out] [--digest]` | convert one SVG/.svgz; exit 0 = Mermaid, 3 = too complex (prints the digest) |
| `kbmail questions list [--all]` | open questions |
| `kbmail questions add "<question>" --context "<where>" --step <skill>` | record something you could not understand |
| `kbmail questions ingest [--no-fetch]` | turn the answers in `review/questions.yaml` into `raw/notes/` (+ fetch links into `raw/web/`, only from hosts in the user's `~/.kbmail/allowed_hosts.txt`) |
| `kbmail questions answer` | *(user)* answer the open questions one by one; they can also tell you the answers, and you write them into `answer` in `review/questions.yaml` |
| `kbmail raw import` | convert files dropped in `raw/inbox/` into `raw/docs/*.md`; a new version of a document replaces it, another document with the same name gets its own file |

## Wiki

| command | what it does |
|---|---|
| `kbmail wiki queue` | new/changed (with diff)/deleted raw files → `work/wiki/QUEUE.md` |
| `kbmail wiki mark --queue <id> <raw path>... \| --all` | record raw files as ingested; the id is at the top of `QUEUE.md`, and a file that came in or changed after that queue was written stays queued |
| `kbmail wiki lint` | structural issues + stale pages → `work/wiki/LINT.md` |
| `kbmail wiki search <query> [-n N] [--raw]` | hybrid BM25 + graph search |
| `kbmail wiki graph [--page people/x] [--depth N]` | build the graph / Mermaid neighbourhood of a page |
| `kbmail wiki status` | page and queue counts |

## People, triage, drafts

| command | what it does |
|---|---|
| `kbmail people build` | relationship statistics → `work/people/PEOPLE_DIGEST.md` |
| `kbmail people mark <email>... \| --all` | the pages of these people are up to date: clears `changed` until there is new activity |
| `kbmail directory init` / `test` / `lookup <email>... [--view V]` / `sync [--refresh] [--limit N]` | corporate directory (LDAP/AD, settings in `config/directory.yaml`): create settings / check the connection / print one person / cache titles, departments, managers for the people digest; the server must be in the user's `~/.kbmail/allowed_hosts.txt` |
| `kbmail triage [--days N]` | needs-reply / follow-up / meetings → `work/triage/TRIAGE.md` |
| `kbmail style [-n N]` | my sent mail samples → `work/style/SAMPLES.md` |
| `kbmail draft-outlook drafts/<file>.md` | save a draft into Outlook Drafts when the user wants it there (never sends) |
