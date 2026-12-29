---
name: "kb-calibrate"
description: "Tune the descriptions and keywords of the areas in kbmail.yaml when the user keeps correcting Copilot's labels. Use when `kbmail status` says area calibration is due, or the user says labeling keeps putting mail in the wrong area."
---
Copilot labels mail only from each area's name, description and keywords. When the user keeps
correcting those labels, the wording is the thing to fix. Change as little as needed: every change
affects all labeling from now on.

1. If `work/areas/calibrate.result.jsonl` is already there, go on with step 4. Otherwise run
   `kbmail calibrate prepare` (unless `work/areas/CALIBRATE.md` was just written) and read the
   whole file: the current areas, agreement per area, every correction with Copilot's reason, which
   area keywords appeared in the corrected mail, candidate keywords and earlier conclusions.
2. Look for patterns, not single mistakes. Most of them are one of these:
   - **proposed wrongly** (low precision): the description is too broad, or a keyword is generic or
     shared with another area (see `MISLEADING` in the keyword table). Narrow the description, say
     what does *not* belong ("not the build pipeline, that is `infra`"), drop or replace the keyword.
   - **missed** (low recall): the area's mail uses words the description and keywords don't have.
     Add the clearest candidate keywords: project codes, product, customer and system names. Name
     important senders or distribution lists in the description.
   - **two areas confused with each other**: make the line between them explicit in both descriptions.
   - **mail the user moved to or from `others`**: say in the description whether notifications,
     newsletters or meeting admin about the area belong to it.
   Read a corrected message with `kbmail show <id>` when its preview is not enough.
   Build on the earlier conclusions. Don't undo one without a reason from the new corrections.
3. Write `work/areas/calibrate.result.jsonl` as the Output section says: one line per changed area,
   with the whole new description and/or keyword list and a short `why`. At most 12 keywords per area.
   Keep descriptions to one line. If nothing should change, write the file empty.
4. Show the user each change (old → new) and why, and ask whether to apply it, because it rewrites the
   `areas` in `kbmail.yaml`. Adjust the file if they want something different. If they want no change at all, empty
   it and import that: calibration is then due again only after new corrections.
5. Run `kbmail calibrate import --note "<one-line summary>"`. It validates (nothing changes if a line is
   bad: fix it and import again), snapshots the old areas to `state/areas_history/`, rewrites the
   `areas` block in `kbmail.yaml`, and appends the change to `config/areas_journal.md`. Add `--requeue`
   only if the user wants Copilot labels they haven't reviewed yet to be redone with the new areas.
6. `/kb-label` is next. Adding, renaming or removing areas is `/kb-areas`.
