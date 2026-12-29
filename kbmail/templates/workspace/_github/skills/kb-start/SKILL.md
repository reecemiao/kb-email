---
name: "kb-start"
description: "Guided first run of a kbmail workspace: configure areas, export mail, label, review, area calibration, KB selection, images, questions, wiki, style. Use when the user sets up kbmail for the first time or asks how to get started."
disable-model-invocation: true
---
Guide the user through the first full run of this workspace, one stage at a time. Before each stage run
`kbmail status`, explain in two sentences what will happen, do it, and show the result. Pause for the
user whenever a stage needs them (marked USER).

1. Check `kbmail.yaml`: `me.emails` must be filled; if not, ask the user and edit the file. If `areas` still
   has the `area1`/`area2` placeholders, ask: list the areas yourself (name + description + keywords; edit
   the file), or let Copilot propose them from the mail after the export (step 3)? Ask whether Copilot
   vision is allowed and set `copilot.vision`.
2. Export: ask how many days, then run `kbmail export --days <n>` (default Inbox + Sent Items, no
   subfolders; mention `--include-subfolders`, `--all-folders`, `--folder`). On non-Windows machines the
   user can use `kbmail import-eml <folder>` instead.
   Optional, Teams chats (docs/teams.md): the user opens a chat, presses Ctrl+A and Ctrl+C, then
   runs `kbmail teams paste` (repeat per chat; copying a chat again adds only new messages).
   Meeting transcripts and files shared in chats go into `raw/inbox/`.
3. Areas, if the user chose proposals: follow `/kb-areas` (it asks the USER which to keep).
   Labeling: `kbmail label prepare`, then follow `/kb-label` for every batch, then `kbmail label import`.
4. USER: ask the user to run `kbmail review` in a terminal (interactive; or `kbmail review export-csv`
   for Excel). Wait until they say they are done.
5. Area calibration: if the user corrected many labels (`kbmail calibrate` says it is due), follow
   `/kb-calibrate` so the next labeling pass gets the areas right.
6. KB selection: `kbmail kb prepare`, follow `/kb-select`, `kbmail kb import`, `kbmail kb convert`.
7. Images and diagrams: if `kbmail status` lists pending images, follow `/kb-svg` for SVGs; for bitmaps
   follow `/kb-images` when vision is enabled, otherwise USER: fill `review/images/descriptions.yaml`
   (preview in `review/images/REVIEW.md`) and run `kbmail images import`.
8. USER: open questions in `review/questions.yaml` (answers, links to documentation). Then
   `kbmail questions ingest`. The user may also drop documents into `raw/inbox/` and run `kbmail raw import`.
9. Raw files: run `kbmail kb assemble` and check it reports no threads waiting for image descriptions.
10. People: `kbmail people build`, then follow `/kb-people`.
11. Wiki: `kbmail wiki queue`, follow `/kb-wiki-ingest`, then `kbmail wiki lint` and `/kb-wiki-lint`.
12. Style: `kbmail style`, follow `/kb-style`.
13. Finish: run `kbmail triage` and follow `/kb-suggest`. Explain the delta routine (`/kb-sync`).
