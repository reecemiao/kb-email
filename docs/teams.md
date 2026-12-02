# Teams chats

Teams chats feed the same pipeline as email. Each chat-day becomes one record (`source: teams`,
thread = the chat), so labeling, rules, KB selection, people inference and the wiki work unchanged.

There is no automatic route. Every way to read chats automatically is blocked here: Graph for
user tools, an Exchange Online mailbox (the mailbox is on-premises), and the Power Automate action
that reads chat messages (DLP). So kbmail imports what you bring over yourself:

| what | how | effort |
|---|---|---|
| **Chats** | copy from the Teams window, `kbmail teams import-text` | per chat |
| **Meeting transcripts** | download `.vtt` / `.docx`, drop into `raw/inbox/` | per meeting |
| **Files shared in chats** | from OneDrive, drop into `raw/inbox/` | per file |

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
Re-importing the same paste (or an overlapping one) doesn't create duplicates, so you can paste a
chat again later and only the new messages are added.

## Meeting transcripts

In the meeting's **Recap** (or the chat's Files/Recordings), download the transcript as `.vtt` or
`.docx` and drop it into `raw/inbox/`. Then run `kbmail raw import`. A `.vtt` becomes
`raw/docs/<name>.md` with speakers and timestamps, and the wiki ingests it like any other source
(`/kb-wiki-ingest`).

## Files shared in chats

A file shared in a chat is an ordinary document in OneDrive or SharePoint:

- **Files you sent** are in your OneDrive, in the `Microsoft Teams Chat Files` folder. The OneDrive
  sync client keeps a copy on your PC.
- **Files others sent** are in their OneDrive and shared with you. Find them in the chat's
  **Files** tab, or in OneDrive under **Shared**, and download them.

Copy the ones worth keeping into `raw/inbox/` and run `kbmail raw import`. They are converted like
any other document and the wiki ingests them.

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
