---
name: "kb-start"
description: "Guided first run of a kbmail workspace: settings, mail export, areas, labels, KB selection, images, questions, people, wiki, writing style. Use when the user sets up kbmail for the first time or asks how to get started."
disable-model-invocation: true
---
Take the user through the first run, one stage at a time: say in two sentences what a stage is for, do it, show the
result. You run every `kbmail` command. The user only does what is marked USER, and tells you when they are done.
Before your first command, tell them: if VS Code asks whether you may run `kbmail`, **Always Allow** keeps it from asking
again.
`kbmail status` says which stage is next, also when they type `/kb-start` again on another day. As long as there is no
mail, that is stage 1.

1. Settings: read `kbmail.yaml`, ask the USER in one message for what is missing, and write it into the file:
   - `me.emails`: all their mail addresses
   - `copilot.vision`: may Copilot look at images in their company? (`false` when they don't know)
   - `areas`, as long as it has the placeholders `area1`/`area2`: do they want to list their areas now (name, one-line
     description, keywords), or should you propose some from the mail (stage 3)?
   - how many days of mail to start with (30 is usual)
2. Export: run `kbmail export --days <n>`. It takes the Inbox and Sent Items without subfolders; `--include-subfolders`,
   `--all-folders` and `--folder` take more. Without Outlook on this machine, ask for a folder of saved `.eml` files
   and run `kbmail import-eml <folder>`.
   Optional, Teams chats: the USER opens a chat, presses Ctrl+A and Ctrl+C and tells you; you run `kbmail teams paste`.
   One chat after the other; a chat copied again later adds only its new messages.
3. Areas, if there are none yet: `/kb-areas` proposes some and asks the USER which to keep.
4. Labels: `/kb-label`. The USER confirms them.
5. Area calibration, if `kbmail status` lists it: `/kb-calibrate`.
6. KB selection: `/kb-select`, which also converts the selected mail.
7. Images and diagrams, if `kbmail status` lists any: `/kb-svg` and `/kb-images`. When vision is off, the USER describes
   the images.
8. Open questions: show them to the USER, who answers in the chat or in `review/questions.yaml`, also with links to
   documentation. Write what they say in the chat word for word into `answer` there, then run `kbmail questions ingest`.
   Their own documents and meeting transcripts go into `raw/inbox/`; then run `kbmail raw import`.
9. People: `/kb-people`.
10. Wiki: `/kb-wiki-ingest`, then `/kb-wiki-lint`.
11. Style: `/kb-style`.
12. Finish with `/kb-suggest`, and explain the routine: from now on they only type `/kb-sync`.
