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

1. **Microsoft Teams → List chats.** For *Chat Types* and *Topic*, choose `all`. It returns at
   most 50 chats and has no pagination setting (see "Only 50 chats" below).
2. **Apply to each** (in the new designer, **For each**) over the `value` output of List chats.
   Inside it, add:
   1. **Microsoft Teams → Get messages in a chat**
      - *Conversation ID*: expression `item()?['id']`
      - *Filter Query*: expression
        `concat('lastModifiedDateTime gt ', formatDateTime(addHours(utcNow(), -4), 'yyyy-MM-ddTHH:mm:ssZ'))`
      - *Order By*: `lastModifiedDateTime desc` (typed as plain text)
      - *Top*: `50`

      `lastModifiedDateTime` is a field of the chat *messages*, part of the query that is sent to
      Teams. It doesn't appear in the dynamic-content list, which only offers List chats' fields
      (the chat's creation and last-update times). Type it, don't pick anything.

      Type the expressions; don't pick List chats' `id` from the dynamic-content list. Picking it
      makes the designer wrap the action in a second **For each** over all chats, which runs
      every chat once per chat (50 × 50 calls). If a second **For each** appears, drag its actions
      up into the first loop and delete it.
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
        Action names inside `body('...')` use `_` instead of spaces: `body('Get_messages_in_a_chat')`,
        not `body('Get messages in a chat')`. If you renamed an action, use its new name the same
        way. In Create file's **Settings → Run after**, tick *Has failed* as well as *Is
        successful*, so the messages are saved even if the member lookup fails for a chat.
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

The flow asks every listed chat for new messages. A chat's `lastUpdatedDateTime` in List chats
can't be used to skip quiet chats: it changes only when the chat is renamed or its members change,
not when someone posts. Each run costs about two actions per chat, so about 100 per run for 50
chats. Power Automate limits actions per user per day.

**Only 50 chats.** List chats has no pagination, so chats beyond the first 50 are never asked.
Check once whether it lists your most recently active chats first:

1. Post a message in a chat you haven't used for weeks. A named group chat is easiest to find.
2. Run the flow (or a test flow that saves the List chats output to a file). Look at where that
   chat appears, for example with
   `(Get-Content <file> -Raw | ConvertFrom-Json).value | Select-Object -First 10 topic, id`.

If it appears at the top, the 50 always include every chat with new messages, unless more than 50
chats get messages within one look-back window. If it doesn't, or if you only want some chats
anyway, use a fixed list instead:

**Fixed list of chats (instead of List chats).** Replace step 1 with **Data Operation →
Compose**, whose *Inputs* is the list of chats you want, as JSON:

```json
[
  {"id": "19:4c5969af2c954774bd042375b046e3e2@thread.v2", "topic": "QuickApp QuickHelp"},
  {"id": "19:aa..._bb...@unq.gbl.spaces", "topic": null}
]
```

In Code view, the start of the flow then reads:

```json
{
  "Compose": {
    "type": "Compose",
    "inputs": [
      { "id": "19:4c5969af2c954774bd042375b046e3e2@thread.v2", "topic": "QuickApp QuickHelp" },
      { "id": "19:aa..._bb...@unq.gbl.spaces", "topic": null }
    ],
    "runAfter": {}
  },
  "For_each": {
    "type": "Foreach",
    "foreach": "@outputs('Compose')",
    "actions": { "...": "the same actions as in Code view of every step" },
    "runAfter": { "Compose": ["SUCCEEDED"] }
  }
}
```

Then point **Apply to each** at the expression `outputs('Compose')`. Everything inside the loop
stays the same, because each entry has the same `id` and `topic` that a List chats item has.
Group chat ids and names are in the List chats output. 1:1 chats have no name there, so take
their ids from `kbmail teams chats`, which shows who is in each chat once the flow has delivered
it. The flow then asks only these chats, which costs few actions and has no 50-chat limit. A new
chat isn't saved until you add it to the list.

Send a message in any chat, then **Save → Test → Manually**. `/kb-teams` in OneDrive should get one
`.json` file per chat with messages in the last 4 hours. Open one: it holds `"chat"` (id, topic)
and `"messages"`, each with `createdDateTime`, `from` and `body`.

### Code view of every step

Each step has a read-only **Code view** tab. It should match that step's entry below: Recurrence
under `triggers`, and List chats and the loop under `actions`. The loop sits directly under
List chats, with no second loop inside it.

- The designer numbers the loops, conditions and second Create file you add (`For_each_1`,
  `Condition_1`, `Create_file_1`, ...), so those names may differ. Only names used inside
  `body('...')` and `outputs('...')` must match.
- Without step 3, leave out `List_chat_or_channel_members`. Create file then has no `runAfter`
  entry, and its `body` is the shorter expression from step 4.
- Without step 5 (chat files), leave out `Filter_array` and `For_each_1`.

```json
{
  "triggers": {
    "Recurrence": {
      "type": "Recurrence",
      "recurrence": { "frequency": "Hour", "interval": 3 }
    }
  },
  "actions": {
    "List_chats": {
      "type": "OpenApiConnection",
      "inputs": {
        "parameters": { "chatType": "all", "topic": "all" },
        "host": {
          "apiId": "/providers/Microsoft.PowerApps/apis/shared_teams",
          "connection": "shared_teams",
          "operationId": "GetChats"
        }
      },
      "runAfter": {}
    },
    "For_each": {
      "type": "Foreach",
      "foreach": "@outputs('List_chats')?['body/value']",
      "actions": {
        "Get_messages_in_a_chat": {
          "type": "OpenApiConnection",
          "inputs": {
            "parameters": {
              "chatId": "@item()?['id']",
              "$filter": "@concat('lastModifiedDateTime gt ', formatDateTime(addHours(utcNow(), -4), 'yyyy-MM-ddTHH:mm:ssZ'))",
              "$orderby": "lastModifiedDateTime desc",
              "$top": "50"
            },
            "host": {
              "apiId": "/providers/Microsoft.PowerApps/apis/shared_teams",
              "connection": "shared_teams",
              "operationId": "GetMessagesFromChat"
            }
          }
        },
        "Condition": {
          "type": "If",
          "expression": {
            "and": [{ "greater": ["@length(body('Get_messages_in_a_chat')?['value'])", 0] }]
          },
          "actions": {
            "List_chat_or_channel_members": {
              "type": "OpenApiConnection",
              "inputs": {
                "parameters": { "threadType": "groupchat", "body/recipient": "@item()?['id']" },
                "host": {
                  "apiId": "/providers/Microsoft.PowerApps/apis/shared_teams",
                  "connection": "shared_teams",
                  "operationId": "ListMembers"
                }
              }
            },
            "Create_file": {
              "type": "OpenApiConnection",
              "inputs": {
                "parameters": {
                  "folderPath": "/kb-teams",
                  "name": "@concat(formatDateTime(utcNow(), 'yyyyMMdd-HHmmss'), '-', guid(), '.json')",
                  "body": "@string(addProperty(addProperty(addProperty(json('{}'), 'chat', item()), 'messages', body('Get_messages_in_a_chat')?['value']), 'members', body('List_chat_or_channel_members')))"
                },
                "host": {
                  "apiId": "/providers/Microsoft.PowerApps/apis/shared_onedriveforbusiness",
                  "connection": "shared_onedriveforbusiness",
                  "operationId": "CreateFile"
                }
              },
              "runAfter": { "List_chat_or_channel_members": ["SUCCEEDED", "FAILED"] },
              "runtimeConfiguration": { "contentTransfer": { "transferMode": "Chunked" } }
            },
            "Filter_array": {
              "type": "Query",
              "inputs": {
                "from": "@body('Get_messages_in_a_chat')?['value']",
                "where": "@greater(length(item()?['attachments']), 0)"
              },
              "runAfter": { "Create_file": ["SUCCEEDED"] }
            },
            "For_each_1": {
              "type": "Foreach",
              "foreach": "@body('Filter_array')",
              "actions": {
                "For_each_2": {
                  "type": "Foreach",
                  "foreach": "@item()?['attachments']",
                  "actions": {
                    "Condition_1": {
                      "type": "If",
                      "expression": {
                        "and": [{ "equals": ["@item()?['contentType']", "reference"] }]
                      },
                      "actions": {
                        "Get_file_content_using_path": {
                          "type": "OpenApiConnection",
                          "inputs": {
                            "parameters": {
                              "dataset": "@join(take(split(item()?['contentUrl'], '/'), 5), '/')",
                              "path": "@concat('/', join(skip(split(item()?['contentUrl'], '/'), 5), '/'))",
                              "inferContentType": true
                            },
                            "host": {
                              "apiId": "/providers/Microsoft.PowerApps/apis/shared_sharepointonline",
                              "connection": "shared_sharepointonline",
                              "operationId": "GetFileContentByPath"
                            }
                          }
                        },
                        "Create_file_1": {
                          "type": "OpenApiConnection",
                          "inputs": {
                            "parameters": {
                              "folderPath": "/kb-teams/files",
                              "name": "@concat(item()?['id'], '_', item()?['name'])",
                              "body": "@body('Get_file_content_using_path')"
                            },
                            "host": {
                              "apiId": "/providers/Microsoft.PowerApps/apis/shared_onedriveforbusiness",
                              "connection": "shared_onedriveforbusiness",
                              "operationId": "CreateFile"
                            }
                          },
                          "runAfter": { "Get_file_content_using_path": ["SUCCEEDED"] },
                          "runtimeConfiguration": { "contentTransfer": { "transferMode": "Chunked" } }
                        }
                      },
                      "else": { "actions": {} }
                    }
                  }
                }
              },
              "runAfter": { "Filter_array": ["SUCCEEDED"] }
            }
          },
          "else": { "actions": {} },
          "runAfter": { "Get_messages_in_a_chat": ["SUCCEEDED"] }
        }
      },
      "runAfter": { "List_chats": ["SUCCEEDED"] }
    }
  }
}
```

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
saves Power Automate actions, use the fixed list of chats described under "Only 50 chats" above.
Keep `teams.chats` in kbmail as well.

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
