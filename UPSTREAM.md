# Upstream: lharries/whatsapp-mcp

This repository is a fork of [lharries/whatsapp-mcp](https://github.com/lharries/whatsapp-mcp) by Luke Harries, MIT licensed. The original `LICENSE` (Copyright (c) 2025 Luke Harries) is kept unchanged; all changes here are released under the same license. The upstream history is preserved in git (base commit `7d6a06d`).

## Audit of the upstream project (December 2026)

| Item | Finding |
|---|---|
| License | MIT - fork, modification and redistribution allowed with the copyright notice kept |
| Activity | Last upstream commit 2025-07-13 (27 commits in total). Many open issues and PRs (about 95 open issues at audit time) with no maintainer response for over a year - treat as unmaintained |
| Structure | Go bridge (whatsmeow + SQLite + REST API on :8080) and a Python MCP server (FastMCP, stdio) that reads the bridge's SQLite directly and calls the REST API to send |
| Go dependencies | `go.mau.fi/whatsmeow v0.0.0-20250318233852-06705625cf82` (March 2025), `mattn/go-sqlite3 v1.14.24`, Go 1.24 |
| Python dependencies | `mcp[cli]>=1.6.0`, `httpx`, `requests`, Python 3.11 |
| Known breakage | WhatsApp rejects old whatsmeow builds with "Client outdated (405)" (issue #237; tracking in #382, bump PR #381 superseding #318, #315, #308, #302, #296, #294) |

### Security findings in upstream

1. **Unauthenticated send API on all interfaces.** The bridge listened on `:8080` (every interface) with no authentication; anyone on the network could send messages as the account.
2. **Arbitrary file read / exfiltration (CWE-22), issue #241.** `/api/send` accepted `media_path`, any local file path, and uploaded that file to any recipient. Combined with (1) and with an LLM client that can be prompt-injected, this was a remote file exfiltration path.
3. **AI could send without confirmation.** `send_message`, `send_file` and `send_audio_message` were MCP tools, so any prompt injection in a received message could make the client send messages.
4. **Session stored in plaintext** (`store/whatsapp.db`), giving full account access to anyone who copies it.
5. **No chat-level privacy.** Every chat, including family groups, was stored and exposed to the AI.
6. **Path handling in media download**: file names derived from message metadata without sanitisation.

### Functional issues used as input

| Upstream issue / PR | Problem | Status here |
|---|---|---|
| #237, #382, #381 | 405 Client outdated | whatsmeow bumped to `v0.0.0-20261202155347-f9f3b1a41006` with the `context.Context` API migration; `ClientOutdated` is detected and reported instead of looping |
| #344 (fixes proposed in PR #361, #367, #307) | `/api/download` 403 - the signed query string was dropped from the media URL | Direct path keeps the signed query (`extractDirectPathFromURL`, test `TestDirectPathKeepsSignedQuery`). Very old media can still 403 because WhatsApp expires it (#222) |
| #266 | LID chats show raw `@lid` JIDs and split conversations | LID → phone-number normalisation at ingestion |
| #320, #370 | Media file names based on `time.Now()` collide within the same second | Stable names derived from message ID and sanitised file name |
| #241 | Path traversal / arbitrary file send | `media_path` removed; media forwarded by message reference only, from readable chats |
| #398 and fork `wallaboohi/whatsapp-claude-bridge` | Token-protected API, media 403 fix, LID normalisation | Same ideas implemented independently here (bearer token from secret file, constant-time comparison) |
| Fork `erwinvaneijk/whatsapp-mcp` (dev-main) | Maintained fork with dependency bumps | Reviewed for direction; no code copied |

No upstream PR was merged verbatim; fixes were re-implemented against the current whatsmeow API and covered by tests.

## What was reused

- **Go bridge core**: whatsmeow client setup, QR pairing flow, event handling, history sync, `extractTextContent`, `extractMediaInfo`, `GetChatName`, media download with `MediaDownloader`, Ogg/Opus analysis for voice notes (`audio.go`), SQLite `chats` / `messages` schema (extended compatibly).
- **MCP read tools**: names and behaviour of `search_contacts`, `list_messages`, `list_chats`, `get_chat`, `get_direct_chat_by_contact`, `get_contact_chats`, `get_last_interaction`, `get_message_context` are kept for compatibility, now implemented on the permission-filtered core.
- The overall idea of "bridge writes SQLite, Python reads it".

## What was improved

- whatsmeow upgrade and context migration; Go 1.26.
- API: bound to 127.0.0.1 by default (refuses 0.0.0.0 outside an isolated Docker network), bearer token, request size limits, JSON errors.
- Sending restricted to `assistant` (owner's own chat) and `approved` (HMAC approval bound to recipient + text + expiry, single use, policy re-check, rate limits).
- Session encrypted at rest (AES-256-GCM), decrypted copy only on tmpfs; plaintext upstream session migrated and shredded.
- Ingestion: captions, quotes, mentions, polls/contacts/locations text, edits, "delete for everyone", LID normalisation, unique media names, history sync without triggering the agent.
- Account safety: test/production roles, expected phone check, handling of `LoggedOut`, `TemporaryBan` (kill switch), `ClientOutdated`, `StreamReplaced`.
- Ogg/Opus parsing: fixed OpusHead offsets and a slice-bounds panic on malformed files.
- Versioned migrations instead of one-shot `CREATE TABLE`.
- Docker healthcheck subcommand.
- Bridge roles: `BRIDGE_ROLE=assistant` runs a second, owner-only bridge for the agent's own number (stores and sends only the owner's chat, `GET /api/events` outbox for the agent); the main bridge ignores the chat with that number.

## What was added

- Per-chat permission model enforced at ingestion and on every read (`chat_policy`), new chats hidden by default.
- Assistant channel separated from data (`assistant_messages`, events outbox), loop prevention.
- The `chief` agent service: router, menus, digests, scheduler, extraction, tasks, reminders, notifications, search (FTS5), memory, media/document processing, approvals, audit, kill switch, optional AI agent with budgets.
- Official Meta Cloud API channel for a dedicated assistant number.
- MCP tools: `allowed_chats`, `activity`, `catch_up`, `search`, `group_members`, `documents`, `get_media`, `get_unanswered_messages`, `get_pending_commitments`, `get_upcoming_deadlines`, `get_daily_digest`, `get_weekly_digest`, `get_client_context`, `get_conversation_summary`, `draft_reply`, `request_send_approval`, `list_tasks`, `update_task_status`, `create_reminder`, `update_reminder`, `get_assistant_settings`.
- Tests (Go and 253 Python tests), synthetic Hebrew dataset, Docker images and compose, documentation.

## What was removed

- MCP tools `send_message`, `send_file`, `send_audio_message` and `download_media` (replaced by `request_send_approval` and the permission-checked `get_media`).
- `whatsapp-mcp-server/whatsapp.py` and `audio.py` (direct SQLite access and ffmpeg conversion without permission checks), replaced by `chief/`.
- `media_path` in `/api/send`.
- `requests` dependency.
