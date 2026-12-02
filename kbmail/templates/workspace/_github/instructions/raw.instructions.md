---
name: kbmail raw
description: Rules for knowledge-source files under raw/
applyTo: "raw/**"
---
Files in `raw/` are knowledge *sources*. `raw/email/**` and `raw/teams/**` are built from the mail by
`kbmail kb assemble` and regenerated when a thread changes: never edit them. A summary of a thread belongs
on its wiki episode page. Never edit `raw/notes/**` (the user's own answers) or `raw/docs/**` and
`raw/web/**` (converted documents).
