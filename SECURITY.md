# Security policy

Yue is an experimental personal project, not a security-audited product. Do not rely on it as a secure messaging system, data-loss-prevention system, or production service for sensitive information.

## Current processing scope

The owner-private Telegram path remains restricted to new private text messages from one paired owner. Optional guest-DM and group handlers are registered only for IDs explicitly configured by the owner in `TELEGRAM_ALLOWED_DM_USER_IDS` and `TELEGRAM_ALLOWED_GROUP_IDS`. Empty allowlists keep these scopes dormant. This is not a public or unrestricted multi-user bot.

Selected guest DMs require the owner allowlist plus a participant `/consent` grant for local processing. External AI is optional and separately requires the guest-DM AI and guest-only egress switches plus that participant's `/ai-privacy` and `/ai-consent`. Selected groups require the owner group allowlist, an in-group administrator `/yue-approve`, and one group-specific affirmative `/yue-enable` from each participant whose directed messages may be processed. The group description must disclose Yue's AI presence and the data-processing boundary. A member's stay in the group is not treated as individual opt-in.

In a group, Yue only responds to a text message from a participant with an active group-specific opt-in when the message directly mentions Yue or replies to one of Yue's messages. Both triggers are supported. Messages from non-opted-in participants and ordinary group conversation are not stored in the transcript or sent to the provider. Media, images, stickers, voice, video, channel messages, history backfill, catch-up, full-roster collection, and proactive messages remain out of scope. The implementation does not scrape or persist a complete group membership list.

A single `/yue-enable` action after reading `/yue-privacy` covers that participant's directed text in that one group for encrypted local storage and the configured group provider. It is not transferable to another group or a guest DM. Group inference always uses a separate provider instance, isolated from the owner's private provider, and defaults to a deterministic local Mock service regardless of `TELEGRAM_GROUP_LOCAL_VALIDATION`; no group content is sent externally while `TELEGRAM_GROUP_AI_ENABLED=false`. The separate Gemini group route is disabled by default. Local-mode participant grants are tied to provider ID `mock` and the local notice version; they cannot be reused for an external provider. Switching provider mode invalidates the old approval and requires the administrator to reapprove and every participant to opt in again. `/yue-stop` revokes that participant's grant and conservatively deletes the entire group transcript and linked group-derived memories because responses may contain mixed opted-in context. Only a participant with a recorded opt-in can trigger this deletion. `/yue-revoke` is available to a verified group administrator and disables all group participant grants. Content already transmitted to an external provider cannot be recalled.

Guest DMs have a provider instance and ConversationService separate from the owner-private and group paths. They default to a deterministic local Mock adapter; `/consent` permits local processing, while no guest content is sent externally. External guest-DM processing accepts only the disclosed Google Gemini Paid API and requires both `TELEGRAM_GUEST_DM_AI_ENABLED=true` and `TELEGRAM_GUEST_DM_THIRD_PARTY_EGRESS_ENABLED=true`, the reviewed provider profile, and that guest's separate `/ai-privacy` plus `/ai-consent` grant. The guest-only override adds `guest_dm_third_party` only to a temporary profile for that guest request and does not widen the global `third_party` allowlist or the group egress policy. Group egress uses its independent `group_third_party` override. Unsupported providers are blocked rather than silently substituted.

The external group/guest persona is built from a generic application profile. The owner's private `personality.md`, owner-only identity framing, private transcript and saved memories are not added to guest or group model prompts. Group transcript speaker labels are pseudonyms; raw Telegram user IDs are used locally for provenance and consent checks, not included as speaker labels in the provider transcript.
The Gemini API Additional Terms effective March 23, 2026 require the API developer to be at least 18 and prohibit API clients directed toward or likely to be accessed by under-18s; they also limit API use to professional or business purposes rather than consumer use. Do not enable third-party egress for group or guest audiences if those eligibility conditions cannot be verified. The application does not collect or verify participant ages. Its audience-eligibility setting is an operator attestation, not age verification.

Telegram local-storage consent and external-AI consent in the owner-private and guest-DM flows remain independent. Guest DMs in local Mock mode need only `/consent` for the disclosed local storage and deterministic processing; external Gemini mode additionally requires `/ai-consent` under the separate provider notice. `/ai-stop` revokes external-AI consent; `/stop` revokes local and all provider grants and deletes only that DM's local conversation scope. Revocation cannot recall content already transmitted to a provider.

When external inference is enabled and all checks pass, a request may contain the latest user message, a bounded recent transcript, relevant non-sensitive memories, and persona/system instructions. The SQLite database file is not uploaded as a database. Local terminal image analysis is a separate opt-in path and may transmit explicitly selected image bytes to an image-capable provider when the egress policy allows it; Telegram image handling remains disabled.

## Data at rest

Message and memory text is encrypted with Fernet before it is written to SQLite. The encryption key is stored through the operating-system credential store on supported desktop systems. The Linux service template uses a systemd-provided encrypted credential for the headless credential-store key.

Not all database metadata is encrypted. Identifiers, conversation/session references, Telegram owner/group/user/message IDs, consent metadata, message roles, memory categories, sensitivity labels, and timestamps may remain readable. SQLite backups may also expose metadata even when content fields are encrypted. Protect the host account, disk, database, backups, migration artifacts, and any logs.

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


## v1.7 group-data migration

The first v1.7 database initialization deletes legacy group membership snapshots, previous group
consent rows, `group:telegram:*` transcripts and memories linked to those legacy group scopes.
Those records were created under an earlier prototype and are not carried into the new individual
opt-in model. Owner-private and guest-DM history are preserved. The one-time migration is recorded
in `schema_migrations` and does not repeat on later starts.


## Group validation

Selected groups always use a separate inference provider and ConversationService; they never reuse the owner-private provider. The default is a deterministic Mock adapter with no model and no network access. External group Gemini requires `TELEGRAM_GROUP_AI_ENABLED=true`, a matching Paid-tier external privacy profile that permits third-party data, and independent administrator/participant approval. Do not interpret local Mock opt-ins as consent for external inference; changing provider mode requires renewed approval and participant opt-in.
