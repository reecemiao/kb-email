---
name: "kb-sync"
description: "Delta update of the whole workspace: runs `kbmail sync` and works through every due queue (labels, area calibration, KB selection, images, wiki, people, triage). Use when the user asks to update, sync, catch up, or process new mail, or says they are done with their part (labels, answers, image descriptions)."
---
Bring the workspace up to date, working only on deltas. You run every command; the user only does what
`kbmail status` marks `User:`.

1. Run `kbmail sync` (add `--skip-export` if the user already exported or is not on Windows). It
   exports new mail, prepares all queues and prints `kbmail status`. When the user only says that they are done with
   their part, `kbmail status` is enough.
   - They have just copied a Teams chat (Ctrl+A, Ctrl+C): run `kbmail teams paste` first.
   - Exit code `1`, or a "Next" item starting with `WARNING:`: a step failed (Outlook closed, VPN down, a mail or
     file kbmail can't read) or no mail was exported for days. Tell the user what failed and what to fix. The other
     steps ran and the queues below hold what they found, so go on; run `kbmail sync` again once it is fixed.
   - Exit code `3`: another kbmail command (usually the scheduled sync) is running. Wait for it and
     run `kbmail sync` again; don't run kbmail commands in parallel.
2. Work through the "Next" list, from the top:
   - `Copilot:` with a skill: follow that skill to its end, with all its commands. `Copilot:` with a command: run it.
     When `kbmail questions ingest` names a host it may not contact, tell the user; only they decide about that list.
   - `User:`: keep it for step 7 and go on with the next item.

   Then run `kbmail status` again, because one step makes work for the next, and repeat until no `Copilot:` item is
   left. If an item is still listed after you did it, don't do it again: report what its command printed.
3. If the last `wiki_lint` in `state/runs.json` is older than 7 days, run `/kb-wiki-lint`.
4. If `people_build` changed people (see `work/people/PEOPLE_DIGEST.md`, column `changed`), run `/kb-people`.
5. If `outlook.tag` is `true` in `kbmail.yaml`, run `kbmail kb tag`: Outlook then shows what the wiki got in this run.
6. Follow `/kb-suggest` (it runs `kbmail triage`).
7. Finish with a short summary of what changed, and one list of what waits for the user:
   - labels to confirm: step 4 of `/kb-label` says how
   - open questions: quote them (the first ten), so that they can answer right here. Write each answer word for word
     into `answer` of that question in `review/questions.yaml`
   - images to describe: step 2 of `/kb-images` says how

   When they have answered or say they are done, go on with step 2.

## Unattended runs

When the request says `unattended` (a VS Code automation from `.github/automations/`, or a
scheduled Copilot CLI run), nobody is there to answer. Then:

- Run `kbmail sync --skip-export-within 1` in step 1: when the scheduled task exported less than an
  hour ago, Outlook isn't asked again.
- Never ask questions or wait for an answer. Do the `Copilot:` items except `/kb-areas` and `/kb-calibrate`: they
  change the areas every future label depends on, so they run in an interactive session where the user decides.
  Answers and descriptions the user has already written are imported as usual.
- In `/kb-wiki-lint`, a contradiction or duplicate you are not sure about goes into the report instead of a question.
- Skip `/kb-suggest`, drafts and `kbmail draft-outlook`; don't commit, push or fetch web pages yourself.
  (`kbmail questions ingest` fetches links in the user's answers, but only from hosts the user has allowed.)
- If a command needs an approval that isn't granted, don't work around it: stop that step and report it.
- End with a report the user reads later in the automation's history: what changed (counts, wiki
  pages touched), what failed with the error, and what waits for them (the `User:` items, areas to choose, a
  calibration that is due).
