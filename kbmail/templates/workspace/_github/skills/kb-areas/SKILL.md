---
name: "kb-areas"
description: "Propose the areas (topics) to sort mail into from a digest of the mailbox, ask the user which to keep, and write their choice to kbmail.yaml. Use when the user has no areas yet, wants Copilot to suggest them, or asks what topics their mail covers or what the current areas miss."
---
You propose, the user chooses, and you run every `kbmail` command.

1. Check `kbmail status`. If there are proposals that are not imported yet, run `kbmail areas import`; if there are
   proposed areas to choose from, run `kbmail areas list`; then go on with step 3. Otherwise run
   `kbmail areas discover` (unless `work/areas/DISCOVER.md` was just written). It needs exported mail.
2. Read the whole digest and follow it: write `work/areas/proposals.result.jsonl`, run `kbmail areas import`,
   and fix any line it reports (rewrite the file, import again).
3. Show the list the import printed (name, threads, description, keywords) in the chat. Then ask which areas to
   keep with the question tool: `askQuestions` in the Local harness, `ask_user` in the Copilot harness and Copilot CLI.
   Ask from the main conversation, because subagents can't reach the user. If you have no such tool, ask the same in
   the chat and end your turn.
   - one question that allows several answers and typed text, with one option per proposal: its exact name as the
     label, the number of threads and the description beside it
   - mark no option as recommended, because that ticks it: the choice is theirs
   - say in the question that they can type what to change: rename, merge, split, reword or add an area
   - when `kbmail.yaml` has areas already, say that the chosen ones are added to them
4. When they typed a change, put it into the result file (keep the lines of the other proposals), import again and
   ask again with the new list, this time with their earlier choice ticked. Repeat until they have nothing left
   to change.
5. Run `kbmail areas pick <name> <name>...` with the areas they chose. Use names, not numbers: the numbers change
   with every import. It adds to the areas in `kbmail.yaml`; add `--replace` only when they want those dropped.
6. Tell the user which areas `kbmail.yaml` has now and that `/kb-label` is next. Mail that already has a label
   keeps it.

When they choose nothing and type nothing, or nobody answers (Autopilot sends an automatic reply), don't pick for them.
`kbmail.yaml` stays as it is, and `/kb-areas` asks again.
