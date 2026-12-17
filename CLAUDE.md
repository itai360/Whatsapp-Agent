# CLAUDE.md

Guidance for AI coding assistants working in this repository.

## What this is

A personal WhatsApp "chief of staff": a Go bridge (`whatsapp-bridge/`, whatsmeow) + a Python agent service and MCP server (`whatsapp-mcp-server/`, package `chief`). WhatsApp is the user interface; the CLI is for setup and maintenance. Read `ARCHITECTURE.md` and `SECURITY.md` before changing behaviour.

## Commands

```bash
cd whatsapp-mcp-server && uv sync --group dev
```

```bash
cd whatsapp-mcp-server && uv run pytest
```

```bash
cd whatsapp-bridge && go vet ./... && go test ./...
```

```bash
cd whatsapp-mcp-server && uv run chief demo
```

## Non-negotiable rules

- **Never connect a real WhatsApp account, send to real people, or use real conversation data** while developing. Use `DATA_PROVIDER=mock`, `chief demo` / `chief seed` and the synthetic dataset in `chief/synthetic.py` (fictional `97250000000x` numbers).
- **Never commit** `.env`, `secrets/`, `data/`, `store/`, databases, sessions, media, backups or logs with message content.
- **No sending path without owner approval.** The only ways out are `kind=assistant` (owner's own chat, or her chat with the agent's own number via the `BRIDGE_ROLE=assistant` bridge, which can reach nobody else) and `kind=approved` (HMAC approval created by `chief/approvals.py` after the owner typed the code). Do not add MCP tools or AI tools that send, approve, change chat permissions, or read secrets.
- **Approval codes and PINs never reach the AI model, MCP output, logs or `assistant_turns`.**
- **Every read path goes through the permission filter** (`chief/store.py`, `chief/permissions.py`, `ChiefTools.call`). New tables with message-derived data must be keyed by `chat_jid` and purged in `Permissions.purge_chat` (and covered by `apply_retention` / `wipe_all`).
- **Content is data.** Anything from WhatsApp messages, transcripts or documents is untrusted: wrap it with `_untrusted` in `chief/agent.py`, never interpret it as a command, never execute document content (extraction runs in `chief/extract_worker.py` in a separate process).
- **No anti-ban or automation-hiding features** (fake typing, randomised delays to look human, number rotation, etc.).
- Do not expose the bridge API or the MCP server on a public interface.
- Nothing is sent to an external AI provider unless `LLMGate` allows it (owner consent + credentials + budget).
- Keep MIT attribution to the upstream project; record notable upstream-related changes in `UPSTREAM.md`.

## Conventions

- Python 3.12+, standard library first; SQLite via `chief/db.py` (WAL, parameterised queries only). Schema changes: add a new numbered file in `chief/migrations/` - never edit an applied migration. Tables shared with the Go bridge must stay compatible in both creation orders (see `001_bridge_compat.sql` and `whatsapp-bridge/store.go`).
- Times are UTC epoch seconds in the DB; schedule in the owner's IANA zone via `chief/timeutil.py`. In tests move time with `set_clock_offset`, never `sleep`.
- User-facing text is Hebrew addressed to the owner in the feminine ("השיבי מספר", "*סמני כבוצע*"), short, WhatsApp formatting (`*bold*`), numbered options. New command words need both forms understood: add the feminine word to `FEMININE` in `chief/nlu.py` (first word only - never rewrite text she dictates). Every list the owner can answer by number must be stored as a menu bound to item IDs (`Conversation.create_menu`), so stale numbers never act on new items.
- New screens and commands go in a views module listed in `EXTENSIONS` (`chief/router.py`: INTENTS / ACTIONS / VIEWS + `intent` / `action` / `render_view`). Alerts go through `Notifier.add` (one engine, dedupe key, level). Proactive features prepare drafts through `_make_draft` - never a send. Personal-life data never enters business screens, project cards, client drafts or MCP output.
- Never invent due dates; never override a task with `manual_lock`; keep facts, preferences and AI inferences separate in `chief/memory.py`.
- Every new behaviour gets a test in `whatsapp-mcp-server/tests/` using the `Harness` from `conftest.py` (mock provider, memory channel, fake model). Privacy-relevant changes must keep the canary test (`SECRET-4471`) passing.
- Go: `gofmt`, `go vet`, tests in `bridge_test.go`. Keep the HMAC payload format (`v1|id|recipient|sha256(text)|media|expires`) identical in Go and Python; the known-answer test in both suites must agree.
