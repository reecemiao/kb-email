# Teams chats

Teams chats feed the same pipeline as email. Each chat-day becomes one record (`source: teams`,
thread = the chat), so labeling, KB selection, people inference and the wiki work unchanged.

There is no automatic route. Every way to read chats automatically is blocked here: Graph for
user tools, an Exchange Online mailbox (the mailbox is on-premises), and the Power Automate action
that reads chat messages (DLP). So kbmail imports what you bring over yourself:

| what | how | effort |
|---|---|---|
| **Chats** | in the chat Ctrl+A, Ctrl+C, then tell Copilot | per chat |
| **Meeting transcripts** | download `.vtt` / `.docx`, drop into `raw/inbox/` | per meeting |
| **Files shared in chats** | from OneDrive, drop into `raw/inbox/` | per file |

## Copied chats

1. In Teams, open the chat, click into its messages, then press **Ctrl+A** and **Ctrl+C**.
   Scroll up first if you want older messages: only what Teams has loaded gets copied.
2. Tell Copilot that you copied a chat. It runs `kbmail teams paste`, which says what it found. (With `--dry-run` it only
   shows the chat's name and how many messages are new.)

```
  Jeff T B LI: 42 message(s) copied, 3 new, 39 already imported, 2026-11-24 to 2026-12-03
```

What it does with the copied text:

- **Chat name:** taken from the copy (the name above the chat's tabs). Every copy of the same chat
  lands in the same place. `--title "..."` overrides it.
- **Messages:** found under `Message List`. Each one has a summary line (`... by <name>`), the
  name and time, then the text. The chat list, tab names and other window labels are ignored.
  Reactions (`1 Heart reaction.`) and `Edited` marks are dropped.
- **Times:** `11/24 5:58 PM`, `Yesterday 9:05 AM`, `Monday 3:15 PM` and `4:40 PM` (today) are all
  understood, counted back from the day of the copy. A date without a year is never in the
  future, so `12/30` copied in January is last year's.
- **Day and month:** `24/11 17:58` has the day first, and so have all dates of that copy. When a copy
  only has dates like `05/11`, kbmail guesses by the clock (US English writes `5:58 PM` and puts the
  month first) and says how it read them. If that is wrong, set `teams.day_first: true` (or `false`)
  in `kbmail.yaml` and import the chat again.
- **No duplicates:** a message counts as already imported when the same person wrote the same
  text in the same minute. Copying a chat again adds only the new messages. Duplicates already
  stored, for example from an earlier copy under a different id, are removed when that day is
  written again.
- **People:** speakers are matched to e-mail addresses already seen in your mail, so people
  inference links them up.

`kbmail teams import-text <file>...` does the same for copies saved to text files (the chat name
falls back to the file name). It also reads older copy formats: `[10/27/2026 9:30 AM] Name: text`,
`Name` / `time` / `text` on separate lines, ISO-style dates (`2026/10/27 9:30`) and Chinese dates
(`2026年10月27日 下午 1:05`). Text it can't split becomes one message.

## Meeting transcripts

In the meeting's **Recap** (or the chat's Files/Recordings), download the transcript as `.vtt` or
`.docx` and drop it into `raw/inbox/`. The next `/kb-sync` converts it (`kbmail raw import`). A `.vtt` becomes
`raw/docs/<name>.md` with speakers and timestamps, and the wiki ingests it like any other source
(`/kb-wiki-ingest`). Next week's transcript with the same file name gets a file of its own.

## Files shared in chats

A file shared in a chat is an ordinary document in OneDrive or SharePoint:

- **Files you sent** are in your OneDrive, in the `Microsoft Teams Chat Files` folder. The OneDrive
  sync client keeps a copy on your PC.
- **Files others sent** are in their OneDrive and shared with you. Find them in the chat's
  **Files** tab, or in OneDrive under **Shared**, and download them.

Copy the ones worth keeping into `raw/inbox/`. The next `/kb-sync` converts them like any other document, and the wiki
ingests them.

## Routes that don't work here

Each of these hits a control your organization set. Don't work around them: no other connector
actions or triggers that read messages, no Graph request actions, no other environments without
IT's approval, no reading the Teams client's local cache, no UI automation, no tokens taken from
the browser or the Teams client.

| route | why it doesn't work |
|---|---|
| Graph sign-in from the PC (Graph PowerShell, Graph Explorer, an own app registration) | Graph access for user tools is blocked |
| Outlook's hidden Teams folder (`TeamsMessagesData`), Share to Outlook | need an Exchange Online mailbox. With an on-premises mailbox, Teams keeps chat copies in cloud storage that users can't reach |
| Power Automate flow (Teams connector, *Get messages in a chat*) | the DLP policy on the Default environment blocks that action |

Earlier versions of kbmail had code for these routes. It's in the git history of
`kbmail/teams.py` and this file, in case IT ever allows one.

**What IT could do:**

- Allow *Get messages in a chat* for you, for example in a separate Power Automate environment with
  its own DLP policy. The flow in the git history would then work as it is.
- Export your own chats with Purview eDiscovery, which works for on-premises mailboxes too. Expect
  this to be reserved for legal and compliance cases.

## Things to know

- Chat messages are short and informal. Labeling and selection work better on chat-days than on
  single messages, which is why that is the unit.
- Triage ("needs reply") is mail-centric. `/kb-suggest` cross-checks whether something was already
  answered in Teams when Teams records exist.
