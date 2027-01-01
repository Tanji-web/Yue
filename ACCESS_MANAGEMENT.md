# Yue Telegram access management

Yue's live guest-DM and group allowlists are stored as numeric-ID and status metadata in
the protected SQLite application database. Message content remains encrypted by Yue's vault;
access IDs and consent metadata are structured database fields, not encrypted message content.
The paired owner's private Telegram chat is the only place where access-management commands
are accepted. Commands authenticate the owner using
the numeric Telegram sender ID from the MTProto update; a username or display name is never
used as authority.

## Owner commands

Send these commands in a private chat with Yue from any Telegram device logged into the paired
owner account:

| Command | Action |
| --- | --- |
| `/yue-access` | Show management help and active counts |
| `/yue-id` | Show the paired owner's private Telegram ID |
| `/yue-add-dm USER_ID` | Add/reactivate one guest user ID |
| `/yue-remove-dm USER_ID` | Revoke one guest and erase that DM's local transcript and derived memories |
| `/yue-add-group GROUP_ID` | Add/reactivate one negative group/supergroup ID |
| `/yue-remove-group GROUP_ID` | Revoke group authorization and erase its combined local transcript and derived memories |
| `/yue-list-dm` | List active guest IDs |
| `/yue-list-groups` | List active group IDs |

To identify a group before adding it, send `/yue-id` in that group as the paired owner. Yue
returns the numeric group ID. This lookup does not allowlist or approve the group. Copy the
ID to the owner's private chat and use `/yue-add-group GROUP_ID` there.

Guest user IDs must be positive integers. Group/supergroup IDs must be negative integers
(typically `-100...` for supergroups). Usernames are not accepted because usernames can change.

## Migration from `.env`

On the first registry initialization with this schema version, the existing
`TELEGRAM_ALLOWED_DM_USER_IDS` and `TELEGRAM_ALLOWED_GROUP_IDS` values are imported once for
the paired owner. The migration is transactional and retains the existing selected IDs. After
that one-time import, SQLite is
the source of truth. The `.env` values are not re-applied on subsequent restarts, so a removed
ID cannot silently return from a stale `.env` file. Do not edit those two values to manage
access after the registry has been initialized.

The schema migration is additive. It does not clear existing owner, guest, or group message
history, consent records, memories, credentials, or the Telegram session. The old v5 group-data
cleanup remains explicitly tied to migration version 5 and will not be repeated by the v6
registry migration.

## Consent and approval stay separate

Adding a guest ID only lets that user reach the guest-DM onboarding flow. The guest must read
`/privacy`, grant local storage with `/consent`, review `/ai-privacy`, and separately grant
Gemini processing with `/ai-consent`. They must initiate the private chat; Yue does not start
unsolicited guest DMs.

Adding a group ID only permits Yue to receive updates from that exact group for access-checking.
A group administrator must still review `/yue-privacy` and send `/yue-approve`. Each participant
must separately read `/yue-privacy` and send `/yue-enable`. Yue remains mention/reply-only in
groups; all-message mode, media, history backfill, voice, channels and proactive group messages
remain disabled.

Removal first revokes the access-registry entry and the related local/provider consent or group
approval metadata, then erases the corresponding local Telegram conversation scope. Re-adding
an ID never restores its old consent or group approval. Fresh consent is required, and a group
must be approved again by an administrator. Provider-side content already submitted to Google
cannot be recalled by local deletion.

## Live behavior and trust boundary

The listener registers guest and group handlers independently of the current allowlist count.
They consult shared, mutable ID sets which are changed only after the SQLite registry transaction
commits. Therefore the first ID can be added, or an existing ID removed, without restarting
Telethon. Incoming guest/group events are rejected on authenticated sender/chat identifiers
before their message text is read by those handlers. The global `/yue-id` group lookup reads text
only after verifying the paired owner ID and only handles that one command.

These controls do not expose a web dashboard, open a listening network port, change the Gemini
provider, widen global provider data classifications, or enable automatic provider fallback.
The host device still needs to be online for Yue to execute commands.
