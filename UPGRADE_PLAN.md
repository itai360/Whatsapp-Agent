# Upgrade Plan - proactive chief of staff for an interior design studio

This plan comes from an audit of the existing system (`whatsapp-bridge/` and
`whatsapp-mcp-server/chief/`) against the "Proactive Chief of Staff" requirements.
The existing system is the foundation. Nothing is rebuilt, the WhatsApp session is
untouched, and every new capability extends an existing engine instead of adding a
parallel one.

## 1. What already exists and works

| Area | Existing component | Notes |
|---|---|---|
| WhatsApp connection | Go bridge (whatsmeow), shared SQLite | Bearer API, chat_policy enforced at ingestion, kill switch, encrypted session |
| Permissions | `permissions.py`, `chat_policy`, `Permissions.vis()` SQL predicate | hidden / never_store / read_only / read_send, PIN for widening, `purge_chat` |
| Interactive UI | `router.py`, `nlu.py`, `conversation.py` (menus bound to item IDs, `menu_stack`, focus) | Numbers, `עוד`, `חזור`, `תפרט`, stale-menu protection, voice commands (local Whisper) |
| Tasks | `tasks.py` (kinds followup / quote / commitment / client_wait / invoice / task) | dedupe, merge, `manual_lock`, explicit due dates only, auto-resolve with evidence |
| Extraction | `extraction.py` (rule-based, incremental rowid cursor) | requests, commitments ("אשלח עד חמישי"), fulfilment by sending a file, client_wait |
| Notifications | `notify.py` (dedupe, quiet hours, daily cap, mutes, arming to avoid history floods) | only urgent / waiting / invoice / event nudges |
| Scheduler | `scheduler.py` (exactly-once digests via `digest_runs`, catch-up, DST-safe) | daily 08:00 and weekly (Sunday) |
| Digest | `digest.py` | daily and weekly sections |
| Search | `search.py` (SQLite FTS5 over messages + media text) with citations | permission-filtered |
| Media | `media.py`, `extract_worker.py` (sandboxed subprocess), Whisper, OCR | transcripts and document text are searchable |
| Memory | `memory.py` (fact / preference / inference kept separate) | |
| Drafts and sending | `approvals.py` + bridge HMAC (`v1|id|recipient|sha256(text)|media|expires`) | single use, 10 minutes, bound to recipient and text, server-enforced |
| AI | `llm.py` (`LLMGate`: consent + credentials + budget), `agent.py` (tool use, `_untrusted`) | |
| Calendar | `calendar_events.py` (suggestions, Google link, Apple .ics) | |
| Invoices | `invoices.py` (reminders to issue invoices with details from the chat) | |
| MCP | `mcp_tools.py` (read-only, permission-filtered) | |
| Backup | `chief backup` / `chief restore` (SQLite online backup) | |

## 2. Partially exists - upgraded

| Requirement | Gap | Upgrade |
|---|---|---|
| Task statuses | no "waiting for supplier / contractor", "blocked", "cancelled" | migration 004 rebuilds `tasks` with the extended CHECK (data copied 1:1) |
| Task fields | no project, domain, importance, dependencies, change history | new columns + `task_history` table |
| Waiting For | only "owner asked a question ending with ?" | others' promises ("אשלח לך מחר את המידות"), owner requests to suppliers, promised dates, role-based status, overdue alerts |
| Proactive alerts | only on new messages | periodic `proactive.py` scan every tick: overdue, broken promises, blocked tasks, contradictions, changes after approval, meeting prep, payments, deliveries; priority levels |
| Morning digest | generic sections | business / personal split, meetings and prep, waiting both ways, changes, finance, top-3 focus, one-line-per-chat mode |
| Weekly | Sunday summary only | Thursday business review + Sunday planning (the existing Sunday run becomes planning) |
| Dashboard | 10 items | 12 items per the spec, live counts |
| Calendar | suggestions only | meeting preparation pages, sent the day before |
| Drafts | generic | follow-up drafts in the owner's style (learned from her own outgoing messages), never sent without the approval code |
| Search | messages + media | plus decisions, design changes, finance items, meeting summaries (structured knowledge) with sources |
| Voice | transcription + commands | meeting summaries from a voice note, extraction from transcripts of contacts' voice notes |
| Documents | text extraction | classification (quote / contract / invoice / plan type / ...), version from file name, project via chat link |
| Hebrew | masculine imperatives | feminine forms addressed to the owner |

## 3. Missing - new

* **Projects** (`projects.py`): detected from group names and client names, suggested for confirmation, many chats per project, a supplier in many projects without mixing (message-level keyword match, otherwise "not assigned"), stage, status card with blockers / risks / next action, honest "not enough information".
* **Design changes** (`design.py`): change requests with space, plan set, item, requester, original wording; contradictions (opposite requests on the same item); changes after final approval; revision rounds grouped by plan deliveries (not per message); contract round limits -> suspected scope overrun (never asserted as a breach); decisions and selections (models) with history; AutoCAD work list split into approved / pending / needs clarification.
* **Finance and procurement** (`finance.py`): quotes received and sent (versions kept), payments due and reported (never marked paid without evidence), orders, deliveries, installations - linked to project and supplier.
* **Meetings** (`meetings.py`): preparation page, voice-note meeting summary with decisions / tasks / changes / open questions, confirmation before applying, client version for approval.
* **Personal life** (`personal.py`): kindergarten / parents groups (bring X on day Y -> reminder the evening before), packages, shopping list, birthdays and appointments (via the calendar).
* **Business / personal separation** (`domains.py`): per-chat domain (business / personal / unknown -> ask), stored on tasks, used in every list, digest, report, search scope and AI context. Personal data never enters project cards, business reports or client drafts.
* **Leads**: first message from an unknown number asking about design services -> new lead item.

## 4. Database changes (migration `004_chief_of_staff.sql`)

All additive except `tasks`, which is rebuilt to widen the status CHECK (SQLite cannot alter a CHECK). Every row and column is copied; ids are preserved. An automatic backup of the database file is written before any pending migration runs on an existing database (`store/backups/messages-pre-v<N>-<ts>.db`, mode 0600).

* `tasks`: + `domain`, `project_id`, `importance`, `assignee`, `depends_on`, `due_suggested`; statuses + `waiting_on_supplier`, `waiting_on_contractor`, `blocked`, `cancelled`
* `task_history(task_id, ts, actor, field, old, new)`
* `chat_profile(chat_jid PK, domain, role, confirmed)` - keyed by chat_jid
* `projects`, `project_chats(project_id, chat_jid, status suggested/confirmed/rejected)`
* `design_changes`, `plan_rounds`, `decisions`
* `finance_items`
* `doc_meta`
* `personal_items`, `shopping_list`
* `meeting_notes`

Every table with message-derived data is keyed by `chat_jid`, filtered through `Permissions.vis()` and deleted in `purge_chat` / `wipe_all`.

## 5. Reused components (no parallel engines)

* tasks / follow-ups / commitments / waiting-for -> `tasks.py` (one task engine)
* alerts -> `notify.py` `notifications` table (one notification engine, new `level`)
* reminders -> `Reminders`
* meetings -> `calendar_events`
* search -> `search.py` + structured tables
* memory -> `memory.py` for facts / preferences / inferences; decisions and selections are structured records with sources
* drafts -> `approvals.py` (unchanged HMAC flow)

## 6. Implementation order

1. Audit, this plan, automatic pre-migration backup, migration 004.
2. Proactive core: domains, waiting-for upgrade, task statuses / history, proactive scan with alert levels, morning digest.
3. Project intelligence: projects, design changes, contradictions, rounds, approvals, decisions, AutoCAD list.
4. Meetings and media: preparation, voice meeting summaries, document classification, knowledge search.
5. Business: finance / procurement, leads, Thursday review, Sunday planning.
6. Personal: kindergarten, packages, shopping list, separation.
7. Integration: 12-item dashboard, MCP tools, feminine Hebrew, docs, acceptance tests.

## 7. Risks and limitations

* Detection is rule-based first (deterministic, free, works without AI consent). With AI enabled, Claude adds semantic analysis only on pre-filtered, permission-checked snippets. Rules miss phrasings they do not know - items are marked with a confidence and ask for confirmation when uncertain.
* Read receipts are not available from the bridge, so "read but not answered" is reported as "no answer detected".
* WhatsApp Business labels and catalog are not available through the multi-device API.
* Project assignment from free text is a suggestion until confirmed.
* PDF export of meeting preparation pages is a follow-up; the page is sent as a WhatsApp message.
* All tests run on synthetic data. Nothing was run against the real account from the development environment.

## 8. Status

All seven phases are implemented and tested on synthetic data (mock provider, fake model):

| Phase | What | Tests |
|---|---|---|
| 1 | audit, this plan, pre-migration backup, migration 004 | `test_upgrade.py` |
| 2 | domains, waiting-for both ways, task statuses / history, proactive scan with levels, morning digest | `test_proactive.py`, `test_digest.py` |
| 3 | projects, design changes, contradictions, rounds, approvals, decisions, AutoCAD list | `test_projects.py` |
| 4 | meeting prep, voice meeting summaries, document classification, knowledge search | `test_meetings.py` |
| 5 | finance / procurement (migration 006), leads, Thursday review, Sunday planning | `test_finance.py` |
| 6 | kindergarten, pickup changes, birthdays, appointments, packages, shopping list, separation | `test_personal.py` |
| 7 | 12-screen control center, project-risk alert, owner-style follow-ups, 7 read-only studio MCP tools, feminine Hebrew (understood and spoken), docs | `test_acceptance.py` (maps the 33 acceptance scenarios of the spec to tests) |

Deviations from the plan: the separate `proactive.py` module was folded into `notify.py` (one notification engine); calendar appointments for personal life are reminders from the chat text, not calendar writes; the meeting prep page is a WhatsApp message, not a PDF.
