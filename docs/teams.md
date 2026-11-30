# Teams chats

Teams chats feed the same pipeline as email. Each chat-day becomes one record (`source: teams`,
thread = the chat), so labeling, rules, KB selection, people inference and the wiki work unchanged.
Getting the messages out is the hard part, and it depends on what your tenant allows.

## Which route? (no access to the Entra ID portal is fine)

| route | you need | gets you | effort |
|---|---|---|---|
| **A. Graph PowerShell script** (`teams.via: powershell`, default) | the `Microsoft.Graph.Authentication` module (per-user install, no admin), and a tenant that lets Microsoft's own "Microsoft Graph Command Line Tools" app read your chats | all your 1:1, group and meeting chats, with delta runs | low once working |
| **B. Outlook hidden folder** (`teams.via: outlook`) | classic Outlook whose profile exposes `TeamsMessagesData` | chat copies stored in your mailbox | low, works only on some profiles |
| **C. Share to Outlook** | nothing | the threads you choose, as normal mail | per thread |
| **D. Pasted text** (`kbmail teams import-text`) | nothing | any chat you copy from the Teams window | per chat |
| **E. Meeting transcripts** (`.vtt` / `.docx` into `raw/inbox/`) | transcripts enabled for the meeting | what was said, by whom | per meeting |
| F. Own app registration (`teams.via: graph`) | an Entra app that IT registers for you | same as A | needs IT |
| **G. Power Automate flow → OneDrive folder** (`teams.via: folder`) | Power Automate with the Teams and OneDrive for Business connectors (standard, no premium licence) | new messages in chats you are in, every few hours | build the flow once (15 min) |
| H. IT export (eDiscovery PST) | IT runs a content search on your chats and gives you a PST | history, as far back as retention keeps it | one request to IT |

Start with the A test. If it fails, use B–E or G. These can be combined: for example A for chats, and
E for meetings.

**Graph blocked and mailbox on-premises?** Then A, F and Graph Explorer are out. B and C need an
Exchange Online mailbox, so they are out too. With an on-premises mailbox, Teams keeps your chat
copies in cloud storage, not in your mailbox, and Share to Outlook is reportedly not offered. What
is left:

1. **G** for ongoing chats, with no copying. Set it up once and it runs unattended.
2. **H** once, if you need older history.
3. **E** for meetings, and **D** for any one-off chat G does not cover.

## A. Graph PowerShell script

`scripts/teams-export.ps1` (installed by `kbmail init`) signs in with **Microsoft's own** Graph
PowerShell app, so you don't register anything. It asks only for delegated `Chat.Read` +
`User.Read`, so it can only read chats you are a member of. It saves the raw Graph responses as
JSON under `data/teams-graph/` (git-ignored), and `kbmail teams import` turns them into records.

```powershell
Install-Module Microsoft.Graph.Authentication -Scope CurrentUser   # once; no admin rights needed
cd C:\kb
.\scripts\teams-export.ps1 -Test        # signs in; prints "OK: ... Chat.Read works" if your tenant allows it
kbmail teams export                     # runs the script (last 30 days first time, then deltas) + imports
```

- **Delta:** the script remembers its last run in `data/teams-graph/since.txt` (1 hour overlap;
  kbmail de-duplicates by message id). `-Days N` overrides it. `kbmail sync --teams` (or
  `sync.teams: true`) includes this route.
- **Sign-in:** a browser window, or `-DeviceCode` to sign in with a code. Graph PowerShell normally
  remembers the sign-in for later runs. If it asks again, sign in again.
- **Run it yourself:** `.\scripts\teams-export.ps1`, then `kbmail teams import`. This is useful if
  the script needs a different PowerShell, or if you schedule it.

If `-Test` fails:

| message | meaning | what to do |
|---|---|---|
| "Need admin approval" / `AADSTS65001` / consent required | your tenant blocks users from granting Chat.Read to that app | ask IT to grant consent for "Microsoft Graph Command Line Tools" (Chat.Read, User.Read), a one-click admin action, or use B–E |
| `Install-Module` blocked (no PowerShell Gallery) | package source blocked | ask IT for the module, or use B–E |
| "different language mode than the module manifest", "ConstrainedLanguage", or the script says it runs in Constrained Language Mode (exit code 5) | application control (WDAC/AppLocker) only lets IT-approved modules load | a security control: don't try to get around it. Use B (`kbmail teams probe-outlook`) or C–E, or ask IT to allow-list the Microsoft-signed `Microsoft.Graph.Authentication` module |
| "running scripts is disabled" | execution policy | `kbmail teams export` already passes `-ExecutionPolicy Bypass` for this process. If a group policy enforces signing, use B–E |

**Graph Explorer** (https://developer.microsoft.com/graph/graph-explorer) is the same idea in a
browser, if your tenant allows it. Run `GET https://graph.microsoft.com/v1.0/me/chats/{chat-id}/messages`,
save the response as a `.json` file, and run `kbmail teams import <file>`. The importer accepts any
saved Graph chat or chatMessage JSON.

Don't paste another app's client ID into `teams.client_id` to get around the missing
registration. That impersonates the other app and usually breaks your company's IT policy. The
script uses Microsoft's own tool as intended.

## B. Outlook hidden folder (experimental)

This needs only Python and Outlook COM (the same as the mail export), so it often works where
PowerShell modules are blocked. It needs an Exchange Online mailbox: with an on-premises mailbox
the folder is not in your mailbox at all (use G or H).

Exchange keeps a compliance copy of Teams chats in a hidden mailbox folder (`TeamsMessagesData`).
Some classic Outlook profiles expose it to COM, many don't:

```powershell
kbmail teams probe-outlook                       # tells you whether yours does (and your cache mode)
kbmail teams export --via outlook --days 30      # if it does
```

## C. Share to Outlook

Needs an Exchange Online mailbox. Users with on-premises mailboxes report that the option is
missing, and Microsoft support has confirmed this in community threads.

In Teams, use **… → Share to Outlook** on an important message or thread and send it to
yourself. The next `kbmail export` picks it up like any mail, so labels, rules and the KB pipeline
apply. A rule on the subject or sender pattern of these mails can route them to the right area.
Teams' "missed activity" notification emails also arrive in Outlook. They are only snippets, but
they show which chats are worth exporting with D.

## D. Pasted chat text

Open the chat, select the messages (or Ctrl+A in the message pane), copy, and paste into a text
file named after the chat. Then:

```powershell
kbmail teams import-text "C:\kb\raw\inbox\Payment cut-over.txt"      # title = file name, or --title
```

The parser understands the common copy formats: `[10/27/2026 9:30 AM] Name: text`,
`Name` / `time` / `text` on separate lines, ISO-style dates (`2026/10/27 9:30`), and Chinese
dates and times (`2026年10月27日 下午 1:05`). Text it can't split becomes one message. Speakers are matched to email addresses already seen in your mail, so people
inference links them up. Re-importing the same paste (or an overlapping one) doesn't create
duplicates.

## E. Meeting transcripts

In the meeting's **Recap** (or the chat's Files/Recordings), download the transcript as `.vtt` or
`.docx` and drop it into `raw/inbox/`. Then run `kbmail raw import`. A `.vtt` becomes
`raw/docs/<name>.md` with speakers and timestamps, and the wiki ingests it like any other source
(`/kb-wiki-ingest`).

## F. Own app registration (if IT does it for you)

Ask IT for a public-client app with delegated `Chat.Read` + `User.Read` and "Allow public client
flows". Put its ids in `kbmail.yaml` (`teams.via: graph`, `teams.client_id`, `teams.tenant`) and
install the Teams extra (`uv tool install -e ".[teams]"`). Then run `kbmail teams export`. The
first run shows a device code. The token is cached in `state/msal_cache.bin` (git-ignored).

## G. Power Automate flow → OneDrive folder

For tenants that block Graph sign-in from scripts, or where the mailbox is on-premises. A scheduled
flow that you own reads your recent chats through the Microsoft Teams connector and saves them as
JSON files in your OneDrive. The OneDrive sync client brings them to your PC, and kbmail imports
them. Nothing signs in to Graph on your PC, and no Exchange Online mailbox is involved.

**Is it allowed?** Power Automate is governed by IT separately from Graph: DLP policies decide
which connectors may be used together. If you can save and run the flow below, the Teams and
OneDrive for Business connectors are allowed for you. If the flow is blocked by a DLP policy or
disabled by an admin, that is a control. Stop there and use D/E, or ask IT. The flow reads only
chats you are a member of, and the files stay in your own OneDrive.

### Build the flow (once)

On https://make.powerautomate.com: **Create → Scheduled cloud flow**, repeat every **3 hours**. Add
these actions in order. "Expression" means the *fx* box, typed exactly as shown:

1. **Microsoft Teams → List chats.** For *Chat Types* and *Topic*, choose the options that
   include all chats.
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

The flow asks every chat for new messages. A chat's `lastUpdatedDateTime` in List chats can't be
used to skip quiet chats: it changes only when the chat is renamed or its members change, not
when someone posts. Each run costs about two actions per chat. Power Automate limits actions per
user per day, so with many chats keep the schedule at a few hours rather than every few minutes.

Send a message in any chat, then **Save → Test → Manually**. `/kb-teams` in OneDrive should get one
`.json` file per chat with messages in the last 4 hours. Open one: it holds `"chat"` (id, topic)
and `"messages"`, each with `createdDateTime`, `from` and `body`.

### On the PC

Make sure the OneDrive sync client syncs `kb-teams`. If you use Files On-Demand, right-click the
folder and choose **Always keep on this device**. Then, in `kbmail.yaml`:

```yaml
teams:
  via: folder
  import_dir: "%OneDriveCommercial%/kb-teams"   # or the full path, e.g. C:/Users/me/OneDrive - Contoso/kb-teams
sync:
  teams: true                                    # kbmail sync imports the folder each run
```

`kbmail teams export` (or `kbmail sync`) imports every file in the folder and moves it to
`kb-teams/_imported/`, so each file is read once. Delete `_imported` whenever you like. The
4-hour look-back on a 3-hourly flow overlaps by an hour, and kbmail de-duplicates by message id.

### Limits

- **Starts from now.** The flow only picks up messages from the look-back window, at most 50 per
  chat per run. For older history use H, or D for a few chats.
- **Busy chats:** if a chat gets more than 50 messages within the 4-hour window, the oldest are
  missed. Run the flow every hour with a 2-hour look-back (`-2` instead of `-4`).
- **Gaps:** if the flow is turned off or its runs fail, the messages in between are not saved. A
  connection that needs a fresh sign-in is a common cause, and the flow's run history shows the
  failures. Run it once with a longer look-back, such as `addHours(utcNow(), -48)`, to catch up.
- **Chats only.** Channel posts are not covered, so use C or D for important channel threads.
- Each file holds the message text plus attachment names and links, like route A. File contents
  stay in OneDrive.

## H. IT export (eDiscovery PST)

For history before G was set up. IT (a compliance or eDiscovery admin) can search your Teams chats
with Microsoft Purview and export them as a PST. This works for on-premises mailboxes too, because
the chat copies live in Microsoft 365 cloud storage. Open the PST in classic Outlook (**File →
Open & Export → Open Outlook Data File**), then:

```powershell
kbmail teams probe-outlook                        # looks for the Teams folder in every open store, PSTs included
kbmail teams export --via outlook --days 3650     # import everything in it
```

This reads the PST with route B's code, which looks for a folder named `TeamsMessagesData` or
`Team Chat` up to three levels down. If `probe-outlook` finds nothing, this export uses a layout
kbmail doesn't know yet. Note the folder names Outlook shows for the PST, so the lookup can be
extended. Afterwards, close the PST again (**right-click → Close**).

## Not supported, on purpose

- **Reading the Teams client's local cache** (IndexedDB/LevelDB under `%LOCALAPPDATA%`), and UI
  automation: undocumented, breaks with every update, and very likely against policy.
- **Channel messages via Graph:** they need `ChannelMessage.Read.All`, which only an admin can
  grant. Use C or D for important channel threads.
- **Another app's identity**, such as a client id copied from a different tool, or a token taken
  from the browser or the Teams client: it impersonates that app and gets around the controls
  that blocked Graph.
- `/me/chats/getAllMessages`: application-only and metered.

## Things to know

- Chat messages are short and informal. Labeling and selection work better on chat-days than on
  single messages, which is why that is the unit.
- Triage ("needs reply") is mail-centric. `/kb-suggest` cross-checks whether something was already
  answered in Teams when Teams records exist.
