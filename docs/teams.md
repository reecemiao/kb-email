# Teams chats

Teams chats feed the same pipeline as email. Each chat-day becomes one record (`source: teams`,
thread = the chat), so labeling, rules, KB selection, people inference and the wiki work unchanged.
None of the routes below needs Graph sign-in on your PC or an Exchange Online mailbox.

| route | you need | gets you | effort |
|---|---|---|---|
| **Power Automate flow → OneDrive folder** (`kbmail teams import`, or `kbmail sync` with `sync.teams: true`) | Power Automate with the Microsoft Teams and OneDrive for Business connectors, plus SharePoint for chat files (all standard, no premium licence) | new messages in all your chats every few hours, and the files shared in them | build the flow once (15-25 min) |
| **Pasted text** (`kbmail teams import-text`) | nothing | any chat you copy from the Teams window | per chat |
| **Meeting transcripts** (`.vtt` / `.docx` into `raw/inbox/`) | transcripts enabled for the meeting | what was said, by whom | per meeting |

Use the flow for ongoing chats, pasted text for the older history of a chat you need, and
transcripts for meetings.

## Power Automate flow → OneDrive folder

A scheduled flow that you own reads your chats through the Microsoft Teams connector and saves the
recent messages as JSON files in your OneDrive. The OneDrive sync client brings them to your PC,
and kbmail imports them.

**Is it allowed?** Power Automate is governed by IT separately from Graph: DLP policies decide
which connectors may be used together. If you can save and run the flow below, the Teams, OneDrive
for Business and (for chat files) SharePoint connectors are allowed for you. If the flow is blocked by a DLP policy or
disabled by an admin, that is a control. Stop there and use pasted text, or ask IT. The flow reads
only chats you are a member of, and the files stay in your own OneDrive.

### Build the flow (once)

On https://make.powerautomate.com: **Create → Scheduled cloud flow**, repeat every **3 hours**. Add
these actions in order. "Expression" means the *fx* box, typed exactly as shown:

1. **Microsoft Teams → List chats.** For *Chat Types* and *Topic*, choose the options that
   include all chats. Then open the action's **Settings**, turn **Pagination** on and set
   *Threshold* to `1000`. List chats returns 50 chats per page, so without pagination any chats
   after the first 50 are never checked.
2. **Apply to each** (in the new designer, **For each**) over the `value` output of List chats.
   Inside it, add:
   1. **Microsoft Teams → Get messages in a chat**
      - *Conversation ID*: expression `item()?['id']`
      - *Filter Query*: `lastModifiedDateTime gt ` followed by the expression
        `formatDateTime(addHours(utcNow(), -4), 'yyyy-MM-ddTHH:mm:ssZ')`
      - *Order By*: `lastModifiedDateTime desc`
      - *Top*: `50`
   2. **Control → Condition**: expression `length(body('Get_messages_in_a_chat')?['value'])`
      *is greater than* `0`. This skips chats with no new messages. Add the next two actions
      under **True**:
   3. *(Recommended)* **Microsoft Teams → List chat or channel members** for this chat (thread
      type: chat, chat: `item()?['id']`). It supplies e-mail addresses, so people inference links
      chat speakers to your mail contacts. Without it, kbmail matches speaker names to people
      already in your mail.
   4. **OneDrive for Business → Create file**
      - *Folder Path*: `/kb-teams`
      - *File Name*: expression `concat(formatDateTime(utcNow(), 'yyyyMMdd-HHmmss'), '-', guid(), '.json')`
      - *File Content*: expression. With step 3:
        ```
        string(addProperty(addProperty(addProperty(json('{}'), 'chat', item()), 'messages', body('Get_messages_in_a_chat')?['value']), 'members', body('List_chat_or_channel_members')))
        ```
        Without step 3:
        ```
        string(addProperty(addProperty(json('{}'), 'chat', item()), 'messages', body('Get_messages_in_a_chat')?['value']))
        ```
        If you renamed an action, use its new name, with spaces as `_`.
   5. *(Optional, chat files)* Download the files shared in these messages, so kbmail adds them
      to the KB like mail attachments. Still under **True**, after the Create file above:
      1. **Data Operation → Filter array.** *From*: expression
         `body('Get_messages_in_a_chat')?['value']`. In advanced mode:
         `@greater(length(item()?['attachments']), 0)`
      2. **Apply to each** over the *Body* of that Filter array. Inside it, another **Apply to
         each** over the expression `item()?['attachments']`. Inside that one:
         1. **Control → Condition**: expression `item()?['contentType']` *is equal to*
            `reference`. Files are `reference` attachments, while quoted replies and cards are
            not. Under **True**:
         2. **SharePoint → Get file content using path**
            - *Site Address*: **Enter custom value**, expression
              `join(take(split(item()?['contentUrl'], '/'), 5), '/')`
            - *File Path*: expression
              `concat('/', join(skip(split(item()?['contentUrl'], '/'), 5), '/'))`
         3. **OneDrive for Business → Create file**
            - *Folder Path*: `/kb-teams/files`
            - *File Name*: expression `concat(item()?['id'], '_', item()?['name'])`
            - *File Content*: the *File Content* output of Get file content using path

      A shared file lives where its link points: in your OneDrive for files you sent, in the
      sender's OneDrive for files others sent, and on the team site for files from a channel. The
      two expressions split the link into that site and the file's path. The SharePoint connector
      reads the file with your own access, the same as opening the link in Teams. If a file can't
      be read (access removed, file deleted or moved), that step fails and the run shows as failed.
      The chat messages were saved before it, and kbmail lists the file as not downloaded. If the
      step says a file isn't found and its link contains `%20`, wrap `item()?['contentUrl']` in
      `decodeUriComponent(...)` in both expressions.

The flow asks every chat for new messages. A chat's `lastUpdatedDateTime` in List chats can't be
used to skip quiet chats: it changes only when the chat is renamed or its members change, not when
someone posts. Each run costs about two actions per chat, and Power Automate limits actions per
user per day. Roughly, actions per day = 2 × chats × runs per day. With a few hundred chats, run
every 6 hours with a 7-hour look-back (`-7` instead of `-4`).

Send a message in any chat, then **Save → Test → Manually**. `/kb-teams` in OneDrive should get one
`.json` file per chat with messages in the last 4 hours. Open one: it holds `"chat"` (id, topic)
and `"messages"`, each with `createdDateTime`, `from` and `body`.

### On the PC

Make sure the OneDrive sync client syncs `kb-teams`. If you use Files On-Demand, right-click the
folder and choose **Always keep on this device**. Then, in `kbmail.yaml`:

```yaml
teams:
  import_dir: "%OneDriveCommercial%/kb-teams"   # the default; or the full path, e.g. C:/Users/me/OneDrive - Contoso/kb-teams
sync:
  teams: true                                    # kbmail sync imports the folder each run
```

Workspaces created before this route have `import_dir: data/teams-graph` in `kbmail.yaml`.
Change that line, or delete it to use the default.

`kbmail teams import` (or `kbmail sync`) imports every file in the folder and moves it to
`kb-teams/_imported/`, so each file is read once. Delete `_imported` whenever you like. The
4-hour look-back on a 3-hourly flow overlaps by an hour, and kbmail de-duplicates by message id.

Chat files in `kb-teams/files/` are copied next to their chat-day record as attachments, with the
same size limit as mail (`outlook.attachment_max_mb`). KB selection and `kb convert` then treat them
like mail attachments: Office files and PDFs become Markdown, and images go to the image review.
The chat text keeps a `[file: name](link)` line for every shared file. If a file syncs after its
chat, a later import links it. `kbmail teams import` reports how many shared files are still
waiting.

### Choose which chats

By default every chat is imported. To import only some, list them in `kbmail.yaml`:

```yaml
teams:
  chats:                         # empty = every chat
    - "Payment cut-over"         # a group chat's name
    - "Engineering*"             # * and ? are wildcards (case doesn't matter)
    - sarah@contoso.com          # a person: your 1:1 chat with them (name or e-mail)
    - "19:4c5969af...@thread.v2" # a chat id
  skip_chats:                    # never import these, even if teams.chats matches
    - "Lunch*"
```

`kbmail teams chats` lists every chat the flow has delivered so far, newest first, including files
that haven't been imported yet. It shows each chat's name, the people in it, its id, and whether
the current settings import or skip it. Let the flow run for a day, then run `kbmail teams chats`
before your first `kbmail teams import`. Pick your chats, set `teams.chats`, check the list again,
and then import. Chats without a name show as "Chat with ...", and a wildcard on that title works
too, e.g. `"Chat with *Ken*"`.

- A skipped chat's messages and files are not imported. Its flow files are still moved to
  `_imported`, so if you add the chat later, run `kbmail teams import "<the folder>\_imported"`
  to bring in what was already delivered.
- Removing a chat from the list stops new imports. Chat-days already imported stay.
- A person entry matches 1:1 chats only. For group chats, use the name, a wildcard or the id.

**Keep the other chats out of OneDrive too (optional).** With the setting above, the flow still
saves every chat and kbmail ignores the rest. To have the flow save only some chats, which also
saves Power Automate actions, add a filter in the flow:

1. Between List chats and Apply to each, add **Data Operation → Filter array**. *From*: the
   `value` output of List chats. In advanced mode, enter your chat ids from `kbmail teams chats`:
   ```
   @contains(createArray('19:4c5969af...@thread.v2', '19:aa..._bb...@unq.gbl.spaces'), item()?['id'])
   ```
2. Point **Apply to each** at the *Body* of the Filter array instead of the `value` of List chats.

New chats are then not saved until you add their ids, so keep `teams.chats` in kbmail as well.

### Limits

- **Starts from now.** The flow only picks up messages from the look-back window, at most 50 per
  chat per run. For older history, paste the chats you need.
- **Busy chats:** if a chat gets more than 50 messages within the look-back window, the oldest are
  missed. Run the flow more often, with a look-back one hour longer than the interval.
- **Gaps:** if the flow is turned off or its runs fail, the messages in between are not saved. A
  connection that needs a fresh sign-in is a common cause, and the flow's run history shows the
  failures. Run it once with a longer look-back, such as `addHours(utcNow(), -48)`, to catch up.
- **Chats only.** Channel posts are not covered, so paste important channel threads.
- Without step 5, kbmail keeps only the name and link of each shared file. With it, a copy of
  each file stays in `kb-teams/_imported/files/` in your OneDrive until you delete it.

## Pasted chat text

Open the chat, select the messages (or Ctrl+A in the message pane), copy, and paste into a text
file named after the chat. Then:

```powershell
kbmail teams import-text "C:\kb\raw\inbox\Payment cut-over.txt"      # title = file name, or --title
```

The parser understands the common copy formats: `[10/27/2026 9:30 AM] Name: text`,
`Name` / `time` / `text` on separate lines, ISO-style dates (`2026/10/27 9:30`), and Chinese
dates and times (`2026年10月27日 下午 1:05`). Text it can't split becomes one message. Speakers are
matched to email addresses already seen in your mail, so people inference links them up.
Re-importing the same paste (or an overlapping one) doesn't create duplicates.

## Meeting transcripts

In the meeting's **Recap** (or the chat's Files/Recordings), download the transcript as `.vtt` or
`.docx` and drop it into `raw/inbox/`. Then run `kbmail raw import`. A `.vtt` becomes
`raw/docs/<name>.md` with speakers and timestamps, and the wiki ingests it like any other source
(`/kb-wiki-ingest`).

## Not supported, on purpose

- **Graph sign-in from the PC** (Graph PowerShell, Graph Explorer, an own app registration) and
  **Outlook-based routes** (Outlook's hidden Teams folder, Share to Outlook): earlier versions had
  them. They were removed because they need Graph access for user tools or an Exchange Online
  mailbox, which tenants often block or don't have.
- **Reading the Teams client's local cache** (IndexedDB/LevelDB under `%LOCALAPPDATA%`), and UI
  automation: undocumented, breaks with every update, and very likely against policy.
- **Another app's identity**, such as a client id copied from a different tool, or a token taken
  from the browser or the Teams client: it impersonates that app and gets around the controls
  that blocked Graph.

## Things to know

- Chat messages are short and informal. Labeling and selection work better on chat-days than on
  single messages, which is why that is the unit.
- Triage ("needs reply") is mail-centric. `/kb-suggest` cross-checks whether something was already
  answered in Teams when Teams records exist.
