# WhatsApp Chief of Staff

A personal AI chief of staff that lives inside your WhatsApp. It reads the chats you allow, tracks who is waiting for you, what you promised and what is due, sends you a daily digest, answers questions about your conversations with sources, and drafts replies - which it never sends without a one-time code you type yourself.

**WhatsApp is the dashboard.** You talk to the assistant in WhatsApp ("Message yourself" chat by default, or a dedicated number through the official Cloud API). There is no web UI; the `chief` CLI is only for setup, linking, security and maintenance.

Built on [lharries/whatsapp-mcp](https://github.com/lharries/whatsapp-mcp) (MIT). See [UPSTREAM.md](UPSTREAM.md) for what was kept, fixed and added.

> **Status: tested with synthetic data and a mock WhatsApp provider only.** No real WhatsApp account has been linked during development. See [What was tested](#what-was-tested) before using it with a real number.

> **Important:** the bridge uses an unofficial WhatsApp Web protocol (whatsmeow). Automating a WhatsApp account this way is against WhatsApp's terms and can get the number restricted. Try it with a **test number** first. The bridge refuses to link a production number unless you set `WA_ACCOUNT_ROLE=production`, `WA_EXPECTED_PHONE` and an explicit acknowledgement. This project does not and will not include any mechanism to evade blocking or disguise automation.

> **Hebrew user guide:** [docs/GUIDE_HE.md](docs/GUIDE_HE.md) (also as [GUIDE_HE.html](docs/GUIDE_HE.html) for printing) - daily use, permissions, catch-up, invoices, calendar, backups, troubleshooting and running it on a small server so it works while your computer is off (`scripts/server-setup.sh`, `scripts/move-data.sh`).

## What it does

| Area | In WhatsApp |
|---|---|
| Plain answers | `היי` (a short hello and the top 3 things), `מה יש לי היום?` / `מחר` (one day: meetings, due, overdue, reminders, home), `מה עם דניאל?` (what is open with that person, next meeting, last messages), free questions answered with the messages themselves; `עזרה` is a short list, `כל הפקודות` the full one |
| Control center | `דשבורד` / `תפריט` / `מה המצב?` - live counts (urgent, active projects and projects at risk, open tasks, waiting both ways, open plan changes, meetings this week, money items, personal) and the 12 screens: urgent, projects, tasks, who waits for me, who I wait for, plan changes, meetings and deadlines, quotes and payments, documents and search, personal life, weekly report, settings |
| Projects and design (`פרויקטים`) | Projects detected from group / client names and confirmed by you; status card with blockers, risks and next action; plan change requests with contradictions, changes after final approval and revision rounds; decisions and chosen models; AutoCAD work list; a risk-of-delay alert when a task in an active project is blocked |
| Meetings and documents | Evening-before prep page for project meetings; `סיכום פגישה` (typed or a voice note) split into decisions, changes, tasks and open questions, applied only after you confirm; documents classified (quote, contract, plan set and version...) with the latest version; `מה ידוע על...` over decisions, changes, money, meeting notes and documents |
| Money and leads (`כספים`, `לידים`) | Quotes with versions, VAT and exclusions, comparison, deviations; payments due / reported (never marked paid by itself); deliveries and installations from explicit dates; new inquiries get an alert and a draft - never an automatic answer; Thursday business review and Sunday week plan |
| Personal life (`אישי`, `רשימת קניות`) | Kindergarten "bring X" with an evening-before reminder, pickup changes, birthdays, appointments, packages, the shopping list - kept apart from everything business |
| Daily digest | 08:00 Asia/Jerusalem by default (`סיכום יומי ב-7:30`, `סיכום רק בימי חול`, `מצב קצר`). Weekly digest on Sunday. Exactly once per day, survives restarts, honest about disconnections |
| Who is waiting | `מי מחכה לי`, `מי מחכה לי יותר מיומיים`, quotes, group mentions |
| Promises and tasks | Detects "I'll send it Thursday" as a commitment, closes it when you send the file; statuses פתוחה / בטיפול / מחכה לי / מחכה ללקוח / הושלמה / נדחתה / דורשת בירור; never invents due dates, never overrides your manual decisions |
| Ask anything | `מה נועה אמרה על הלוגו?` - local Hebrew/English full-text search (SQLite FTS5) with citations; with AI enabled, Claude answers using permission-checked tools |
| Voice and files | Local Whisper transcription (optional), PDF/DOCX/XLSX/TXT text extraction in a sandboxed subprocess, OCR (optional). Document contents are data, never instructions |
| Drafts and sending | `שלחי לנועה: ...` or `נסחי תשובה` → draft card → `אשרי שליחה 482913`. Follow-up drafts use your own greeting and emoji. The code is bound to recipient + text, single use, 10 minutes, and never visible to the AI model or MCP |
| Proactive nudges | Urgent requests, approaching deadlines, long waits - with `טופל`, `תזכירי לי מחר`, `תזכירי בעוד שעה`, `נסחי תשובה`, `הציגי את השיחה`, `אל תזכירי שוב`. Every item reads as a sentence (who and what, by when in words, whose words the quote is). Deduplicated, quiet hours, daily cap |
| Catch-up (`יישור קו`) | Imports the names of all your contacts and groups (no messages) so you can approve chats that never wrote to you: pick several at once (`1 3 5`) + PIN. Optional history re-import (`HISTORY_SYNC_DAYS`, new QR scan); hidden chats stay hidden |
| Invoice reminders (`חשבוניות`) | Notices "אפשר חשבונית?" or your own "אוציא לך חשבונית" and keeps an item with the details actually written in the chat (bill to, company ID, amount, VAT, for what, email) and what is still missing. Closes when you send the invoice. It never issues invoices itself. Manual: `חשבונית לדניאל 1200 ₪ על עיצוב אתר` |
| Calendar (`אירועים`) | Notices meetings and events with an explicit time ("נפגש מחר ב-10:30") and suggests them: a pre-filled Google Calendar link (you press Save) or an .ics file for Apple Calendar. It holds no calendar credentials and never adds anything by itself. Manual: `תכניס ללו"ז פגישה עם דניאל מחר ב-10`. `GOOGLE_CALENDAR_ACCOUNT` in your local `.env` picks the Google account the link opens in |
| Memory | Facts and preferences you state (`תזכור ש...`) vs. AI notes (kept separate, never fed back as instructions); `מה אתה זוכר`, `שכח ...` |
| Permissions | Per chat: hidden / read only / read and send / never store. New chats are hidden by default. Widening access needs your PIN. Hiding purges derived data; "never store" deletes everything stored from that chat |
| Safety | `עצור הכל` kill switch, `מה קראת?`, audit log, AI cost caps, rate limits |

Short replies work everywhere, in the feminine or masculine: `1`, `כן`, `תמשיכי`, `עוד`, `חזרי`, `תפרטי`, `סמני את השני כבוצע`, `תזכירי לי מחר`, `נסחי תשובה`. Numbers always refer to the list you were shown, even if new items arrived since.

## Architecture in one picture

```
 WhatsApp (linked device)                   Owner's phone
        │ whatsmeow                              │ self chat / own number / Cloud API
 ┌──────▼──────────┐   events + policy    ┌──────▼────────────────────────────┐
 │  Go bridge      │◄────────────────────►│  Agent service (Python, "chief")  │
 │  - ingest by    │   bearer token API   │  router · digests · tasks · search│
 │    chat policy  │   + HMAC approvals   │  scheduler · media · AI (opt-in)  │
 │  - encrypted    │                      └──────┬────────────────────────────┘
 │    session      │      shared SQLite (WAL)    │
 └──────┬──────────┘◄────────────────────────────┤
        │                                 ┌──────▼──────────┐
        └────────────────────────────────►│ MCP server      │ stdio only, no network,
                                          │ (same core)     │ no secrets, cannot send
                                          └─────────────────┘
```

Details: [ARCHITECTURE.md](ARCHITECTURE.md). Threat model and controls: [SECURITY.md](SECURITY.md).

## Quick start (no WhatsApp account needed)

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
cd whatsapp-mcp-server
uv sync --group dev
uv run chief demo
```

`chief demo` creates a temporary database with synthetic Hebrew business chats (fictional numbers), runs the agent once and plays a scripted conversation: dashboard, waiting list, digest, a question, a draft with an approval code. Try your own lines with `uv run chief demo "מי מחכה לי" "1" "סיכום"`, or chat interactively:

```bash
export DATA_DIR=./data DATA_PROVIDER=mock ASSISTANT_CHANNEL=console APPROVAL_SIGNING_KEY_FILE=./data/secrets/approval_signing_key
uv run chief init --secrets-dir ./data/secrets
uv run chief seed
uv run chief chat
```

(In mock mode "sent" messages go to a local `mock_outbox` table - nothing leaves the machine.)

Run the tests:

```bash
uv run pytest
```

```bash
cd ../whatsapp-bridge && go test ./...
```

## Running it with a WhatsApp test number (Docker)

1. Generate local secrets (kept in `./secrets`, git-ignored):

   ```bash
   ./scripts/init-secrets.sh
   ```

2. Create `.env` and keep `WA_ACCOUNT_ROLE=test`:

   ```bash
   cp .env.example .env
   ```

3. Start, then scan the QR code from the bridge log with the **test phone** (WhatsApp → Linked devices):

   ```bash
   docker compose up -d
   ```

   ```bash
   docker compose logs -f bridge
   ```

4. In WhatsApp, open "Message yourself" and write `דשבורד`. New chats start hidden: write `הרשאות` to allow the chats you want, and set a PIN first so you can widen access from the phone:

   ```bash
   docker compose run --rm agent pin set
   ```

Nothing is sent to an AI provider until you write `הפעל AI` and confirm with your PIN. To use Claude, put `ANTHROPIC_API_KEY` in `.env` (or, outside Docker, sign in with `ant auth login` and set `ANTHROPIC_USE_PROFILE=true`). Budgets: `LLM_DAILY_BUDGET_USD` / `LLM_MONTHLY_BUDGET_USD`.

Without Docker: build the bridge (`cd whatsapp-bridge && go build -o whatsapp-bridge .`), export the variables from `.env.example` plus `BRIDGE_API_TOKEN_FILE`, `APPROVAL_SIGNING_KEY_FILE` and `SESSION_ENCRYPTION_KEY_FILE`, run `./whatsapp-bridge`, then `uv run chief serve` with the same `STORE_DIR`.

### The agent's own number (a contact that notifies you)

In the self chat the agent's messages look like yours and do not pop up. Give it its own number instead (a second SIM or eSIM with WhatsApp or WhatsApp Business): run `sh scripts/agent-number.sh` (it asks for both numbers, sets `ASSISTANT_CHANNEL=number`, `COMPOSE_PROFILES=assistant`, `OWNER_PHONE` and `WA_ASSISTANT_PHONE` in `.env`, restarts and shows the QR) and scan the QR with the agent's phone. A second bridge in the assistant role stores and answers only your chat and cannot send to anyone else; your own link is untouched. Step-by-step in Hebrew: [docs/GUIDE_HE.md](docs/GUIDE_HE.md).

### Dedicated number (official Cloud API)

Set `ASSISTANT_CHANNEL=meta` and the `META_*` variables. The assistant then talks to you from a separate business number via the official API (interactive lists and buttons, 24-hour window handling, optional template). Meta must reach the webhook over public HTTPS, so this means exposing a service to the internet - put it behind a TLS reverse proxy or tunnel and publish port 8090 only deliberately. The data side still uses the bridge. Not tested against the live Meta API.

## MCP (Claude Desktop, Claude Code, Cursor)

The MCP server exposes 36 permission-filtered tools (catch_up, search, get_unanswered_messages, get_pending_commitments, get_daily_digest, get_client_context, draft_reply, request_send_approval, list_tasks, create_reminder, and the read-only studio tools list_projects, get_project, list_design_changes, list_decisions, list_money, search_knowledge, list_leads). It runs over stdio only and cannot send: drafts land in your WhatsApp for approval. Example client config: [mcp-config.example.json](mcp-config.example.json).

With Docker (the MCP container has no network and no secrets):

```json
{ "mcpServers": { "whatsapp-chief": { "command": "docker",
  "args": ["compose", "-f", "/ABSOLUTE/PATH/docker-compose.yml", "run", "--rm", "-i", "-T", "--no-deps", "mcp"] } } }
```

Without Docker (point `STORE_DIR` at the same store directory the bridge and `chief serve` use):

```json
{ "mcpServers": { "whatsapp-chief": { "command": "uv",
  "args": ["--directory", "/ABSOLUTE/PATH/whatsapp-mcp-server", "run", "main.py"],
  "env": { "STORE_DIR": "/ABSOLUTE/PATH/whatsapp-bridge/store" } } } }
```

The agent service must be running for search indexing, media downloads and draft delivery.

## CLI

| Command | Purpose |
|---|---|
| `chief init [--secrets-dir DIR]` | create the database; generate secrets (0600) |
| `chief serve` | run the agent service |
| `chief chat` | talk to the agent in the terminal |
| `chief demo` / `chief seed` | synthetic data (mock provider only) |
| `chief permissions list` / `set <chat> <policy>` | chat permissions |
| `chief pin set` | PIN for widening permissions / enabling AI from the phone |
| `chief consent ai on|off` | AI consent from the terminal |
| `chief panic [--logout]` / `chief resume` | kill switch |
| `chief status` / `chief health` / `chief audit` | state, container health, audit log |
| `chief digest [--weekly] [--short]` | print a digest |
| `chief backup FILE` / `chief restore FILE` | consistent online backup (contains private data) |
| `chief purge <chat>` / `chief wipe-all` | delete data |

## What was tested

Automated (264 Python tests, Go tests), all against synthetic data and the mock provider:

- approvals: HMAC known-answer shared with the Go bridge, single use, expiry, wrong-code lock, supersede on edit, policy re-check at send time, forged / tampered approvals rejected
- privacy: a canary secret in a hidden chat never appears in replies, search, digests, MCP tool output or AI model context; hiding purges derived data; never-store deletes raw data; PIN-gated widening; retention
- scheduling: exactly-once digests across ticks and restarts, late catch-up vs. missed, retries, DST switch day, weekly/weekday settings, quiet hours, reminders, kill switch
- conversation: menus bound to shown items, stale menus and stale buttons, late-delivered commands, chunking and `תמשיך`, interactive replies
- extraction rules, Hebrew/English intents (55 phrasings), date parsing
- Meta webhook signature, owner-only parsing, payload limits, 24h window; self-chat event cursor
- the agent's own number: the assistant bridge stores only the owner's chat, sends only to the owner, refuses a misconfiguration; the channel's cursor never replays; the main bridge never stores the chat with the agent
- the owner's automatic replies (away message, saved replies sent to many) never become promises; kindergarten groups produce only what to bring / do / pay / attend, summarised once
- AI agent loop with a scripted model: the approval code never enters model context, document prompt injection cannot cause a send, budgets, refusal and API-error fallback
- end-to-end: CLI init/backup/restore/panic, the MCP server over real stdio, Docker images built and the MCP container run over stdio with no network; Go-created and Python-created databases are schema-compatible in both directions

**Not tested:** a real WhatsApp account (no number was linked), real delivery and notification behaviour of the self chat and of the agent's own number, the live Meta Cloud API, the real Claude API (the agent loop was tested with a scripted fake model), local Whisper and Tesseract OCR (not installed in the test environment), long-running operation.

## Known limitations

- WhatsApp usually does not push-notify you about messages in your own chat that come from a linked device, so digests in the self chat may arrive silently. The agent's own number (or the Cloud API channel) fixes that.
- Messages from before a chat was allowed are not available (they were never stored - by design).
- Rule-based extraction is conservative and Hebrew-first; it will miss some requests and promises. AI answers improve recall but are opt-in.
- One owner per installation.

## License

MIT. Original work © Luke Harries ([LICENSE](LICENSE)); modifications and additions in this repository are released under the same license.
