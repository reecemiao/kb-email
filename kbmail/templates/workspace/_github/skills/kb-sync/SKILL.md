---
name: "kb-sync"
description: "Delta update of the whole workspace: runs `kbmail sync` and works through every due queue (labels, area calibration, KB selection, images, wiki, people, triage). Use when the user asks to update, sync, catch up, or process new mail."
---
Bring the workspace up to date, working only on deltas.

1. Run `kbmail sync` (add `--skip-export` if the user already exported or is not on Windows). It
   exports new mail, prepares all queues and prints `kbmail status`.
   - Exit code `1`, or a "Next" item starting with `WARNING:`: a step failed (Outlook closed, VPN down, a mail or
     file kbmail can't read) or no mail was exported for days. Tell the user what failed and what to fix
     first; the other steps ran and the queues below hold what they found, so you can go on.
   - Exit code `3`: another kbmail command (usually the scheduled sync) is running. Wait for it and
     run `kbmail sync` again; don't run kbmail commands in parallel.
2. Work through the "Next" list from the status output, in order, using the matching skill:
   - no areas yet, or proposed areas to choose from → `/kb-areas` (labeling needs them)
   - labeling batches → `/kb-label`, then `kbmail label import`
   - proposed labels → ask the user to run `kbmail review` (only the new proposals are shown); also
     suggest spot-checking thread labels with `kbmail review --source auto` now and then
   - area calibration due → `/kb-calibrate` (it builds on `config/areas_journal.md`)
   - KB selection → `/kb-select`, `kbmail kb import`, `kbmail kb convert`
   - images/SVG → `/kb-svg`, `/kb-images` or ask the user
   - questions → remind the user about `review/questions.yaml`, then `kbmail questions ingest` (when it names a
     host it may not contact, tell the user; only they decide about that list)
   - wiki queue → `kbmail wiki queue`, `/kb-wiki-ingest`
3. If the last `wiki_lint` in `state/runs.json` is older than 7 days, run `/kb-wiki-lint`.
4. If `people_build` changed people (see `work/people/PEOPLE_DIGEST.md`, column `changed`), run `/kb-people`.
5. If `outlook.tag` is `true` in `kbmail.yaml`, run `kbmail kb tag`: Outlook then shows what the wiki got in this run.
6. Finish with `kbmail triage` and `/kb-suggest`, and give the user a short summary of what changed.

## Unattended runs

When the request says `unattended` (a VS Code automation from `.github/automations/`, or a
scheduled Copilot CLI run), nobody is there to answer. Then:

- Run `kbmail sync --skip-export-within 1` in step 1: when the scheduled task exported less than an
  hour ago, Outlook isn't asked again.
- Never ask questions or wait for an answer. Everything that belongs to the user is skipped and
  listed in the final report: `kbmail review`, image descriptions without vision, answers in
  `review/questions.yaml`, and `/kb-areas` and `/kb-calibrate` (they change the areas every future label
  depends on, so they run in an interactive session where the user decides).
- Do the rest as usual: `/kb-label`, `/kb-select` with `kbmail kb convert`, `/kb-svg`, `/kb-images`
  (vision on), `/kb-wiki-ingest`, `/kb-people`, `/kb-wiki-lint`, and step 5. In `/kb-wiki-lint`, a contradiction
  or duplicate you are not sure about goes into the report instead of a question.
- Skip `/kb-suggest`, drafts and `kbmail draft-outlook`; don't commit, push or fetch web pages.
- If a command needs an approval that isn't granted, don't work around it: stop that step and report it.
- End with a report the user reads later in the automation's history: what changed (counts, wiki
  pages touched), what failed with the error, and the list of items waiting for them.
