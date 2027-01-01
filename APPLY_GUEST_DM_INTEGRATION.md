# Applying the selected guest-DM integration

This patch targets the `main` source snapshot at commit `3578752`. It adds an isolated guest-DM inference path and a guest-only third-party egress gate. It does not change the owner's private provider selection or the group's separate provider/egress controls.

## Safety defaults

The following settings default to the safe state and are not enabled by this patch:

```env
TELEGRAM_GUEST_DM_AI_ENABLED=false
TELEGRAM_GUEST_DM_THIRD_PARTY_EGRESS_ENABLED=false
TELEGRAM_GUEST_DM_PROVIDER=google_gemini
```

With guest-DM AI disabled, an allowlisted guest uses a dedicated deterministic local Mock adapter and a separate `ConversationService`. The Mock is not a language model and sends no content to an external service. Each guest must first read `/privacy` and send `/consent` before local processing.

The `TELEGRAM_ALLOWED_DM_USER_IDS` allowlist remains a separate owner-controlled gate. Use only positive Telegram user IDs for selected private DMs. An empty allowlist keeps the guest handler dormant. The owner ID is removed from this list at runtime.

## Local Mock validation

1. Keep both guest-DM AI and guest-DM third-party egress switches set to `false`.
2. Add one consenting test participant's positive Telegram ID to `TELEGRAM_ALLOWED_DM_USER_IDS` in the local `.env`. Do not add real IDs to `.env.example` or commit them.
3. Restart Yue normally.
4. In that participant's private DM, send `/start` or `/privacy`, then `/consent`.
5. Send harmless synthetic text. The guest should receive the deterministic local Mock diagnostic response.
6. Send `/ai-privacy` and `/ai-consent`; the handler should explain that external guest-DM AI is disabled and should not record provider consent.
7. Send `/status` to confirm local Mock mode, local consent state, and external egress disabled.
8. Send `/stop` to revoke grants and delete only that guest's local DM scope.

Never use the owner-private conversation or a group as a substitute for this guest-DM test. The owner, guest, and group routes each have separate provider instances, conversation services, allowlists, consent records, and data classifications.

## External Gemini eligibility and consent

External guest-DM AI is deliberately disabled by default. Do not enable it for casual/personal consumer conversations. The Gemini API terms require eligible professional or business use, require the API developer to be at least 18, and prohibit API clients directed toward or likely to be accessed by under-18s. Yue does not verify ages; the operator must verify that the actual intended application and audience meet the provider's requirements before enabling the route.

Only after the provider's current Paid-tier policy profile and intended audience/use case have been reviewed, and the actual deployment meets those eligibility requirements, may the operator explicitly set both switches to `true`. These flags are intentionally independent from the owner and group flags:

```env
TELEGRAM_GUEST_DM_AI_ENABLED=true
TELEGRAM_GUEST_DM_THIRD_PARTY_EGRESS_ENABLED=true
TELEGRAM_GUEST_DM_PROVIDER=google_gemini
```

Each guest must then complete both consent layers in their own private chat:

1. `/privacy` and `/consent` for local storage.
2. `/ai-privacy` and `/ai-consent` for external Gemini processing.

The local and provider consents are versioned independently for guest DMs. A change between the Mock and Gemini notice versions requires fresh local consent; external processing additionally requires a current provider consent tied to that local grant. If the provider profile or either switch no longer passes its egress checks, messages are blocked before the external request.

`/ai-stop` revokes external-provider consent for that guest while retaining local history. `/stop` revokes local and all provider consents for that guest and deletes only that guest's local conversation scope. Neither command can recall content already sent to Google or remove provider-side records.

## Validation after applying

Run from the project root in PowerShell:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run python -m pytest -q
```

The patch includes synthetic Gemini-adapter tests with a fake SDK transport; these tests do not make live API calls. The complete Windows test suite in the user's existing project environment is the authoritative validation.

Do not commit `.env`, Telegram IDs, database files, encryption keys, API credentials, MTProto session files, private `personality.md`, or runtime backups. This patch does not require replacing the virtual environment or changing existing local secrets.
