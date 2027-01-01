from __future__ import annotations

import asyncio
import hmac
import logging
import platform
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings
from app.core.persona import ConversationAudience
from app.core.service import ConversationService
from app.database.connection import Database, TelegramMessageOrigin
from app.inference.base import InferenceProvider
from app.inference.privacy import (
    DataClassification,
    evaluate_data_egress,
    provider_profile_from_settings,
)
from app.inference.registry import create_provider
from app.security.vault import load_vault
from app.telegram.access import evaluate_telegram_access
from app.telegram.access_admin import (
    ACCESS_HELP_TEXT,
    access_list_text,
    owner_command_argument,
    owner_command_name,
)
from app.telegram.access_registry import TelegramAccessRepository
from app.telegram.consent import (
    TELEGRAM_CONSENT_NOTICE_VERSION,
    TELEGRAM_CONSENT_POLICY_VERSION,
    TelegramConsentRepository,
)
from app.telegram.credentials import (
    OWNER_ID_KEY,
    CredentialStore,
    TelegramCredentials,
    load_telegram_credentials,
)
from app.telegram.group_access import TelegramGroupRepository
from app.telegram.group_runtime import TelegramGroupHandler
from app.telegram.guest_runtime import TelegramGuestDMHandler
from app.telegram.mtproto import (
    _prompt_2fa_password,
    _prompt_login_code,
    _secure_session_directory,
    _secure_session_file,
    resolve_session_file,
)
from app.telegram.privacy import TelegramPrivacyService
from app.telegram.provider_consent import (
    TELEGRAM_PROVIDER_CONSENT_NOTICE_VERSION,
    TELEGRAM_PROVIDER_CONSENT_POLICY_VERSION,
    TelegramProviderConsentRepository,
)

logger = logging.getLogger(__name__)

PRIMARY_OWNER_USER_ID_KEY = "telegram-primary-owner-user-id"
PAIRING_TIMEOUT_SECONDS = 300
MAX_PRIVATE_TEXT_CHARS = 5_000

PRIVACY_NOTICE = (
    "This notice and its permissions apply only to the paired owner's private text chat. "
    "Selected guest DMs and owner-allowlisted groups, if enabled separately, have independent "
    "notices, authorization and opt-in records. If you send /consent after reading this notice, "
    "Yue may store your messages and replies in encrypted local SQLite for continuity. "
    "This permission covers local storage only; it does NOT authorize sending your content "
    "to an external AI provider. External AI processing requires a separate disclosure and "
    "a separate /ai-consent action. Media, attachments and voice are not processed. "
    "Do not send passwords, login codes, API keys or highly sensitive information. "
    "Use /ai-privacy to review the external AI notice, /stop to revoke both permissions "
    "and delete this chat's locally stored conversation data, or /privacy to see this notice."
)

AI_PRIVACY_NOTICE = (
    "Separate external AI processing disclosure for the paired owner's private text chat. "
    "After you explicitly approve with /ai-consent, Yue may send your latest message, a "
    "bounded recent conversation history, relevant non-sensitive saved memories, and Yue's "
    "persona/system instructions to Google Gemini Developer API through the configured "
    "Paid-tier Google Cloud project. Google states Paid Services prompts and responses are "
    "not used to improve its products. Google may nevertheless log prompts/responses for a "
    "limited period for safety, abuse-prevention and legal purposes; the published terms do "
    "not state an exact duration. Human review may occur for these purposes, and data may "
    "be stored in countries where Google or its agents operate. This is NOT Zero Data "
    "Retention. Yue's sensitive-content filter remains active, but do not send passwords, "
    "login codes, API keys, financial credentials, medical records or other highly sensitive "
    "information. This grant applies only to the paired owner's private text chat. Selected "
    "guest DMs and owner-allowlisted groups require their own allowlist and independent "
    "scope-specific opt-in. Images, media and voice remain disabled. "
    "Once a message or context has been sent to Google, /ai-stop or /stop cannot recall it "
    "or erase provider-side logs. Revocation stops future requests; it does not undo "
    "previous disclosure. Read this notice, then send /ai-consent again to authorize "
    "external AI processing. Use /ai-stop to revoke external AI consent while retaining "
    "local chat data, or /stop to revoke both permissions and delete this chat's local "
    "conversation data."
)

HELP_TEXT = (
    "Yue is running the single-owner private text pilot. Commands: /start or /privacy "
    "(review local-storage notice), /consent (enable local storage after reading it), "
    "/ai-privacy (review the separate Google Gemini disclosure), /ai-consent (grant "
    "separate external AI permission after reading the notice), /ai-stop (revoke external "
    "AI permission but retain local chat data), /stop (revoke both permissions and delete "
    "this chat's local conversation data), /help, /about and /status. Selected guest DMs and "
    "owner-allowlisted groups use separate authorization and consent flows. Use /yue-access "
    "in the paired owner's private chat to manage guest and group IDs. Images, media, voice, "
    "history backfill and proactive messages remain disabled."
)

ABOUT_TEXT = (
    "Yue is an AI-powered Telegram helper designed to answer questions and help with "
    "everyday tasks. The paired owner's private chat has its own local-storage and external-AI "
    "consent gates. Only owner-allowlisted guest DMs and groups can be enabled, and each scope "
    "uses its own explicit consent. Images, media, voice, history backfill and proactive "
    "messaging are disabled."
)


def _provider_personal_egress_decision(settings: Settings, provider: InferenceProvider):
    return evaluate_data_egress(
        profile=provider_profile_from_settings(settings),
        actual_provider_id=getattr(provider, "provider_id", ""),
        actual_provider_boundary=getattr(provider, "data_boundary", "unknown"),
        classification=DataClassification.PERSONAL,
    )


def _provider_consent_status(
    *, local_active: bool, provider_active: bool, provider_allowed: bool, reason: str
) -> str:
    return (
        "Yue Telegram status\n"
        "Identity: AI helper\n"
        "Chat scope: paired owner's private text chat only\n"
        f"Local-storage consent: {'active' if local_active else 'not active'}\n"
        f"External AI consent: {'active' if provider_active else 'not active'}\n"
        f"Paid-tier personal-data policy: {'available' if provider_allowed else 'blocked'}\n"
        "Storage: encrypted local SQLite\n"
        "Guest DMs and groups: separate owner allowlists and scope-specific opt-ins\n"
        "Images, media, voice and proactive messages: disabled\n"
        "Automatic provider fallback: disabled\n"
        f"Provider policy: {reason}"
    )


def _load_telethon() -> tuple[Any, Any]:
    try:
        from telethon import TelegramClient, events
    except ImportError as exc:
        raise RuntimeError(
            "Telethon is not installed. Install the existing optional extra with "
            "'uv sync --extra mtproto' in the current environment."
        ) from exc
    return TelegramClient, events


def _session_account_id(store: CredentialStore) -> int:
    raw = store.get(OWNER_ID_KEY)
    try:
        account_id = int(raw) if raw is not None else 0
    except (TypeError, ValueError) as exc:
        raise RuntimeError(
            "The saved MTProto account identity is invalid; reconnect Telegram."
        ) from exc
    if account_id <= 0:
        raise RuntimeError(
            "The MTProto account has not been verified yet. Run 'uv run companion telegram "
            "connect' first."
        )
    return account_id


def _paired_owner_id(settings: Settings, store: CredentialStore) -> int:
    if settings.telegram_owner_user_id is not None:
        owner_id = settings.telegram_owner_user_id
    else:
        raw = store.get(PRIMARY_OWNER_USER_ID_KEY)
        try:
            owner_id = int(raw) if raw is not None else 0
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                "The paired owner Telegram ID is invalid; pair the owner again."
            ) from exc
    if owner_id <= 0:
        raise RuntimeError(
            "No owner account is paired. Run 'uv run companion telegram pair-owner' first."
        )
    return owner_id


def _build_client(
    *,
    settings: Settings,
    credentials: TelegramCredentials,
    client_factory: Any | None = None,
) -> tuple[Any, Path]:
    if client_factory is None:
        client_factory, _ = _load_telethon()
    session_file = resolve_session_file(settings)
    _secure_session_directory(session_file.parent)
    if session_file.is_symlink():
        raise RuntimeError("Refusing to use a symbolic-link Telegram session file")
    client = client_factory(
        str(session_file),
        credentials.api_id,
        credentials.api_hash,
        device_model="Yue AI Helper",
        system_version=platform.platform(),
        app_version="1.6.12",
        catch_up=False,
        sequential_updates=True,
    )
    return client, session_file


async def pair_owner_account(
    *,
    settings: Settings,
    store: CredentialStore,
    pairing_code: str,
    timeout_seconds: int = PAIRING_TIMEOUT_SECONDS,
    client_factory: Any | None = None,
    events_module: Any | None = None,
) -> int:
    """Pair exactly one owner by a one-time code sent from their private Telegram account.

    During pairing, incoming private messages are inspected only for the exact one-time
    command. No message body is stored, passed to an LLM, logged, or replied to unless
    it contains the correct code.
    """
    if not pairing_code or len(pairing_code) < 24:
        raise ValueError("Pairing code must contain at least 24 characters")
    if settings.telegram_owner_user_id is not None:
        raise RuntimeError(
            "TELEGRAM_OWNER_USER_ID is already configured in .env; remove it before using "
            "interactive owner pairing, or keep the configured ID."
        )
    credentials = load_telegram_credentials(settings, store=store)
    client, session_file = _build_client(
        settings=settings,
        credentials=credentials,
        client_factory=client_factory,
    )
    if events_module is None:
        _, events_module = _load_telethon()

    completed: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    handler: Any | None = None
    try:
        await client.start(
            phone=credentials.phone,
            code_callback=_prompt_login_code,
            password=_prompt_2fa_password,
        )
        me = await client.get_me()
        if me is None or int(me.id) != _session_account_id(store):
            raise RuntimeError(
                "The active MTProto session does not match Yue's saved account identity"
            )

        expected_text = f"/pair {pairing_code}"

        async def on_pair_message(event: Any) -> None:
            if getattr(event, "out", False) or not getattr(event, "is_private", False):
                return
            sender_id = getattr(event, "sender_id", None)
            chat_id = getattr(event, "chat_id", None)
            if (
                isinstance(sender_id, bool)
                or not isinstance(sender_id, int)
                or sender_id <= 0
                or sender_id == int(me.id)
                or chat_id != sender_id
            ):
                return
            text = str(getattr(event, "raw_text", "") or "").strip()
            if not hmac.compare_digest(text, expected_text):
                return
            try:
                store.set(PRIMARY_OWNER_USER_ID_KEY, str(sender_id))
            except Exception as exc:
                logger.error(
                    "Yue owner pairing could not save the account ID (%s)",
                    type(exc).__name__,
                )
                if not completed.done():
                    completed.set_exception(
                        RuntimeError(
                            "Could not save the paired owner ID to Yue's secure credential store"
                        )
                    )
                return
            try:
                await event.reply(
                    "This Telegram account is now paired as Yue's owner. Return to your terminal "
                    "to start the single-user private-chat test."
                )
            except Exception as exc:
                logger.warning(
                    "Yue owner-pair confirmation could not be sent (%s)",
                    type(exc).__name__,
                )
            finally:
                if not completed.done():
                    completed.set_result(sender_id)

        handler = on_pair_message
        client.add_event_handler(handler, events_module.NewMessage(incoming=True))
        try:
            owner_id = await asyncio.wait_for(completed, timeout=timeout_seconds)
        except TimeoutError as exc:
            raise RuntimeError(
                "Owner pairing timed out; run the command again for a new code."
            ) from exc
        return owner_id
    finally:
        if handler is not None:
            client.remove_event_handler(handler)
        try:
            await client.disconnect()
        finally:
            _secure_session_file(session_file)


async def run_private_owner_listener(
    *,
    settings: Settings,
    store: CredentialStore,
    client_factory: Any | None = None,
    events_module: Any | None = None,
    database: Database | None = None,
    inference: InferenceProvider | None = None,
) -> None:
    """Run the paired owner's private text listener and optional selected Telegram scopes.

    The owner's private chat retains separate local-storage and external-AI grants. Guest
    DMs have their own consent flow; owner-allowlisted groups use administrator approval and
    one compact, individual group opt-in. No full group roster is collected. The selected
    Gemini provider is never replaced with Mock or another provider.
    """
    if not settings.telegram_ai_policy_cleared:
        raise RuntimeError(
            "Telegram single-user permission has not been enabled. Review Telegram's written "
            "support response, then set TELEGRAM_AI_POLICY_CLEARED=true in .env."
        )
    if settings.inference_provider != "google_gemini":
        raise RuntimeError(
            "The Telegram live-text pilot requires INFERENCE_PROVIDER=google_gemini. "
            "No automatic Mock or alternate-provider fallback is configured."
        )

    owner_id = _paired_owner_id(settings, store)
    session_account_id = _session_account_id(store)
    if owner_id == session_account_id:
        raise RuntimeError(
            "The paired human owner ID must be different from Yue's MTProto account ID"
        )
    credentials = load_telegram_credentials(settings, store=store)
    if events_module is None:
        _, events_module = _load_telethon()
    client, session_file = _build_client(
        settings=settings,
        credentials=credentials,
        client_factory=client_factory,
    )

    provider: InferenceProvider | None = None
    guest_provider: InferenceProvider | None = None
    group_provider: InferenceProvider | None = None
    local_consents: TelegramConsentRepository | None = None
    provider_consents: TelegramProviderConsentRepository | None = None
    service: ConversationService | None = None
    handler: Any | None = None
    try:
        provider = inference or create_provider(settings, credential_store=store)
        if (
            getattr(provider, "provider_id", None) != "google_gemini"
            or getattr(provider, "data_boundary", None) != "external"
        ):
            raise RuntimeError(
                "Telegram live-text processing requires the configured Google Gemini external "
                "provider. No automatic fallback is configured."
            )
        database = database or Database(settings.resolved_database_path(), load_vault())
        await database.initialize()
        service = ConversationService(settings=settings, database=database, inference=provider)
        local_consents = TelegramConsentRepository(database)
        provider_consents = TelegramProviderConsentRepository(database)
        group_repository = TelegramGroupRepository(database)
        privacy = TelegramPrivacyService(
            database=database,
            consents=local_consents,
            owner_user_id=owner_id,
        )
        access_registry = TelegramAccessRepository(database)

        await client.start(
            phone=credentials.phone,
            code_callback=_prompt_login_code,
            password=_prompt_2fa_password,
        )
        me = await client.get_me()
        if me is None or int(me.id) != session_account_id:
            raise RuntimeError(
                "The active MTProto session does not match Yue's saved account identity"
            )

        local_notice_shown = False
        provider_notice_shown = False
        handled_message_ids: set[int] = set()
        provider_id = str(provider.provider_id)
        access_snapshot = await access_registry.import_environment_once(
            owner_id=owner_id,
            allowed_dm_user_ids=settings.telegram_allowed_dm_user_ids,
            allowed_group_ids=settings.telegram_allowed_group_ids,
        )
        # These same mutable sets are shared with the guest/group handlers. Owner
        # commands mutate them after the SQLite transaction commits, making changes live.
        allowed_dm_user_ids = access_snapshot.guest_user_ids
        allowed_group_ids = access_snapshot.group_ids
        guest_handler: TelegramGuestDMHandler | None = None
        group_handler: TelegramGroupHandler | None = None
        yue_username = getattr(me, "username", None)

        async def handle_owner_access_command(event: Any, text: str) -> bool:
            command = owner_command_name(text, bot_username=yue_username)
            if not command:
                return False
            if command == "/yue-access":
                dm_ids = await access_registry.list_ids(owner_id=owner_id, access_type="guest_dm")
                group_ids = await access_registry.list_ids(owner_id=owner_id, access_type="group")
                dm_count = len(dm_ids)
                group_count = len(group_ids)
                await event.reply(
                    ACCESS_HELP_TEXT
                    + f"\n\nCurrently active: {dm_count} guest DM(s), {group_count} group(s)."
                )
                return True
            if command == "/yue-id":
                await event.reply(f"Your Telegram private user/chat ID: {owner_id}")
                return True
            if command == "/yue-list-dm":
                await event.reply(
                    await access_list_text(
                        access_registry, owner_id=owner_id, access_type="guest_dm"
                    )
                )
                return True
            if command == "/yue-list-groups":
                await event.reply(
                    await access_list_text(access_registry, owner_id=owner_id, access_type="group")
                )
                return True

            add_commands = {"/yue-add-dm", "/yue-add-group"}
            remove_commands = {"/yue-remove-dm", "/yue-remove-group"}
            if command not in add_commands | remove_commands:
                return False

            access_type = "guest_dm" if command.endswith("-dm") else "group"
            try:
                target_id = owner_command_argument(text, command=command)
                if access_type == "guest_dm" and target_id <= 0:
                    raise ValueError("Guest DM user IDs must be positive.")
                if access_type == "guest_dm" and target_id == owner_id:
                    raise ValueError(
                        "The paired owner is already authorized; do not add them as a guest."
                    )
                if access_type == "group" and target_id >= 0:
                    raise ValueError("Group and supergroup IDs must be negative.")
            except ValueError as exc:
                usage = (
                    "/yue-add-dm USER_ID"
                    if command == "/yue-add-dm"
                    else "/yue-remove-dm USER_ID"
                    if command == "/yue-remove-dm"
                    else "/yue-add-group GROUP_ID"
                    if command == "/yue-add-group"
                    else "/yue-remove-group GROUP_ID"
                )
                await event.reply(f"{exc}\nUsage: {usage}")
                return True

            if command in add_commands:
                active_ids = allowed_dm_user_ids if access_type == "guest_dm" else allowed_group_ids
                was_active = target_id in active_ids
                if not was_active:
                    scope = (
                        f"guest:telegram:{target_id}"
                        if access_type == "guest_dm"
                        else f"group:telegram:{target_id}"
                    )
                    deletion = await privacy.erase_telegram_scope(scope)
                    if not deletion.wal_checkpointed:
                        await event.reply(
                            "The ID remains blocked because SQLite could not confirm the "
                            "conversation-deletion checkpoint. Retry this add command."
                        )
                        return True

                added = await access_registry.add(
                    owner_id=owner_id, access_type=access_type, target_id=target_id
                )
                if access_type == "guest_dm":
                    allowed_dm_user_ids.add(target_id)
                    if guest_handler is not None:
                        guest_handler.local_notice_seen.discard(target_id)
                        guest_handler.provider_notice_seen.discard(target_id)
                    state = "added" if added else "already allowlisted"
                    detail = (
                        "Old local context was cleared when newly adding this ID. The guest must "
                        "initiate this private chat and independently accept /privacy, /consent, "
                        "/ai-privacy and /ai-consent."
                        if added
                        else (
                            "The guest must still have active local-storage and Gemini consent "
                            "for this exact private chat."
                        )
                    )
                else:
                    allowed_group_ids.add(target_id)
                    if group_handler is not None:
                        group_handler.notice_seen = {
                            item for item in group_handler.notice_seen if item[0] != target_id
                        }
                    state = "added" if added else "already allowlisted"
                    detail = (
                        "This does not approve the group. Old local context and previous "
                        "approval were cleared when newly adding this ID. A group administrator "
                        "must review /yue-privacy and send "
                        "/yue-approve; each participant must separately send /yue-enable."
                        if added
                        else (
                            "This does not approve the group. A group administrator must review "
                            "/yue-privacy and send /yue-approve; each participant must separately "
                            "send /yue-enable."
                        )
                    )
                await event.reply(f"Telegram {access_type} ID {target_id} {state}.\n{detail}")
                return True

            # Commit the revocation metadata first. Telethon's sequential update processing
            # prevents another incoming update from racing this command; after commit, the
            # shared in-memory set is updated before transcript cleanup starts.
            removed = await access_registry.remove(
                owner_id=owner_id, access_type=access_type, target_id=target_id
            )
            if access_type == "guest_dm":
                allowed_dm_user_ids.discard(target_id)
            else:
                allowed_group_ids.discard(target_id)
            scope = (
                f"guest:telegram:{target_id}"
                if access_type == "guest_dm"
                else f"group:telegram:{target_id}"
            )
            deletion = await privacy.erase_telegram_scope(scope)
            if access_type == "guest_dm" and guest_handler is not None:
                guest_handler.local_notice_seen.discard(target_id)
                guest_handler.provider_notice_seen.discard(target_id)
            if access_type == "group" and group_handler is not None:
                group_handler.notice_seen = {
                    item for item in group_handler.notice_seen if item[0] != target_id
                }
            checkpoint_note = (
                " SQLite's WAL checkpoint is pending; the ID remains blocked. Repeat the "
                "remove command to retry cleanup."
                if not deletion.wal_checkpointed
                else ""
            )
            count_note = (
                f"Removed {deletion.messages_deleted} message(s) and "
                f"{deletion.memories_deleted} derived memory record(s)."
            )
            await event.reply(
                f"Telegram {access_type} ID {target_id} is now blocked. "
                f"Active-list change: {'removed' if removed else 'already inactive'}. "
                f"Previous consent/approval has been revoked. {count_note}{checkpoint_note} "
                "Re-adding this ID will require fresh consent and, for groups, fresh "
                "administrator approval."
            )
            return True

        async def on_group_id_lookup(event: Any) -> None:
            # This global handler inspects text only after authenticating the paired owner.
            # It is intentionally limited to /yue-id; it never enables or processes the group.
            try:
                if getattr(event, "out", False) or not getattr(event, "is_group", False):
                    return
                if getattr(event, "sender_id", None) != owner_id:
                    return
                message = getattr(event, "message", None)
                message_date = getattr(message, "date", None)
                if not isinstance(message_date, datetime) or message_date.tzinfo is None:
                    return
                if message_date.astimezone(UTC) < started_at:
                    return
                text = str(getattr(event, "raw_text", "") or "").strip()
                if owner_command_name(text, bot_username=yue_username) != "/yue-id":
                    return
                chat_id = getattr(event, "chat_id", None)
                if isinstance(chat_id, bool) or not isinstance(chat_id, int) or chat_id >= 0:
                    return
                group_kind = "supergroup" if getattr(event, "is_channel", False) else "group"
                await event.reply(
                    f"Current Telegram {group_kind} ID: {chat_id}\n"
                    "To add it, send /yue-add-group with this ID in your private chat with Yue. "
                    "This lookup does not enable processing or approve the group."
                )
            except Exception as exc:
                logger.error("Yue Telegram group ID lookup failed (%s)", type(exc).__name__)

        async def on_new_message(event: Any) -> None:
            nonlocal local_notice_shown, provider_notice_shown
            try:
                # Reject outgoing messages, groups, channels and non-private chats
                # before reading sender-controlled message content.
                if getattr(event, "out", False) or not getattr(event, "is_private", False):
                    return
                sender_id = getattr(event, "sender_id", None)
                chat_id = getattr(event, "chat_id", None)
                access = evaluate_telegram_access(
                    sender_user_id=sender_id,
                    chat_id=chat_id,
                    chat_type="private",
                    owner_user_id=owner_id,
                )
                if not access.allowed or access.scope_key != "owner:telegram":
                    return

                message = getattr(event, "message", None)
                message_date = getattr(message, "date", None)
                if not isinstance(message_date, datetime) or message_date.tzinfo is None:
                    return
                if message_date.astimezone(UTC) < started_at:
                    return
                message_id = getattr(message, "id", None)
                if (
                    not isinstance(message_id, int)
                    or message_id <= 0
                    or message_id in handled_message_ids
                ):
                    return
                handled_message_ids.add(message_id)
                if len(handled_message_ids) > 2_000:
                    handled_message_ids.clear()
                    handled_message_ids.add(message_id)

                # Media and attachments are never opened; even captions are ignored.
                if getattr(message, "media", None) is not None:
                    local_active = await local_consents.has_active_consent(
                        telegram_user_id=owner_id,
                        chat_id=owner_id,
                        chat_type="private",
                    )
                    if local_active:
                        await event.reply(
                            "Media and attachments are disabled in this text-only pilot. "
                            "Please send text only."
                        )
                    return

                text = str(getattr(event, "raw_text", "") or "").strip()
                if not text:
                    return
                if len(text) > MAX_PRIVATE_TEXT_CHARS:
                    await event.reply(
                        "That message is too long for this pilot. Please send up to "
                        "5,000 characters."
                    )
                    return

                if await handle_owner_access_command(event, text):
                    return

                command = text.split(maxsplit=1)[0].split("@", maxsplit=1)[0].casefold()
                if command in {"/start", "/privacy"}:
                    await event.reply(PRIVACY_NOTICE)
                    local_notice_shown = True
                    return
                if command == "/ai-privacy":
                    await event.reply(AI_PRIVACY_NOTICE)
                    provider_notice_shown = True
                    return
                if command == "/consent":
                    if not local_notice_shown:
                        await event.reply(
                            PRIVACY_NOTICE
                            + "\n\nPlease read this notice, then send /consent again "
                            "to enable local storage. This does not enable external AI processing."
                        )
                        local_notice_shown = True
                        return
                    await local_consents.record_consent(
                        actor_user_id=owner_id,
                        telegram_user_id=owner_id,
                        chat_id=owner_id,
                        chat_type="private",
                        policy_version=TELEGRAM_CONSENT_POLICY_VERSION,
                        notice_version=TELEGRAM_CONSENT_NOTICE_VERSION,
                        affirmative=True,
                        source_message_id=message_id,
                    )
                    await event.reply(
                        "Local-storage consent recorded for this private chat. Messages may be "
                        "stored in encrypted local SQLite. External AI processing is still "
                        "disabled; review /ai-privacy and separately send /ai-consent to enable it."
                    )
                    return
                if command == "/ai-consent":
                    local_active = await local_consents.has_active_consent(
                        telegram_user_id=owner_id,
                        chat_id=owner_id,
                        chat_type="private",
                        policy_version=TELEGRAM_CONSENT_POLICY_VERSION,
                        notice_version=TELEGRAM_CONSENT_NOTICE_VERSION,
                    )
                    if not local_active:
                        await event.reply(
                            "First review /privacy and enable local storage with /consent. "
                            "External AI consent cannot be recorded before local-chat consent."
                        )
                        return
                    decision = _provider_personal_egress_decision(settings, provider)
                    if not decision.allowed:
                        await event.reply(
                            "External AI consent was not recorded because Yue's Paid-tier "
                            "provider privacy checks are not currently available. "
                            + decision.reason
                        )
                        return
                    if not provider_notice_shown:
                        await event.reply(
                            AI_PRIVACY_NOTICE
                            + "\n\nPlease read this disclosure, then send /ai-consent again "
                            "to authorize external AI processing."
                        )
                        provider_notice_shown = True
                        return
                    await provider_consents.record_consent(
                        actor_user_id=owner_id,
                        telegram_user_id=owner_id,
                        chat_id=owner_id,
                        chat_type="private",
                        provider_id=provider_id,
                        policy_version=TELEGRAM_PROVIDER_CONSENT_POLICY_VERSION,
                        notice_version=TELEGRAM_PROVIDER_CONSENT_NOTICE_VERSION,
                        affirmative=True,
                        source_message_id=message_id,
                    )
                    await event.reply(
                        "Separate external AI consent recorded for Google Gemini Paid Services "
                        "in this owner-only private chat. Your messages, bounded chat history, "
                        "relevant saved memories and Yue's persona may now be sent for text "
                        "generation, subject to Yue's privacy gate. This grant is only for your "
                        "owner-private chat; selected guest DMs and groups require independent "
                        "authorization and consent. Sensitive content, images and media remain "
                        "blocked. Send /ai-stop to revoke external AI "
                        "consent, or /stop to revoke both permissions and delete local chat data."
                    )
                    return
                if command == "/ai-stop":
                    revoked = await provider_consents.revoke_consent(
                        actor_user_id=owner_id,
                        telegram_user_id=owner_id,
                        chat_id=owner_id,
                        chat_type="private",
                        provider_id=provider_id,
                    )
                    provider_notice_shown = False
                    await event.reply(
                        "External AI consent revoked. No future messages from this chat will "
                        "be sent to the external AI provider. Messages already sent cannot "
                        "be recalled or erased from provider-side logs. Your separate "
                        "local-storage consent and existing local chat history remain in "
                        "place. Use /stop to revoke both permissions and delete local "
                        "chat data."
                        if revoked
                        else "No active external AI consent remained. Local-storage consent "
                        "and existing local chat history are unchanged."
                    )
                    return
                if command == "/stop":
                    # Revoke external inference first, then local consent, then erase the
                    # Telegram chat data. Each gate therefore fails closed immediately.
                    await provider_consents.revoke_consent(
                        actor_user_id=owner_id,
                        telegram_user_id=owner_id,
                        chat_id=owner_id,
                        chat_type="private",
                        provider_id=provider_id,
                    )
                    result = await privacy.withdraw_consent(
                        actor_user_id=owner_id,
                        telegram_user_id=owner_id,
                        chat_id=owner_id,
                        chat_type="private",
                    )
                    local_notice_shown = False
                    provider_notice_shown = False
                    detail = (
                        "Both local-storage and external-AI consent were revoked, and local "
                        "Telegram conversation data was deleted."
                        if result.consent_revoked or result.deletion.messages_deleted
                        else (
                            "No active local consent remained; external-AI consent was revoked "
                            "and local Telegram conversation data was cleared anyway."
                        )
                    )
                    await event.reply(
                        detail + " Any content already sent to Google cannot be recalled or erased "
                        "from provider-side logs. Send /start to review the local-storage "
                        "notice."
                    )
                    return

                if command == "/help":
                    await event.reply(HELP_TEXT)
                    return
                if command == "/about":
                    await event.reply(ABOUT_TEXT)
                    return
                if command == "/status":
                    local_active = await local_consents.has_active_consent(
                        telegram_user_id=owner_id,
                        chat_id=owner_id,
                        chat_type="private",
                    )
                    provider_active = await provider_consents.has_active_consent(
                        telegram_user_id=owner_id,
                        chat_id=owner_id,
                        chat_type="private",
                        provider_id=provider_id,
                    )
                    decision = _provider_personal_egress_decision(settings, provider)
                    await event.reply(
                        _provider_consent_status(
                            local_active=local_active,
                            provider_active=provider_active,
                            provider_allowed=decision.allowed,
                            reason=decision.reason,
                        )
                    )
                    return

                local_active = await local_consents.has_active_consent(
                    telegram_user_id=owner_id,
                    chat_id=owner_id,
                    chat_type="private",
                    policy_version=TELEGRAM_CONSENT_POLICY_VERSION,
                    notice_version=TELEGRAM_CONSENT_NOTICE_VERSION,
                )
                if not local_active:
                    # No chat text is stored until the owner grants local-storage consent.
                    return

                provider_active = await provider_consents.has_active_consent(
                    telegram_user_id=owner_id,
                    chat_id=owner_id,
                    chat_type="private",
                    provider_id=provider_id,
                    policy_version=TELEGRAM_PROVIDER_CONSENT_POLICY_VERSION,
                    notice_version=TELEGRAM_PROVIDER_CONSENT_NOTICE_VERSION,
                )
                if not provider_active:
                    await event.reply(
                        "External AI processing is not enabled. This message was not stored "
                        "or sent to an AI provider. Review /ai-privacy, then send /ai-consent "
                        "as a separate approval."
                    )
                    return

                decision = _provider_personal_egress_decision(settings, provider)
                if not decision.allowed:
                    await event.reply(
                        "Yue's external AI privacy checks no longer permit this request. "
                        "No content was sent to the provider. " + decision.reason
                    )
                    return

                reply = await service.respond(
                    text,
                    conversation_key="owner:telegram",
                    audience=ConversationAudience.OWNER_PRIVATE,
                    telegram_message_origin=TelegramMessageOrigin(
                        owner_id=owner_id,
                        chat_id=owner_id,
                        chat_type="private",
                        telegram_user_id=owner_id,
                        telegram_message_id=message_id,
                    ),
                )
                if reply is not None:
                    await event.reply(reply)
            except Exception as exc:
                # Do not log message contents, event objects, credentials or provider payloads.
                logger.error("Yue Telegram private-message handler failed (%s)", type(exc).__name__)
                try:
                    await event.reply(
                        "Yue could not complete this request. A provider request may already "
                        "have been sent; no automatic retry was made. Check /status before "
                        "trying again."
                    )
                except Exception as reply_exc:
                    logger.error(
                        "Yue could not send a private-chat error notice (%s)",
                        type(reply_exc).__name__,
                    )

        # Telethon message dates have second precision. Floor the fence and
        # register only after startup; this avoids dropping valid same-second messages.
        started_at = datetime.now(UTC).replace(microsecond=0)
        registered_handlers: list[Any] = []
        handler = on_new_message
        client.add_event_handler(
            handler,
            events_module.NewMessage(chats=owner_id, incoming=True),
        )
        registered_handlers.append(handler)

        # Always register both scope handlers. They share the mutable registry-backed
        # allowlist sets, so owner commands can add the first user/group and update access
        # immediately without restarting Telethon or broadening access beyond exact IDs.
        if settings.telegram_guest_dm_ai_enabled:
            guest_settings = settings.model_copy(
                update={"inference_provider": settings.telegram_guest_dm_provider}
            )
        else:
            guest_settings = settings.model_copy(
                update={
                    "inference_provider": "mock",
                    "outbound_provider_name": "mock",
                    "outbound_provider_tier": "local",
                    "outbound_provider_boundary": "local",
                }
            )
        guest_provider = create_provider(guest_settings, credential_store=store)
        expected_guest_provider = (
            settings.telegram_guest_dm_provider if settings.telegram_guest_dm_ai_enabled else "mock"
        )
        expected_guest_boundary = "external" if settings.telegram_guest_dm_ai_enabled else "local"
        if (
            getattr(guest_provider, "provider_id", None) != expected_guest_provider
            or getattr(guest_provider, "data_boundary", None) != expected_guest_boundary
        ):
            raise RuntimeError(
                "The guest-DM provider did not match the explicitly selected mode. "
                "Yue will not fall back to another provider."
            )
        guest_service = ConversationService(
            settings=guest_settings,
            database=database,
            inference=guest_provider,
        )
        guest_handler = TelegramGuestDMHandler(
            settings=guest_settings,
            owner_id=owner_id,
            allowed_user_ids=allowed_dm_user_ids,
            provider=guest_provider,
            database=database,
            service=guest_service,
            local_consents=local_consents,
            provider_consents=provider_consents,
            privacy=privacy,
            started_at=started_at,
        )
        client.add_event_handler(guest_handler, events_module.NewMessage(incoming=True))
        registered_handlers.append(guest_handler)

        if settings.telegram_group_ai_enabled:
            group_settings = settings.model_copy(
                update={"inference_provider": settings.telegram_group_provider}
            )
        else:
            group_settings = settings.model_copy(
                update={
                    "inference_provider": "mock",
                    "outbound_provider_name": "mock",
                    "outbound_provider_tier": "local",
                    "outbound_provider_boundary": "local",
                }
            )
        group_provider = create_provider(group_settings, credential_store=store)
        expected_group_provider = (
            settings.telegram_group_provider if settings.telegram_group_ai_enabled else "mock"
        )
        expected_group_boundary = "external" if settings.telegram_group_ai_enabled else "local"
        if (
            getattr(group_provider, "provider_id", None) != expected_group_provider
            or getattr(group_provider, "data_boundary", None) != expected_group_boundary
        ):
            raise RuntimeError(
                "The group provider did not match the explicitly selected mode. "
                "Yue will not fall back to another provider."
            )
        group_service = ConversationService(
            settings=group_settings,
            database=database,
            inference=group_provider,
        )
        group_handler = TelegramGroupHandler(
            settings=group_settings,
            owner_id=owner_id,
            yue_user_id=int(me.id),
            yue_username=yue_username,
            allowed_group_ids=allowed_group_ids,
            client=client,
            provider=group_provider,
            database=database,
            service=group_service,
            groups=group_repository,
            privacy=privacy,
            started_at=started_at,
        )
        client.add_event_handler(group_handler, events_module.NewMessage(incoming=True))
        registered_handlers.append(group_handler)

        id_lookup_handler = on_group_id_lookup
        client.add_event_handler(
            id_lookup_handler,
            events_module.NewMessage(incoming=True),
        )
        registered_handlers.append(id_lookup_handler)

        await client.run_until_disconnected()
    finally:
        for registered_handler in locals().get("registered_handlers", []):
            client.remove_event_handler(registered_handler)
        close_group_provider = (
            getattr(group_provider, "close", None) if group_provider is not None else None
        )
        try:
            if (
                group_provider is not None
                and group_provider is not provider
                and callable(close_group_provider)
            ):
                await close_group_provider()
        finally:
            close_guest_provider = (
                getattr(guest_provider, "close", None) if guest_provider is not None else None
            )
            try:
                if (
                    guest_provider is not None
                    and guest_provider is not provider
                    and callable(close_guest_provider)
                ):
                    await close_guest_provider()
            finally:
                close_provider = getattr(provider, "close", None) if provider is not None else None
                try:
                    if callable(close_provider):
                        await close_provider()
                finally:
                    try:
                        await client.disconnect()
                    finally:
                        _secure_session_file(session_file)
