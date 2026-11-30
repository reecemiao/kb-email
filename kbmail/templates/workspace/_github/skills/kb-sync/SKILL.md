---
name: "kb-sync"
description: "Delta update of the whole workspace: runs `kbmail sync` and works through every due queue (labels, rules, KB selection, images, format, wiki, people, triage). Use when the user asks to update, sync, catch up, or process new mail."
---
Bring the workspace up to date, working only on deltas.

1. Run `kbmail sync` (add `--skip-export` if the user already exported or is not on Windows; add
   `--teams` if the Teams flow folder is set up and sync.teams is off). It exports new mail, applies the rules, prepares all
   queues and prints `kbmail status`.
   - Exit code `1`, or a "Next" item starting with `WARNING:`: an export step failed (Outlook closed,
     Teams sign-in expired, VPN down) or no mail was exported for days. Tell the user what failed and
     what to fix first; the queues below still hold what was exported before, so you can go on.
   - Exit code `3`: another kbmail command (usually the scheduled sync) is running. Wait for it and
     run `kbmail sync` again; don't run kbmail commands in parallel.
2. Work through the "Next" list from the status output, in order, using the matching skill:
   - labeling batches → `/kb-label`, then `kbmail label import`
   - proposed labels → ask the user to run `kbmail review` (only the new proposals are shown); also
     suggest spot-checking rule and thread labels with `kbmail review --source auto` now and then
   - rules due → `/kb-rules` (read `config/rules_journal.md` first: build on previous conclusions)
   - KB selection → `/kb-select`, `kbmail kb import`, `kbmail kb convert`
   - images/SVG → `/kb-svg`, `/kb-images` or ask the user
   - questions → remind the user about `review/questions.yaml`, then `kbmail questions ingest`
   - format queue → `/kb-format`, `kbmail kb assemble`
   - wiki queue → `kbmail wiki queue`, `/kb-wiki-ingest`
3. If the last `wiki_lint` in `state/runs.json` is older than 7 days, run `/kb-wiki-lint`.
4. If `people_build` changed people (see `work/people/PEOPLE_DIGEST.md`, column `changed`), run `/kb-people`.
5. Finish with `kbmail triage` and `/kb-suggest`, and give the user a short summary of what changed.
