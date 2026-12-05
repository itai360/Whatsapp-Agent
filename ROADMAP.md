# Roadmap

Status today: everything below "Done" runs against synthetic data and a mock provider, with 155 Python tests and Go tests. Nothing has been run against a real WhatsApp account yet.

## Next - validation with a test number (needs the owner)

1. Link a **test** WhatsApp number (`WA_ACCOUNT_ROLE=test`, `WA_EXPECTED_PHONE` set) and run for a week with a few allowed test chats.
2. Check in real conditions: self-chat delivery and whether notifications arrive, history sync volume, LID normalisation, media download (incl. old media 403), edits/deletes, reconnects, a restart during the 08:00 digest.
3. Measure extraction precision/recall on real phrasing (Hebrew slang, voice notes) and tune rules.
4. Try the dedicated-number channel with the official Cloud API (Meta test number + webhook behind a TLS tunnel).
5. Enable AI with a small budget and review the audit log and cost reports.

Only after that, and with explicit approval: link the production number (`WA_ACCOUNT_ROLE=production`, acknowledgement variable).

## Short term

- Install and test local Whisper (`--extra voice`) and Tesseract OCR (`--extra ocr`) in the agent image; measure CPU/RAM on the target host.
- Encrypt the SQLite database at rest (SQLCipher) or document a host-level full-disk encryption requirement in the installer.
- Encrypted backups (`chief backup --encrypt`).
- Better per-contact client cards: projects, last quote, open items, preferred tone (owner-confirmed facts only).
- `ערוך` with AI-assisted rewriting ("קצר יותר", "רשמי יותר") while keeping the approval binding.
- Calendar export (ICS) for deadlines and meetings.

## Medium term

- Optional web/mobile read-only view for long lists (still no sending from it).
- Multiple assistant channels at once (self chat + dedicated number) with one conversation state.
- Smarter grouping in digests (by client/project), learning from "אל תזכיר שוב" and snoozes.
- Prompt caching and batch processing for AI extraction to cut cost.
- Structured outputs for AI extraction with confidence scores, shown as "AI inference" until the owner confirms.
- Signed release images and SBOM; dependency update automation.

## Not planned

- Automatic replies to contacts.
- Bulk messaging, broadcasts, scraping of contacts or groups.
- Any mechanism to evade WhatsApp's automation detection or bans.
- Exposing the MCP server or the bridge API to the internet.

## Done

- Hardened bridge: whatsmeow update, token API, policy-at-ingestion, assistant channel, encrypted session, approvals, rate limits, kill switch, account role checks.
- Agent service: dashboard and menus, digests and scheduler, follow-ups and tasks, search with citations, documents, memory, permissions, drafts with one-time codes, notifications, audit.
- Official Cloud API channel (tested with mocked HTTP and webhooks only).
- MCP server with 29 permission-filtered tools; upstream send tools removed.
- Docker images and hardened compose; tests and synthetic data.
