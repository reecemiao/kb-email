---
name: "kb-label"
description: "Label mail and chats by area: prepare the batches, label them, import the result, and help the user confirm it. Use when `kbmail status` lists messages without a label, or the user asks to label or classify mail or to check the labels."
---
You run the commands. If you are a subagent and were given one batch, do only step 2 for that batch and report how many
messages got which label.

1. Run `kbmail label prepare`. Every message that still needs a label is then in a batch file
   `work/labeling/batch_NNN.md`. If it says that there are no areas yet, `/kb-areas` comes first.
2. For each batch file without a `batch_NNN.result.jsonl` beside it:
   - Read the whole file. It lists the areas (with descriptions/keywords) and the messages.
   - For each message decide the area(s). Judge by what the message is *about*, not by who sent it alone:
     - use the subject, the text, the participants and attachments; read each area's description and
       keywords closely: they are the user's own definition of the area
     - a `--- quoted: ... ---` block is mail the message forwards or replies to that is not exported on its
       own: it is part of this message's content (an "FYI" forward is about what it forwards)
     - `[quoted: ... = message <id>, exported separately, labels: ...]` points to mail labeled elsewhere;
       its labels are a strong hint for a reply or forward
     - automated notifications, newsletters, HR/admin, social, spam → `others` unless clearly about an area
     - several labels only when the message substantially covers several areas
     - confidence: 0.9 obvious; 0.7 likely; 0.5 unsure (the user reviews the low ones first)
     - reason: a few words the user can verify quickly ("vendor X contract renewal", "build failure on Y")
   - Write `work/labeling/batch_NNN.result.jsonl`, one line per message, exactly:
     `{"id": "<id>", "labels": ["<area>"], "confidence": 0.8, "reason": "..."}`
     Include every message id from the batch. No code fences, no array brackets.
3. Run `kbmail label import`. A batch is complete when every message in it has a valid line. If the import reports bad
   or missing lines, correct the result file (or write it again with only those messages) and import again.
4. Tell the user how many messages got which label, and that confirming them is their part. Area calibration measures
   you against what they decide, so never confirm a label by yourself. They have three ways:
   - in a terminal: they run `kbmail review` (Enter accepts a proposal), the quickest way for many
   - in Excel: you run `kbmail review export-csv`, they fill in the column `decision` of `review/labels_review.csv`
     (`ok`, or the right areas separated by `;`) and save it, and when they are done you run `kbmail review import-csv`
   - in the chat, for a few: you run `kbmail review export-csv` and show the messages as a numbered list, they say
     what to change, and you write what they decided, and nothing else, into that column and import it

   When they are done, run `kbmail status`: usually `/kb-select` is next. Now and then, suggest a look at the labels
   that replies got from their thread: `kbmail review --source auto`.
