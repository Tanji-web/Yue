# Apply the isolated group Gemini integration

This patch adds a separate, opt-in Gemini provider for Telegram groups. It does not turn it on.

## Apply

Copy the files in this patch over the matching paths in your project. Do not replace `.env`,
`personality.md`, the database, credential store, Telegram session, or any runtime state.

## Configuration

The current safe default is local Mock. Group Gemini and group-only third-party egress both
remain disabled by default:

```dotenv
TELEGRAM_GROUP_AI_ENABLED=false
TELEGRAM_GROUP_THIRD_PARTY_EGRESS_ENABLED=false
TELEGRAM_GROUP_PROVIDER=google_gemini
```

The group handler uses its own local Mock provider while the external group switch is false.
Turning `TELEGRAM_GROUP_LOCAL_VALIDATION` off does not enable external AI.

For a future eligible professional/business group only, after the current Gemini Paid API privacy
profile has been reviewed and the group description and participant notices are ready, the group
settings would be:

```dotenv
TELEGRAM_GROUP_LOCAL_VALIDATION=false
TELEGRAM_GROUP_AI_ENABLED=true
TELEGRAM_GROUP_THIRD_PARTY_EGRESS_ENABLED=true
TELEGRAM_GROUP_PROVIDER=google_gemini
```

The group-only switch allows the `group_third_party` classification only in the Telegram group
runtime. It does not change the global `OUTBOUND_ALLOWED_CLASSIFICATIONS` or enable guest-DM
third-party egress. It must be enabled only after the paid-provider terms, professional/business
purpose, audience eligibility, necessary end-user rights, group notice, and exact-scope participant
consents have been reviewed. It is an operator control, not a legal-compliance certification.

Do not enable those values for the current personal test group. The Gemini API Additional Terms
limit usage to professional or business purposes and prohibit API clients directed to or likely
to be accessed by under-18s. Paid-tier requests are not used by Google to improve its products,
but prompts and responses are logged for a limited period for policy/safety/legal purposes; this
is not Zero Data Retention.

## Consent reset on provider-mode changes

The group notice version changes between local Mock and Gemini. On the first start after applying
this patch, an existing group approval will show as inactive until an administrator updates the
group description and sends `/yue-approve`. Participants must read `/yue-privacy` and send
`/yue-enable` again. Switching back to local Mock requires the same new approval and opt-in flow.

## Validation

Run from the project root in PowerShell:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
```

The new Gemini runtime tests inject a synthetic provider. They do not contact Google and do not
send Telegram content to an external service. The normal Mock tests also remain local-only.
