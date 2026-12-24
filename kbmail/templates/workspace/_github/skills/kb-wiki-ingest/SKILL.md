---
name: "kb-wiki-ingest"
description: "Ingest new or changed raw/ sources into the LLM wiki (delta, with diffs) following wiki/SCHEMA.md. Use when work/wiki/QUEUE.md has entries or the user asks to update the wiki."
---
Read [wiki/SCHEMA.md](../../../wiki/SCHEMA.md) first; it is the contract. Then run `kbmail wiki queue` and open `work/wiki/QUEUE.md`.

For each **new** raw file (one at a time, smallest first unless the user says otherwise):
1. Read it. Check `kbmail wiki search "<main entities>"` to find existing pages before creating new ones.
2. Create the episode page `wiki/episodes/YYYY-MM-DD-slug.md` with the episode layout in SCHEMA.md
   section 6: summary (what happened, who, when, outcome), facts with citations, action items, open
   questions. It is the only summary of the thread; the raw file holds just the mail.
3. Update or create semantic pages (people, projects, systems, topics, decisions, area hubs, glossary):
   add facts with `(src: ...; conf: ...; seen: ...)`, update `last_confirmed`, `sources`, `relations`;
   apply supersession when facts change; record contradictions under `## Open questions`.
4. Promote repeated patterns (3+ episodes) into `wiki/procedures/`.
5. Update `wiki/index.md` and append to `wiki/log.md`.
6. Mark it as done with the `kbmail wiki mark --queue <id> <raw path>` command from the top of the queue. Always give
   the id of the queue you read: a scheduled sync may write a new one while you work, and what you have not seen
   must stay queued.

For each **changed** file: integrate only the diff shown in the queue (new messages, corrected facts);
update the episode page (summary, facts, action items) and affected semantic pages; mark it. Lines
removed above `## Conversation` are a summary written by an earlier kbmail version, not retracted facts.
For each **deleted** file: remove it from `sources`, lower confidence of claims that only it supported,
set `status: stale` when nothing supports a page anymore; mark it.

Facts from `raw/notes/` are the user's own answers: confidence 0.9+, and they override email claims.
Unclear points → `kbmail questions add "..." --context "<raw file>" --step wiki-ingest`.
When you are through, run `kbmail wiki queue` again and work on what came in meanwhile. When the queue is empty,
run `kbmail wiki lint` and report the summary.
