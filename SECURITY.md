# Security policy

Yue is an experimental personal project, not a security-audited product. Do not rely on it as a secure messaging system, data-loss-prevention system, or production service for sensitive information.

## Current processing scope

The Telegram listener is restricted to new private text messages from one paired owner. Group chats, channels, guest DMs, images, stickers, voice, video, history backfill, and proactive messaging are not processed by the current Telegram runtime.

Telegram local-storage consent and external-AI consent are independent. `/consent` permits local storage under the displayed notice; it does not authorise external model processing. `/ai-consent` is a separate grant for the configured provider. `/ai-stop` revokes external-AI consent; `/stop` revokes both grants and deletes the chat's local conversation scope. Revocation cannot recall content already transmitted to a provider.

When external inference is enabled and all checks pass, a request may contain the latest user message, a bounded recent transcript, relevant non-sensitive memories, and persona/system instructions. The SQLite database file is not uploaded as a database. Local terminal image analysis is a separate opt-in path and may transmit explicitly selected image bytes to an image-capable provider when the egress policy allows it; Telegram image handling remains disabled.

## Data at rest

Message and memory text is encrypted with Fernet before it is written to SQLite. The encryption key is stored through the operating-system credential store on supported desktop systems. The Linux service template uses a systemd-provided encrypted credential for the headless credential-store key.

Not all database metadata is encrypted. Identifiers, conversation/session references, message roles, memory categories, sensitivity labels, and timestamps may remain readable. SQLite backups may also expose metadata even when content fields are encrypted. Protect the host account, disk, database, backups, migration artifacts, and any logs.

## External provider boundary

External-provider use is controlled by provider-specific configuration, data classification, and consent gates. A configured API key is not sufficient to permit egress. The application does not configure automatic provider fallback.

Provider terms can change and may distinguish account tiers, use cases, retention, human review, data location, and eligibility. Operators must review the current terms for their own account before enabling external processing. Yue does not claim Zero Data Retention or India-only processing.

Sensitive-content detection is heuristic. It blocks some common credential and sensitive-data patterns but cannot guarantee detection of all secrets or sensitive information. Do not send passwords, API keys, Telegram login codes, two-factor passwords, financial credentials, medical records, or other highly sensitive content.

## Credentials and files that must remain private

Never commit or share:

- `.env` files containing local settings or secrets;
- Gemini, OpenRouter, Telegram, or other API credentials;
- Telegram API hashes, login codes, two-factor passwords, or MTProto `.session` files;
- encryption keys or operating-system credential-store exports;
- SQLite databases, backups, logs, migration bundles, or encrypted credential files;
- private `personality.md` files, completed character questionnaires, or owner-specific project notes.

Use the credential-store commands and keep runtime data outside the source repository. The repository `.gitignore` is a safeguard, not a substitute for reviewing `git status` and the staged diff before every push.

## Deletion and recovery limits

Deleting a message, memory, or Telegram conversation from the active database does not automatically delete copies in backups, filesystem snapshots, exports, or provider-side systems. The memory deletion path attempts SQLite cleanup, but it cannot guarantee forensic erasure from storage media or external copies. Migration bundles are passphrase-encrypted; protect the passphrase separately and delete temporary bundles after verified migration.

There is no claim of a complete automatic retention/deletion policy. Operators are responsible for protecting and managing backups.

## Reporting a vulnerability

Do not publish credentials, session files, private conversation content, or an unpatched exploit in a public issue. Use GitHub's private vulnerability reporting feature when enabled for the repository; otherwise contact the maintainer privately before disclosing details publicly.
