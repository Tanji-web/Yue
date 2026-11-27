# Yue

**An owner-first Telegram AI assistant with encrypted local conversation storage, explicit consent controls, persistent memory, and replaceable inference providers.**

> **Project status:** Experimental personal project. The current Telegram runtime is a private, single-owner, text-only pilot. Yue is not currently a public, multi-user Telegram bot and has not undergone an independent security audit.

Yue is a Python application built around a local conversation and memory layer. It can run as an interactive terminal assistant or connect to Telegram through **MTProto** using a Telegram user account. Model inference is provider-pluggable: the application defaults to a deterministic, no-network mock provider, while external providers can be selected after their privacy configuration has been reviewed.

“Local-first” describes where the application state is managed. It does **not** mean that every model runs on the device: when an external provider is enabled and the relevant privacy checks pass, selected conversation context is transmitted to that provider for inference.

## Current capabilities

| Area | Status | Notes |
|---|---|---|
| Local terminal chat | Implemented | Interactive conversation through the `companion` CLI. |
| Conversation history | Implemented | SQLite-backed, with message and memory text encrypted before database writes. |
| Persistent memory | Implemented | Create, list, edit, retrieve, and delete memories; sensitive memories are local-only and excluded from model context. |
| Inference providers | Implemented | Deterministic local mock, Google Gemini Developer API, and an OpenRouter adapter. No automatic provider fallback is configured. |
| Telegram connection | Implemented for a restricted pilot | Telethon/MTProto, one paired owner, private incoming text only. This is not a Bot API integration. |
| Telegram consent | Implemented | Local-storage consent and external-AI consent are separate, versioned, persisted grants. |
| Local terminal image analysis | Available behind explicit action and privacy checks | Requires an image-capable provider. Selected images may leave the device if the provider gate permits the request. Telegram image handling is not enabled. |
| Linux migration and service assets | Experimental / readiness work | Encrypted migration-bundle and systemd assets exist; a production deployment and recovery process still need owner-side validation. |

### Telegram pilot boundaries

The current listener accepts only **new private text messages from the paired owner**. It does not process group chats, channels, guest DMs, media, images, stickers, voice notes, video, historical backfill, or proactive messages. These are intentional scope limits, not features that should be assumed to work.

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

In the paired private chat, review `/start` and `/ai-privacy` and grant each permission separately. Do not enable group or guest access by changing allowlists: group processing is not implemented in this pilot and requires its own design, permissions, and per-person consent controls.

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
- Any guest or group functionality, only after a dedicated access model, policy review, group-owner permission, and informed consent from affected participants.
- Further deployment hardening and operational recovery testing.

The roadmap is subject to change. A planned item should not be interpreted as an available capability.

## Contributing

Yue is currently maintained as a personal experimental project. Keep changes focused, add regression tests for behavioural or privacy changes, and never include real credentials, personal conversation exports, private persona files, or runtime state in a pull request.

## License

No open-source license has been selected yet. Until a license is added, all rights are reserved; publication of the source code should not be interpreted as permission to reuse, redistribute, or deploy it.
