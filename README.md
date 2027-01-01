# Yue

**An owner-first Telegram AI assistant with encrypted local conversation storage, explicit consent controls, persistent memory, and replaceable inference providers.**

> **Project status:** Experimental personal project. The owner-private text pilot remains the default. Optional selected guest DMs and selected Telegram groups are implemented behind independent owner allowlists and participant consent gates; they are dormant when the allowlists are empty. Yue is not a public, unrestricted Telegram bot and has not undergone an independent security audit.

Yue is a Python application built around a local conversation and memory layer. It can run as an interactive terminal assistant or connect to Telegram through **MTProto** using a Telegram user account. Model inference is provider-pluggable: the application defaults to a deterministic, no-network mock provider, while external providers can be selected after their privacy configuration has been reviewed.

“Local-first” describes where the application state is managed. It does **not** mean that every model runs on the device: when an external provider is enabled and the relevant privacy checks pass, selected conversation context is transmitted to that provider for inference.

## Current capabilities

| Area | Status | Notes |
|---|---|---|
| Local terminal chat | Implemented | Interactive conversation through the `companion` CLI. |
| Conversation history | Implemented | SQLite-backed, with message and memory text encrypted before database writes. |
| Persistent memory | Implemented | Create, list, edit, retrieve, and delete memories; sensitive memories are local-only and excluded from model context. |
| Inference providers | Implemented | Deterministic local mock, Google Gemini Developer API, and an OpenRouter adapter. No automatic provider fallback is configured. |
| Telegram connection | Implemented for restricted pilots | Telethon/MTProto user account, paired owner, plus optional owner-selected guest DMs and groups. This is not a Bot API integration. |
| Owner-private Telegram consent | Implemented | Separate, versioned local-storage and external-AI grants. |
| Selected guest DMs | Experimental / opt-in | Only positive user IDs explicitly allowlisted by the owner; local Mock is the default, with separate guest-only Gemini and third-party egress switches plus per-guest consent. |
| Selected groups | Experimental / opt-in | Only negative group IDs allowlisted by the owner; an administrator must approve the group and each participant must opt in for that group. |
| Local terminal image analysis | Available behind explicit action and privacy checks | Requires an image-capable provider. Selected images may leave the device if the provider gate permits the request. Telegram image handling is not enabled. |
| Linux migration and service assets | Experimental / readiness work | Encrypted migration-bundle and systemd assets exist; a production deployment and recovery process still need owner-side validation. |

### Telegram pilot boundaries

The owner-private listener accepts only new private text messages from the paired owner. Optional guest-DM and group handlers are registered only for explicitly configured allowlists. They remain dormant when those allowlists are empty. Channels, media, images, stickers, voice notes, video, history backfill, catch-up and proactive messaging remain disabled.

The consent flow separates permission to store content locally from permission to send content to an external AI provider:

| Command | Purpose |
|---|---|
| `/start` or `/privacy` | Show the local-storage notice. |
| `/consent` | Grant local-storage consent after reviewing the notice. |
| `/ai-privacy` | Show the separate external-AI processing disclosure. |
| `/ai-consent` | Grant external-AI processing consent after reviewing that disclosure. |
| `/ai-stop` | Revoke external-AI consent while retaining local conversation data. |
| `/stop` | Revoke both grants and delete the local conversation scope for that chat. |
| `/help`, `/about`, `/status` | Show help, pilot information, and current status. |

Revoking consent prevents future processing. It cannot recall content already transmitted to an external provider or erase provider-side records. The same caveat applies to deletion from the active local database: backups and filesystem snapshots are separate copies and need their own retention process.

### Selected group pilot

Group processing is deliberately narrower than a general group chatbot:

- The owner must add the group's **negative Telegram ID** to `TELEGRAM_ALLOWED_GROUP_IDS`. No other group is eligible.
- A group owner/administrator must verify the group's description discloses Yue's AI presence and the message-processing boundary, then send `/yue-approve` in that group.
- Each participant who wants Yue to process their messages must read `/yue-privacy` and send `/yue-enable` in that group. The grant is scoped to the group and the currently selected provider. In local validation mode it covers local storage and the deterministic Mock adapter only; in external mode it covers the separately disclosed provider processing.
- Yue responds only to that opted-in participant's text when they directly mention Yue or reply to one of Yue's messages. Both triggers are supported.
- Yue keeps the same shared core personality in groups and selected guest DMs; only owner-specific relationship framing and private memories are isolated. In groups, the configured owner is identified internally as `Verified owner (Dad)`, and no other participant is addressed as Dad. Brief first-person theatrical stage directions are a regular part of Yue's voice in playful or social exchanges across approved audiences, while serious and technical replies remain direct.
- Ordinary group conversation, messages from non-opted-in participants, media, attachments, stickers, voice, video, and history backfill are not stored or sent for inference. No full member roster is collected.
- `/yue-stop` revokes that participant's group opt-in and deletes the entire locally stored group transcript and any group-derived memories. `/yue-revoke` lets an administrator revoke the group's approval and clear its local transcript. Content already sent to an external provider cannot be recalled.
- The first v1.7 database upgrade deletes legacy group roster snapshots, old group consent rows, prior group transcripts and memories derived from those old group scopes. Owner-private and guest-DM history are preserved; this one-time migration is recorded.

For external-provider mode, any group description must accurately describe the provider and audience restrictions. Do not use the external-mode description below for a local-only validation group.

Suggested group description for local-only validation:

> Yue is an AI-powered assistant being tested in this group in local-only mode. Only text messages from members who read `/yue-privacy` and individually opt in with `/yue-enable`, when directly mentioning or replying to Yue, may be stored in encrypted local SQLite. A deterministic local test adapter returns a fixed diagnostic response; it is not a language model and does not inspect message content. No group content is sent to Google, Gemini, or another external AI service. Ordinary group messages and messages from non-opted-in members are ignored. Use `/yue-stop` to withdraw; withdrawal deletes the locally stored group transcript.

Suggested group description text for a separately approved external-provider deployment (adapt it before adding Yue):

> Yue is an AI-powered assistant in this group. This integration is intended only for eligible adult audiences and must not be used where the Gemini API client is directed to or likely to be accessed by people under 18. Only text messages that a member sends when directly mentioning or replying to Yue after individually opting in with `/yue-enable` may be stored encrypted locally and included with opted-in group context in a request to the operator's Google Gemini Paid API to generate a reply. Ordinary messages and messages from non-opted-in members are ignored. Read `/yue-privacy` for details; use `/yue-stop` to withdraw. Withdrawal deletes the locally stored group transcript. The operator must also verify that this application is being used for a permitted professional or business purpose, not consumer use.

Group pilot commands: `/yue-privacy`, `/yue-approve`, `/yue-status`, `/yue-revoke`, `/yue-enable`, and `/yue-stop`. Group inference always uses a provider instance separate from the owner's private provider. It defaults to a deterministic local Mock adapter even when `TELEGRAM_GROUP_LOCAL_VALIDATION` is false; turning that legacy flag off never enables external AI. The Mock adapter is not an LLM, does not inspect or echo messages, and makes no network requests; its fixed response verifies routing rather than personality quality. `TELEGRAM_GROUP_AI_ENABLED=true` is the separate explicit switch for the Google Gemini group adapter and defaults to false. Local-mode opt-ins are provider-specific and do not authorize later external inference; participants must read the then-current notice and opt in again after any provider change. External Gemini group processing remains separately policy-gated. Google's Gemini API Additional Terms restrict API use to professional or business purposes (not consumer use), require the developer to be at least 18, and prohibit API clients directed towards or likely to be accessed by under-18s. Do not set operator attestations to unlock this path unless those conditions genuinely apply to the project and intended audience; the application does not verify ages.

### Selected guest DMs

The owner may separately allowlist positive Telegram user IDs with `TELEGRAM_ALLOWED_DM_USER_IDS`. Each guest DM uses its own `/start` or `/privacy`, `/consent`, `/ai-privacy`, `/ai-consent`, `/ai-stop`, and `/stop` flow. Guest DMs have a separate provider instance and `ConversationService`, isolated from the owner's private chat and from group inference. The default is a deterministic local Mock adapter; `/consent` permits local processing in that mode and no external service receives content. External Gemini processing requires both `TELEGRAM_GUEST_DM_AI_ENABLED=true` and `TELEGRAM_GUEST_DM_THIRD_PARTY_EGRESS_ENABLED=true`, plus that guest's separate `/ai-privacy` and `/ai-consent`. This route is only for an eligible professional/business use case, not consumer use, and the API client must not be directed toward or likely to be accessed by under-18s; Yue does not verify ages. The guest-only egress override does not widen owner-private or group egress. A group allowlist does not authorize a private DM, and a guest-DM allowlist does not authorize a group. Unknown users are ignored before their message text is inspected.

## Architecture

The application is organised as a modular Python application. Telegram is an input/output adapter; conversation orchestration, memory, privacy decisions, storage, and inference-provider selection are kept in separate modules.

```mermaid
flowchart TD
    CLI[Local terminal CLI] --> SERVICE[Conversation service]
    TG[Telegram MTProto listener] --> ACCESS[Owner and consent gates]
    ACCESS --> SERVICE
    SERVICE --> CONTEXT[Bounded history and memory context]
    CONTEXT --> PRIVACY[Data classification and egress policy]
    PRIVACY --> PROVIDER[Selected inference provider]
    SERVICE <--> DB[(SQLite database)]
    DB --- VAULT[Fernet encryption for message and memory text]
    PROVIDER --> RESPONSE[Assistant response]
    RESPONSE --> CLI
    RESPONSE --> TG
```

### Main components

- `app/core/` — conversation orchestration, persona loading, context construction, pacing, and scheduling policy.
- `app/database/` — SQLite schema, encrypted message and memory persistence, retrieval, and memory safety checks.
- `app/inference/` — provider interface, registry, Gemini and OpenRouter adapters, privacy checks, and local image-input handling.
- `app/security/` — encryption vault, credential-store integration, and encrypted migration bundles.
- `app/telegram/` — MTProto connection, owner pairing, access checks, consent records, privacy notices, and the private text listener.
- `tests/` — unit and integration-style tests using controlled fixtures and mocked provider calls; the test suite does not require a live Telegram login or make live Gemini requests.
  Tests use the generic synthetic persona at `tests/fixtures/personality.md`; an operator’s local `personality.md` stays private and is not required by CI.
- `deploy/` and `scripts/` — Linux service and maintenance assets. Treat these as deployment-readiness material until the target host has been independently tested.

## Privacy and security model

Yue uses layered controls, but this is an experimental system rather than a security-audited product.

- **Encrypted content at rest:** message and memory text is encrypted with Fernet before it is written to SQLite. On Windows, the encryption key is stored through the operating-system credential store. The Linux service template uses a systemd-provided encrypted credential for its headless credential store.
- **Visible database metadata:** encryption does not hide all SQLite metadata. Row identifiers, conversation and session references, roles, categories, sensitivity labels, and timestamps may remain visible. Protect the database file, host account, disk, and backups.
- **Separate external inference boundary:** when an external provider is selected, the latest message, bounded recent transcript, relevant non-sensitive memories, and persona/system instructions may be included in the provider request. The database file itself is not uploaded as a database.
- **Fail-closed provider policy:** external data egress requires a provider-specific privacy profile and classification checks. Telegram additionally requires a separate `/ai-consent` grant. No silent provider fallback is configured.
- **Sensitive-data filtering:** sensitive memories are excluded from provider context, and content checks block some common credential and sensitive-data patterns. These checks are heuristic and are **not** complete data-loss prevention. Do not send passwords, login codes, API keys, financial credentials, medical records, or other highly sensitive information.
- **Deletion limits:** deleting a memory or Telegram conversation from the active database does not automatically delete copies in backups, snapshots, logs, or an external provider's systems.
- **Provider terms:** retention, human review, data location, eligibility, and training policies are controlled by the provider and the account/project tier. Review the current provider terms yourself before enabling egress. Yue does not claim Zero Data Retention or India-only processing.

Keep `.env`, API keys, Telegram API hashes, login codes, two-factor passwords, MTProto session files, encryption keys, databases, migration bundles, and backups out of Git. Use the project's credential-store commands rather than hard-coding secrets.

See [`SECURITY.md`](SECURITY.md) for the security boundary and known limitations.

## Technology stack

- Python 3.12 or 3.13
- `uv` for dependency and environment management
- SQLite with `aiosqlite`
- Fernet encryption via `cryptography`
- `keyring` / operating-system credential storage
- Google `google-genai` SDK for Gemini
- Telethon for Telegram MTProto (optional dependency)
- Pydantic Settings for configuration
- pytest and Ruff for tests, linting, and formatting

The Gemini adapter is configured by default to use `gemini-3.1-flash-lite` when Gemini is selected. The OpenRouter adapter is configured for a fixed free-model route with request-level price and routing constraints. Availability and provider policies can change; neither adapter should be treated as a guarantee of free or private service without checking the current provider terms and the active configuration.

## Getting started

### Prerequisites

- Windows 10/11 or a Linux development environment.
- Python 3.12 or 3.13.
- [`uv`](https://docs.astral.sh/uv/).
- A local `personality.md` file. The active character profile is deliberately not distributed in this repository; create your own profile and keep it out of Git.

### Install

From the project directory:

```powershell
uv sync --group dev --extra mtproto
Copy-Item .env.example .env
```

Create your own `personality.md` in the project root, or set `PERSONALITY_PATH` in `.env` to the location of your private profile. Do not copy another user's private profile into your installation.

The default provider is `mock`. It is deterministic, makes no model/API calls, and is suitable for checking the local application without external inference.

Initialise the encrypted local database and run the diagnostics:

```powershell
uv run companion init
uv run companion doctor
uv run companion provider status
```

Start the terminal chat:

```powershell
uv run companion chat
```

Use `:help` inside the chat for memory, reset, status, schedule, and image-analysis commands.

### Configure an external provider

Store a provider key using the credential-store command rather than placing it directly in source code:

```powershell
uv run companion provider set-key google_gemini
```

Then set `INFERENCE_PROVIDER=google_gemini` in `.env` and configure the provider-specific `OUTBOUND_*` privacy settings using the current provider terms and the application's fail-closed requirements. Run:

```powershell
uv run companion provider status
```

A configured API key alone does not authorise data egress. Do not copy another operator's privacy attestations or enable personal/third-party classifications without independently verifying that they apply to your provider account and use case.

### Configure the Telegram private-text pilot

Telegram uses a **user-account MTProto session**, not a BotFather bot token. Obtain your own Telegram API ID and API hash from Telegram's API development tools, then use the interactive credential command:

```powershell
uv run companion telegram configure
uv run companion telegram connect
uv run companion telegram pair-owner
```

The listener remains blocked unless the Telegram policy-clearance setting has been reviewed and explicitly enabled. After configuring the required provider profile, start the listener with:

```powershell
uv run companion telegram listen-private
```

In the paired private chat, review `/start` and `/ai-privacy` and grant each permission separately. Keep `TELEGRAM_ALLOWED_DM_USER_IDS` and `TELEGRAM_ALLOWED_GROUP_IDS` empty until you deliberately configure selected users or groups and have reviewed `GROUP_PILOT.md`.

## Development and tests

Install the development dependencies (the `--extra mtproto` extra is only needed for Telegram functionality), then run:

```powershell
uv run ruff check app tests
uv run ruff format --check app tests
uv run pytest
```

Tests use controlled fixtures and mocked provider interactions. They are not a substitute for a live, consented deployment test, provider-policy review, migration/restore drill, or security assessment.

## Deployment status

The repository contains Linux/systemd service and migration tooling intended to support a later move away from a development workstation. These files are **deployment-readiness assets**, not a claim that a cloud deployment is complete or production-validated. Before relying on a server installation, validate credential provisioning, persistent storage, backups, restore, consent re-approval, service restart, and single-session behaviour on the actual host.

## Roadmap

Planned work, not currently enabled in Telegram:

- Image and sticker understanding in Telegram.
- Voice-note/audio understanding.
- Voice responses and, separately, live voice-chat participation.
- Expand selected guest/group pilots only after real-world testing, policy review, and operational monitoring.
- Further deployment hardening and operational recovery testing.

The roadmap is subject to change. A planned item should not be interpreted as an available capability.

## Contributing

Yue is currently maintained as a personal experimental project. Keep changes focused, add regression tests for behavioural or privacy changes, and never include real credentials, personal conversation exports, private persona files, or runtime state in a pull request.

## License

No open-source license has been selected yet. Until a license is added, all rights are reserved; publication of the source code should not be interpreted as permission to reuse, redistribute, or deploy it.


### Controlled Telegram group pilot

The selected-group pilot always uses a separate group inference service. It defaults to Yue's deterministic, zero-network Mock adapter, leaving the owner-private provider isolated. External group Gemini processing requires the independent `TELEGRAM_GROUP_AI_ENABLED=true` switch plus provider-policy and per-scope consent checks. See [GROUP_PILOT.md](GROUP_PILOT.md) before enabling any group.
