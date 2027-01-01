# Controlled Telegram group pilot

This guide describes the experimental, owner-controlled group path. It is not a public launch checklist. Leave the feature dormant until the owner has reviewed the provider policy and the group description has been updated.

## v1.7 database migration

On the first database initialization after upgrading from v1.6.x, a one-time schema migration
removes legacy group membership snapshots, old group consent rows, old `group:telegram:*`
transcripts, and memories linked to those old group scopes. This prevents data collected under
the previous group prototype from being reused under the new individual opt-in rules. Owner-private
history and guest-DM history are preserved. The migration is recorded and is not repeated on
subsequent starts.


## Local-only live validation (recommended first)

The owner may validate the actual Telegram group command, mention, reply, persistence, and
withdrawal path without sending group content to an external model. Keep the owner's primary
`INFERENCE_PROVIDER` unchanged. Group inference now defaults to a separate local Mock provider,
so no additional setting is required. Existing installations may retain
`TELEGRAM_GROUP_LOCAL_VALIDATION=true` for backward compatibility; it does not select or enable
the provider.

When one or more group IDs are owner-allowlisted, the group handler uses a separate local
`MockInferenceProvider` and a matching local privacy profile. The owner's private chat continues
to use its configured primary provider. The Mock adapter has no language model, does not inspect
or echo the input, performs no network I/O, and returns a fixed diagnostic acknowledgement.
The group notice changes to explain that no group content is sent to Google, Gemini, or another
external AI service. Group opt-ins are recorded against provider ID `mock`.

When local validation is finished, stop Yue. Group inference now defaults to a separate local
Mock provider regardless of the owner's `INFERENCE_PROVIDER`; turning off the legacy local flag
never activates external AI. The provider-specific group AI switch is `TELEGRAM_GROUP_AI_ENABLED`
and defaults to `false`. Do not assume local Mock opt-ins authorize external processing: the
Gemini mode has a distinct notice version and provider ID, so the administrator must reapprove
the group and each participant must read the external notice and opt in again.

For a future eligible professional/business group, the explicit configuration is:

```dotenv
TELEGRAM_GROUP_LOCAL_VALIDATION=false
TELEGRAM_GROUP_AI_ENABLED=true
TELEGRAM_GROUP_THIRD_PARTY_EGRESS_ENABLED=true
TELEGRAM_GROUP_PROVIDER=google_gemini
```

The owner-private provider remains separately configured. The group gets its own Gemini adapter
and ConversationService instance using the configured Gemini model and credential, with no
automatic provider fallback. A missing key or provider initialization failure stops startup
rather than falling back to Mock or another provider. The provider privacy profile must match
`google_gemini`, Paid tier, external boundary, and pass its reviewed use-case, age/audience,
training, human-review and retention checks. The separate
`TELEGRAM_GROUP_THIRD_PARTY_EGRESS_ENABLED` switch must also be enabled for the distinct
`group_third_party` classification. That switch adds the group-only classification to a copy of
the provider profile only within the Telegram group path; it does not change
`OUTBOUND_ALLOWED_CLASSIFICATIONS` or enable the separate guest-DM egress route. It defaults
to `false` and requires `TELEGRAM_GROUP_AI_ENABLED=true`. The group handler,
ConversationService and Gemini adapter independently recheck the appropriate gates before
network transport. Exact-scope opt-in by every participant whose messages may appear in the
bounded transcript remains mandatory.

## Required gates

1. The group ID must be explicitly listed in `TELEGRAM_ALLOWED_GROUP_IDS` (negative Telegram ID). Empty configuration means no group handler is registered.
2. A real Telegram group owner/administrator must send `/yue-approve` in that allowlisted group. The command verifies admin status through Telegram and records the approving admin ID.
3. Each participant whose directed messages may be processed must read `/yue-privacy` and send `/yue-enable`. The opt-in is saved by `(Owner_ID, Group_ID, User_ID)` and is valid only for that group, policy version, notice version, and configured provider.
4. For external group processing, explicitly set `TELEGRAM_GROUP_AI_ENABLED=true`,
   `TELEGRAM_GROUP_THIRD_PARTY_EGRESS_ENABLED=true`, and
   `TELEGRAM_GROUP_PROVIDER=google_gemini`. The third-party override applies only to group
   inference and does not widen the global owner/guest-DM allowlist. Group AI and group egress
   are both disabled by default. The Gemini API Additional Terms (effective March 23, 2026)
   require the developer to be 18 or older, prohibit API clients directed towards or likely to
   be accessed by under-18s, and restrict use to professional or business purposes rather than
   consumer use. Google API Terms also require the developer to have the necessary rights,
   including necessary rights from end users, before submitting content. Ensure the group notice
   and individual consent accurately disclose Google processing, and confirm you have authority
   to submit the group's content for this purpose. Do not enable external processing for a group
   that includes minors, is likely to include minors, or whose eligibility/use case is uncertain.
   Yue does not collect or verify ages. The owner must not set the audience eligibility attestation
   unless it has been verified for the intended group audience. Otherwise the group remains
   blocked.

## Suggested group description for local-only validation

> Yue is an AI-powered assistant being tested in this group in local-only mode. Only text messages from members who read `/yue-privacy` and individually opt in with `/yue-enable`, when directly mentioning or replying to Yue, may be stored in encrypted local SQLite. A deterministic local test adapter returns a fixed diagnostic response; it is not a language model and does not inspect message content. No group content is sent to Google, Gemini, or another external AI service. Ordinary group messages and messages from non-opted-in members are ignored. Use `/yue-stop` to withdraw; withdrawal deletes the locally stored group transcript.

Use this description whenever `TELEGRAM_GROUP_AI_ENABLED=false` (the default local Mock mode). `TELEGRAM_GROUP_LOCAL_VALIDATION=true` remains a legacy explicit local-validation setting, but turning it off does not enable external processing. Do not imply that the local Mock adapter is a conversational AI model. The external-provider description below is for a different mode and must not be used for local validation.

## Suggested group description for external-provider mode only

> Yue is an AI-powered assistant in this group. This integration is intended only for eligible adult audiences. Only text messages that a member sends when directly mentioning or replying to Yue after individually opting in with `/yue-enable` may be stored encrypted locally and included with opted-in group context in a request to the operator's Google Gemini Paid API to generate a reply. Ordinary messages and messages from non-opted-in members are ignored. Read `/yue-privacy` for details; use `/yue-stop` to withdraw. Withdrawal deletes the locally stored group transcript. The operator does not enable Gemini processing for groups directed to or likely accessed by people under 18.

Do not add Yue until this disclosure is present in the group description. The group description is a transparency notice; it does not replace each participant's own `/yue-enable` action. Switching between local Mock and Gemini changes the notice version and makes the previous group approval inactive; the administrator must reapprove, and all participants must opt in again. Returning from Gemini to Mock also requires reapproval and fresh opt-ins.

## Group commands

| Command | Who can use it | Effect |
|---|---|---|
| `/yue-privacy` | Any member | Shows the full group-processing disclosure. |
| `/yue-approve` | Group owner/admin | Approves the allowlisted group after updating its description. |
| `/yue-status` | Group owner/admin | Shows approval state and active participant opt-in count. |
| `/yue-enable` | Individual participant | Reads the notice on first use; a second use in the same runtime records the participant's group-specific opt-in. |
| `/yue-stop` | Individual participant with a recorded opt-in | Revokes that participant's grant and deletes the entire local group transcript and linked group-derived memories. |
| `/yue-revoke` | Group owner/admin | Revokes group authorization, disables all participant grants, and deletes local group history. |

## What is processed

- New text only.
- The sender must have an active opt-in for this exact group.
- The message must directly `@mention` Yue or be a reply to an exact message sent by Yue. Both trigger types are supported.
- Only opted-in participants' directed messages and assistant replies enter the bounded group transcript. Speaker identities are pseudonymized before inference.
- An opt-in applies to the member's directed messages and the bounded transcript of other individually opted-in participants disclosed in the notice.

Messages from members without a recorded opt-in, ordinary conversation, media, attachments, stickers, voice, video, channels, history backfill, catch-up and proactive messages are not processed. No full group roster is collected.

## Storage and identifiers

The database records group authorization by `(Owner_ID, Group_ID)`, individual opt-in by `(Owner_ID, Group_ID, User_ID)`, and message provenance by `(Owner_ID, Chat_ID, Telegram_Message_ID)` with the sender `User_ID`. Text content is encrypted before it is written to SQLite; Telegram identifiers and consent metadata are ordinary database metadata and are not encrypted.

A group transcript is stored under a group-scoped conversation key. Group messages are not mixed with the owner's private chat or guest DMs. The group and selected guest DMs use the same embedded shared Yue personality (confidence, warmth, humour, directness, interests, conversational rhythm, and brief first-person theatrical stage directions as a regular signature in playful or social exchanges). The owner-private `personality.md`, history and memories are excluded from external prompts. In group transcripts, only the verified owner is labelled `Verified owner (Dad)`; Yue may address that one speaker as Dad occasionally, but must never call another participant Dad or reveal the private owner relationship. Guest DMs do not receive the Dad address.

## Guest DMs are separate

Guest DMs use the positive IDs in `TELEGRAM_ALLOWED_DM_USER_IDS`. They have a provider instance and conversation service separate from the owner-private and group paths. Guest processing defaults to a deterministic local Mock adapter and requires the guest's `/consent` for local storage and processing. External Gemini guest-DM processing requires both `TELEGRAM_GUEST_DM_AI_ENABLED=true` and `TELEGRAM_GUEST_DM_THIRD_PARTY_EGRESS_ENABLED=true`, a reviewed Paid-tier provider privacy profile, and the guest's separate `/ai-privacy` plus `/ai-consent` flow. This route is only for a verified professional/business use case, not consumer use; the Gemini API client must not be directed toward or likely to be accessed by under-18s. Yue does not verify ages. The guest-only egress override adds `guest_dm_third_party` only to a temporary guest-request profile; it does not widen the global `third_party` allowlist or group egress. `/ai-stop` stops future external processing while retaining local history; `/stop` revokes local and all provider consents and deletes only that guest's local conversation scope. A group opt-in does not enable a DM; a DM grant does not enable a group.

## Before enabling a real group

- Run the complete Windows test suite and Ruff checks after applying the patch.
- Keep the allowlist empty while testing synthetic cases.
- Review the current Google Gemini API terms and the intended professional/business use case. Gemini API Paid Services do not use prompts/responses to improve Google products, but prompts and responses are logged for a limited period for policy/safety/legal purposes; this is not Zero Data Retention.
- Confirm all group administrators agree to Yue's presence and publish the description disclosure.
- Add exactly one selected group ID to the local `.env`; never add real group IDs or participant IDs to `.env.example` or Git.
- Start with a small, trusted test group and harmless text only.
- Keep media/voice disabled and do not run the same MTProto session simultaneously on Windows and another host.

This feature is experimental and is not a security-audited consent-management product.


## Yue's personality in groups and selected DMs

Yue keeps the same shared core personality across owner-private conversations, approved groups, and selected guest DMs. Her confidence, strong will, warmth, humour, wit, occasional sarcasm, curiosity, interests, conversational rhythm, English-only Telegram output, and technical/social boundaries do not become generic merely because the audience changes. Brief first-person stage directions and expressive reactions are a recognizable part of Yue's voice in groups and selected guest DMs too. She uses them regularly in playful or social exchanges, without forcing them into technical, serious, or tightly constrained replies.

Only the relationship-specific layer changes: the daughter-role setting and private memories remain owner-private. In group transcripts, the verified owner is represented internally as `Verified owner (Dad)`; Yue may call only that person Dad, occasionally and when she is addressing him. She must not call any other participant Dad or disclose the private owner relationship. In selected guest DMs, she does not use the Dad form of address.
