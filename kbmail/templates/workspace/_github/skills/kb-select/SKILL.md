---
name: "kb-select"
description: "Decide which labeled mail threads contain durable knowledge for the knowledge base, convert them into raw/, and raise questions about unknown terms. Use when `kbmail status` lists threads to assess, or the user wants a certain mail in the knowledge base."
---
You run the commands. If you are a subagent and were given one batch, do only step 2 for that batch and report how many
threads you selected.

1. Run `kbmail kb prepare`. Every thread that still needs a decision is then in a batch file
   `work/kb_select/batch_NNN.md`.
2. For each batch file without a `batch_NNN.result.jsonl` beside it, decide `select` or `skip` for every thread. Select
   when the thread contains durable knowledge:
   decisions and their reasons, specifications, designs, configurations, procedures, explanations, status
   and plans of projects, ownership and responsibilities, problems with root cause and fix, important
   numbers/dates, commitments. Skip pure scheduling, acknowledgements, FYI forwards without content,
   newsletters, and threads whose content is fully contained in another selected thread.

   For selected threads:
   - `title`: specific and searchable ("Payment API cut-over plan and rollback criteria", not "Re: update")
   - `messages`: `all`, or the list of ids to keep (drop "thanks"/"+1" messages)
   - `attachments`: `all`, `none`, or the attachment file names worth converting (specs, slides, sheets)
   - `topics`: 2-5 keywords
   - `questions`: anything you could not understand and the user could clarify: unknown acronyms, systems,
     projects, people's roles, references to documents/links that should be provided. These go to
     `review/questions.yaml` automatically.

   Write one JSON object per line to the result file named in the batch, e.g.
   `{"thread": "t…", "decision": "select", "title": "…", "reason": "…", "topics": ["…"], "messages": "all", "attachments": "all", "questions": []}`
3. Run `kbmail kb import`. If it reports bad or missing lines, correct the result file (or write it again with
   only those threads) and import again.
4. Run `kbmail kb convert`. It converts the selected mail and attachments and builds the files in `raw/`.
5. Tell the user how many threads were selected, how many images need descriptions, and which questions are open.
   `/kb-wiki-ingest` is next.

When the user wants a certain mail in the knowledge base, there is nothing to decide: run `kbmail kb add <id>`, which
selects and converts it. `kbmail mail "<terms>"` finds the id; without one, the command takes the mail they have
selected in Outlook. Then follow `/kb-wiki-ingest`.
