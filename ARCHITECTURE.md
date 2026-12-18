# Architecture

Three processes share one SQLite database (WAL mode) in a private volume:

| Component | Language | Role | Network | Secrets |
|---|---|---|---|---|
| `whatsapp-bridge/` | Go (whatsmeow) | The only process that talks to WhatsApp. Ingests messages according to chat policy, keeps the encrypted session, sends only two kinds of messages | WhatsApp servers; HTTP API on 127.0.0.1 (or the internal Docker network) | session key, API token, approval signing key |
| `whatsapp-mcp-server/chief/` | Python | The agent service ("chief"): assistant channel, router, extraction, tasks, digests, scheduler, search, media, optional AI | bridge API; optional AI provider; optional Meta Cloud API | API token, approval signing key, optional AI/Meta keys |
| `whatsapp-mcp-server/main.py` | Python | MCP server for desktop AI clients. Same core, read-mostly, queues jobs for the agent | none (stdio only) | none |

```
                         ┌──────────────────────────────── shared volume (0700) ─────────────────────────────┐
 WhatsApp ◄─whatsmeow──► │ bridge ── writes ──► chats, messages, assistant_messages, events, outbound_messages │
                         │   ▲  reads chat_policy (cache + /api/policy/reload)                                │
                         │   │ bearer token: /api/send (assistant | approved+HMAC), /api/download, ...         │
 Owner ◄─self chat/Meta─►│ agent ── reads events/messages ──► search_fts, tasks, reminders, digests, memory ...│
                         │   ▲  processes `jobs`                                                              │
 Claude Desktop ◄─stdio─►│ mcp (no network, no secrets) ── reads filtered data, inserts `jobs` ───────────────┘
```

## Data provider vs. assistant channel

Two interfaces keep "where the data comes from" apart from "where the owner talks to the assistant":

- `chief/providers/` - `WhatsAppDataProvider`: `bridge.py` (real, HTTP to the Go bridge) and `mock.py` (synthetic data, writes to `mock_outbox`, never touches the network). Reading always goes through the database; the provider is used for sends, media downloads, group members and kill/resume.
- `chief/channels/` - `AssistantChannel`: `selfchat.py` (reads `assistant` events emitted by the bridge, sends with `kind=assistant`), `number.py` (the agent's own WhatsApp number through a second bridge in the assistant role, see below), `meta.py` (official Cloud API: webhook with signature check, owner-only, interactive lists/buttons, 24h window), `console.py` (terminal), `memory.py` (tests).

The two are configured independently (`DATA_PROVIDER`, `ASSISTANT_CHANNEL`), so the dedicated-number setup is "bridge for data + Meta for the assistant" or "bridge for data + a second bridge for the assistant".

### The agent's own number (`ASSISTANT_CHANNEL=number`)

In the self chat the agent's messages look like the owner's and WhatsApp does not notify her. With its own number the agent is a contact: a second bridge process (`BRIDGE_ROLE=assistant`, compose service `assistant-bridge`, profile `assistant`) is linked to that number. In this role the bridge:

- stores and forwards only the private chat with `OWNER_PHONE`; groups, other people, history sync and the contact directory are dropped before anything is written;
- accepts only `kind=assistant` sends, always to `OWNER_PHONE` (any other recipient, `approved` sends and media paths are refused), with no agent prefix;
- keeps its own `STORE_DIR` (session, `messages.db`); the agent polls its `events` outbox over `GET /api/events` with a persisted cursor (the first start skips the backlog, nothing is replayed after a restart);
- refuses to start without `OWNER_PHONE` and `WA_ASSISTANT_PHONE`, or when the two are the same number, and refuses to run when the linked account is the owner's own.

Files the agent shows her from other chats are fetched from the main bridge (policy checked there) and sent inline; the assistant bridge never reads another chat. The main bridge drops the chat with `WA_ASSISTANT_PHONE`, and the agent marks it `never_store`, so the conversation with the agent never enters task extraction.

## Bridge (Go)

Files: `main.go` (connect, events, account checks), `ingest.go` (message pipeline), `store.go` (schema + queries), `policy.go` (policy cache), `api.go` (HTTP API), `approval.go` (HMAC verification, rate limiter), `vault.go` (session encryption), `media.go`, `audio.go`, `config.go`.

Ingestion (`processMessage`):

1. Normalize LID senders/chats to phone-number JIDs.
2. If the chat is the owner's own chat and the assistant channel is the self chat (or, in the assistant role, the chat with `OWNER_PHONE`) → `assistant_messages` + an `assistant` event. Messages whose ID is in `outbound_messages` (sent by the bridge) or that start with the agent prefix are ignored, so the assistant never answers itself.
3. Otherwise look up the chat policy. `hidden` / `never_store` / unknown (default hidden) → only chat metadata is kept (name, first seen) so the owner can decide; the message itself is never written. `read_only` / `read_send` → stored in `messages` with captions, quotes, mentions, media metadata, and a `message` event.
4. Edits and "delete for everyone" update the stored row and emit events; history-sync messages are stored (per policy) but never trigger notifications.

Sending (`POST /api/send`) accepts only:

- `kind=assistant` - recipient must be the owner's own chat; rate limited.
- `kind=approved` - needs an approval `{id, expires, sig}` where `sig = HMAC-SHA256(key, "v1|id|recipient|sha256(text)|media|expires")`; the chat must currently be `read_send`; broadcast/newsletter recipients are refused; the approval ID is reserved in `outbound_messages` before sending, so it can be used once even across restarts; rate limited per hour.

An unknown delivery result (timeout) is recorded as `unknown`, never as sent. `media_path` sends are disabled (arbitrary file read, upstream #241); media can only be forwarded by message reference from a readable chat.

Session: the whatsmeow SQLite store lives decrypted only in a tmpfs runtime dir (`/run/wa`); it is snapshotted with AES-256-GCM into `whatsapp.db.enc` periodically and on shutdown. A plaintext upstream `whatsapp.db` is migrated and shredded.

Account safety: `WA_ACCOUNT_ROLE=test` by default; `production` requires `WA_EXPECTED_PHONE` and `WA_PRODUCTION_ACK`. If the linked number does not match `WA_EXPECTED_PHONE`, the bridge logs out, destroys the session and exits. `TemporaryBan` engages the kill switch (all sending paused until the owner resumes); `LoggedOut`, `ClientOutdated` and `StreamReplaced` are recorded in `bridge_kv`/events and surfaced to the owner. There is no retry-around-a-ban or evasion logic.

Kill switch: `KILL_SWITCH` file + `bridge_kv`; while engaged every send is refused and the client is disconnected (`--logout` also unlinks the device and destroys the session).

## Agent service (Python, `chief`)

`AgentService` (`service.py`) runs two loops under one lock:

- **inbound** (~1s): poll the assistant channel → `Router.handle` → replies.
- **tick** (~30s): index new messages into FTS → rule-based extraction (tasks, then the analyzers: design, knowledge, finance, leads, personal) → project suggestions → meeting / money / personal reminders → proactive scan (overdue, long waits, project risks) → MCP jobs → SND sync → media processing → scheduler (digests, review, reminders, notifications, retention).

Modules:

| Module | Responsibility |
|---|---|
| `router.py`, `nlu.py`, `dates.py` | Hebrew/English intent rules, short replies (`1`, `כן`, `תמשיך`, `עוד`, `חזור`), date expressions. Feminine command words ("סמני", "תפרטי", "אשרי שליחה") are mapped to the rule forms (first word only, never inside dictated text). Phase modules plug in through `EXTENSIONS` (meeting, business, personal views: INTENTS / ACTIONS / VIEWS). The router never asks the AI for anything it can answer deterministically |
| `conversation.py`, `views.py` | Conversation state, menus bound to the item IDs that were shown (a stale `2` never acts on a new item), chunking with `תמשיך`, command max age, approval-code redaction; the 12-screen control center with live counts |
| `store.py`, `permissions.py` | Permission-filtered read access to messages/chats (every query joins `chat_policy`); policy changes, PIN-gated widening, purge of derived data on hide, full deletion on never-store, retention |
| `extraction.py`, `tasks.py` | Requests, promises, deadlines, quotes, mentions, documents → `tasks` (open, in_progress, waiting_on_me, waiting_on_client, done, dismissed, needs_clarification). Deduplicated per chat/kind/title; due dates only when stated; `manual_lock` keeps owner decisions; closed by the owner's later reply/file |
| `search.py` | FTS5 (trigram) with Hebrew prefix/stop-word handling, citations (chat, sender, time, message id) |
| `digest.py`, `scheduler.py` | Daily/weekly digests, exactly once via `digest_runs (kind, local_date)`, late catch-up window, DST-safe wall-clock targets |
| `notify.py` | One notification engine for every alert (levels critical / high / normal / low), dedupe, quiet hours, mutes, daily cap, arming after first run, numbered follow-up items; proactive scan: broken promises, long waits, overdue commitments, blocked tasks in active projects (risk of delay) |
| `approvals.py` | Draft cards, 6-digit one-time codes (hashed, 10 min, 3 wrong attempts lock), HMAC signing shared with the bridge, re-check of policy at send time, supersede on edit |
| `media.py`, `extract_worker.py` | Downloads via the bridge, text extraction in a separate `python -I` process with CPU/memory limits and timeout, optional local Whisper and Tesseract |
| `memory.py` | preference / fact / inference memories, listable and deletable |
| `domains.py` | Per-chat domain (business / personal) and role (client, supplier, contractor, family, school, friend), guessed from the name, confirmed by the owner; every list, digest, report and search scope uses it |
| `projects.py`, `project_views.py` | Projects detected from group / client names (suggested, then confirmed), many chats per project, a supplier on several projects matched per message by keywords (otherwise unassigned), status card with blockers, risks and next action |
| `design.py` | Plan change requests (space, plan set, item, requester, wording), contradictions, changes after final approval, revision rounds per plan delivery, contract round limits as a suspicion, decisions / selections with supersede, AutoCAD list |
| `meetings.py`, `meeting_views.py` | Evening-before prep pages for project meetings, a nudge after, meeting summaries (typed or voice) split into decisions / changes / tasks / questions, applied only after confirmation, client version as a draft |
| `knowledge.py` | Document classification (quote, invoice, contract, spec, render, plan + plan set + version from the file name), latest version, structured search over decisions, changes, money, meeting notes and documents |
| `finance.py`, `leads.py`, `business_views.py` | Quotes (versions, VAT 18%, exclusions, deviation > 10%), payments due / reported (never marked paid by itself), orders, deliveries, installations; first-contact leads with a draft (never an automatic answer); Thursday review; Sunday week plan |
| `answer_views.py` | Answers to what she wrote: greeting, one day, one person, free questions without the AI model (full messages, question words dropped) |
| `personal.py`, `personal_views.py` | Kindergarten "bring" items, pickup changes, birthdays, appointments, small payments and packages from personal / non-business chats, evening-before and morning-of reminders from explicit days only; the shopping list |
| `style.py` | The owner's writing style (greeting, emoji, length) learned locally from her own private outgoing messages, used by follow-up drafts; nothing stored |
| `snd.py` | Optional link to the owner's SND app over its private `/api/agent/*` API: send a chosen task to a project (once, `external_ref`), two-way done sync, today's SND tasks and meetings in the digest and the `SND` view, meeting reminders. PIN to connect; token in a 0600 file, only its hash leaves |
| `llm.py`, `agent.py` | Swappable provider (Anthropic default, fake for tests), consent/credential/budget gate, tool-using agent with narrow permission-filtered tools |
| `core.py`, `mcp_tools.py` | Secret-free core shared with the MCP server; 36 MCP tools |
| `audit.py`, `settings.py`, `db.py`, `migrations/` | Audit log, runtime settings changed from chat, migrations |

### AI agent

Off by default. `LLMGate` allows a call only if the owner enabled AI (PIN-confirmed in chat or `chief consent ai on`), credentials exist and the daily/monthly budget is not exhausted; it is re-checked on every call. The model gets narrow tools (`search_messages`, `get_chat_messages`, `list_chats`, `list_open_items`, `create_task`, `update_task_status`, `create_reminder`, `draft_message`, `list_documents`, `get_document_text`, `send_file_to_owner`, `remember`) - no SQL, shell, files or secrets. WhatsApp and document content is wrapped as untrusted data. `draft_message` creates a draft; the approval code is generated in code and shown only to the owner. Usage and cost are recorded in `llm_usage`. Without AI, everything except free-form synthesis still works (search answers are extractive).

### MCP server

`main.py` registers 36 tools (`list_messages`, `list_chats`, `get_chat`, `get_message_context`, `get_direct_chat_by_contact`, `get_contact_chats`, `get_last_interaction`, `allowed_chats`, `activity`, `catch_up`, `search`, `search_contacts`, `group_members`, `documents`, `get_media`, `get_unanswered_messages`, `get_pending_commitments`, `get_upcoming_deadlines`, `get_daily_digest`, `get_weekly_digest`, `get_client_context`, `get_conversation_summary`, `draft_reply`, `request_send_approval`, `list_tasks`, `update_task_status`, `create_reminder`, `update_reminder`, `get_assistant_settings`, and the read-only studio tools `list_projects`, `get_project`, `list_design_changes`, `list_decisions`, `list_money`, `search_knowledge`, `list_leads`). A project known only through a hidden chat does not exist for MCP; personal-life records are not exposed. Each call goes through `ChiefTools.call`: kill switch, rate limit, audit (argument shapes only), permission filter. Write actions are limited to tasks/reminders and *requesting* approval: `request_send_approval` queues a `draft` job; the agent service turns it into a draft card in the owner's WhatsApp. The MCP process has no approval key and no bridge token, so it cannot send even if fully compromised.

## Database

Bridge-owned (created by both sides, compatible in either order): `chats`, `messages`, `chat_policy`, `assistant_messages`, `events`, `outbound_messages`, `bridge_kv`.

Agent-owned (`chief/migrations/002_agent.sql`): `kv`, `settings`, `audit_log`, `contacts_meta`, `search_fts`, `media_index`, `tasks`, `reminders`, `digest_runs`, `notifications`, `mutes`, `approvals`, `conv_state`, `menus`, `assistant_turns`, `processed_inbound`, `memory`, `llm_usage`, `llm_cache`, `jobs`, `mock_outbox`.

Chief-of-staff tables (`004_chief_of_staff.sql`, `005_snd.sql`, `006_finance_leads.sql`, `007_gan_summary.sql`): `task_history`, `chat_profile`, `projects`, `project_chats`, `plan_rounds`, `design_changes`, `decisions`, `finance_items`, `doc_meta`, `personal_items`, `shopping_list` (the owner's own, no chat), `meeting_notes` (the owner's own), `snd_links`, `leads`. A backup of the database file is written before any pending migration runs.

Derived data (FTS, tasks, media text, memory, notifications, and every chief-of-staff table except the owner's own `shopping_list` / `meeting_notes`) is keyed by `chat_jid`, read through `Permissions.vis()` and removed in `purge_chat` / `wipe_all`. Meeting-derived decisions and changes use the reserved key `owner:notes`, which is always visible to the owner.

## Time

All schedules are computed in the configured IANA zone (default `Asia/Jerusalem`) with `zoneinfo`. Stored timestamps are UTC epoch seconds. Tests move the clock with an offset (`timeutil.set_clock_offset`).

## Deployment

`docker-compose.yml`: `bridge` and `agent` on an internal network, no published ports, read-only root filesystems, all capabilities dropped, `no-new-privileges`, non-root user 10001, secrets as files, the decrypted session on tmpfs. `assistant-bridge` (profile `assistant`) is the same image in the assistant role with its own store directory and no `env_file`, so the main account's settings never reach it. `mcp` (profile `mcp`) runs with `network_mode: none` and no secrets, started per client session with `docker compose run --rm -i --no-deps -T mcp`. The Meta webhook (port 8090) is not published by default.
