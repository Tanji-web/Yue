from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from app.config import Settings
from app.core.persona import ConversationAudience
from app.core.service import ConversationService
from app.database.connection import Database, TelegramMessageOrigin
from app.inference.base import InferenceProvider
from app.inference.privacy import (
    DataClassification,
    DataEgressDecision,
    evaluate_data_egress,
    provider_profile_from_settings,
)
from app.telegram.access import evaluate_telegram_access
from app.telegram.group_access import TelegramGroupRepository
from app.telegram.group_routing import command_name, is_reply_to_yue, is_yue_mentioned
from app.telegram.privacy import TelegramPrivacyService

logger = logging.getLogger(__name__)

GROUP_PRIVACY_NOTICE = (
    "Yue is an AI-powered Telegram assistant. This group must be selected by Yue's owner and "
    "approved by a group administrator before she can respond. The group description must "
    "disclose that Yue is an AI assistant and that directed messages from opted-in members "
    "may be stored locally and sent to Google Gemini for replies.\n\n"
    "When you read this notice and then send /yue-enable, you explicitly opt in for this one "
    "group. Yue may store in encrypted local SQLite only text messages that YOU send when "
    "you directly mention Yue or reply to one of Yue's messages. Those messages, a bounded "
    "group transcript made only from messages of individually opted-in participants, and "
    "Yue's response may be sent to the owner's configured Google Gemini Paid API to generate "
    "a reply. Messages from participants who have not opted in are ignored and are not added "
    "to Yue's context. Ordinary group conversation, media, attachments, stickers, voice and "
    "history backfill are not processed.\n\n"
    "Google's Gemini API terms require the API developer to be 18 or older and prohibit API "
    "clients directed toward or likely to be accessed by people under 18. This feature must "
    "not be enabled for a group that includes minors or is likely to be accessed by minors. "
    "Yue does not collect or verify ages; the operator and group administrator must confirm "
    "the intended audience is eligible before enabling provider processing. If eligibility "
    "is uncertain, do not opt in or use Gemini for this group. Google also limits Gemini API "
    "use to professional or business purposes, not consumer use; the operator must verify "
    "the application use case before enabling third-party processing.\n\n"
    "Google states that Paid Services content is not used to improve its products. Prompts and "
    "responses may nevertheless be logged for a limited, unspecified period for safety, "
    "abuse-prevention and legal purposes; human review may occur, and data may be stored in "
    "countries where Google or its agents operate. This is NOT Zero Data Retention. Yue's "
    "sensitive-content filter is not perfect. Do not send passwords, login codes, API keys, "
    "financial credentials, medical records or other highly sensitive information.\n\n"
    "Use /yue-stop to withdraw your participation. Because a group reply can depend on the "
    "combined opted-in group transcript, withdrawal deletes the entire locally stored group "
    "transcript and group-derived memories, not only your own lines. Content already sent to "
    "Google cannot be recalled. The group description is a transparency notice; it does not "
    "replace your individual /yue-enable action."
)


def _third_party_egress_decision(
    settings: Settings, provider: InferenceProvider
) -> DataEgressDecision:
    actual_provider_id = str(getattr(provider, "provider_id", "")).strip().casefold()
    actual_boundary = str(getattr(provider, "data_boundary", "unknown")).strip().casefold()
    if actual_provider_id != "google_gemini" or actual_boundary != "external":
        return DataEgressDecision(
            False,
            "The selected guest/group pilot currently supports only the disclosed external "
            "Google Gemini Paid API. No content was sent to another provider.",
            actual_provider_id or "unknown",
            DataClassification.THIRD_PARTY,
        )
    return evaluate_data_egress(
        profile=provider_profile_from_settings(settings),
        actual_provider_id=actual_provider_id,
        actual_provider_boundary=actual_boundary,
        classification=DataClassification.THIRD_PARTY,
        third_party_context_consent=True,
    )


def _is_admin_permissions(permissions: Any) -> bool:
    return bool(
        getattr(permissions, "is_admin", False) or getattr(permissions, "is_creator", False)
    )


class TelegramGroupHandler:
    """Owner-allowlisted, admin-approved, individually opted-in group message handler."""

    def __init__(
        self,
        *,
        settings: Settings,
        owner_id: int,
        yue_user_id: int,
        yue_username: str | None,
        allowed_group_ids: set[int],
        client: Any,
        provider: InferenceProvider,
        database: Database,
        service: ConversationService,
        groups: TelegramGroupRepository,
        privacy: TelegramPrivacyService,
        started_at: datetime,
    ) -> None:
        self.settings = settings
        self.owner_id = owner_id
        self.yue_user_id = yue_user_id
        self.yue_username = yue_username
        self.allowed_group_ids = set(allowed_group_ids)
        self.client = client
        self.provider = provider
        self.database = database
        self.service = service
        self.groups = groups
        self.privacy = privacy
        self.started_at = started_at
        self.provider_id = str(provider.provider_id)
        self.notice_seen: set[tuple[int, int]] = set()
        self.handled_message_ids: set[tuple[int, int]] = set()

    @staticmethod
    def _chat_type(event: Any) -> str:
        return "supergroup" if getattr(event, "is_channel", False) else "group"

    async def _is_admin(self, *, chat_id: int, user_id: int) -> bool:
        try:
            permissions = await self.client.get_permissions(chat_id, user_id)
        except Exception:
            return False
        return _is_admin_permissions(permissions)

    async def __call__(self, event: Any) -> None:
        try:
            if getattr(event, "out", False) or not getattr(event, "is_group", False):
                return
            sender_id = getattr(event, "sender_id", None)
            chat_id = getattr(event, "chat_id", None)
            access = evaluate_telegram_access(
                sender_user_id=sender_id,
                chat_id=chat_id,
                chat_type=self._chat_type(event),
                owner_user_id=self.owner_id,
                allowed_group_ids=self.allowed_group_ids,
            )
            if not access.allowed or access.audience != "group":
                return
            if (
                not isinstance(sender_id, int)
                or isinstance(sender_id, bool)
                or sender_id == self.yue_user_id
            ):
                return

            message = getattr(event, "message", None)
            message_date = getattr(message, "date", None)
            if not isinstance(message_date, datetime) or message_date.tzinfo is None:
                return
            if message_date.astimezone(UTC) < self.started_at:
                return
            message_id = getattr(message, "id", None)
            if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id <= 0:
                return
            scope = (chat_id, message_id)
            if scope in self.handled_message_ids:
                return
            self.handled_message_ids.add(scope)
            if len(self.handled_message_ids) > 4_000:
                self.handled_message_ids.clear()
                self.handled_message_ids.add(scope)

            if getattr(message, "media", None) is not None:
                return
            text = str(getattr(event, "raw_text", "") or "").strip()
            if not text:
                return
            command = command_name(text, bot_username=self.yue_username)
            chat_type = self._chat_type(event)

            if command == "/yue-privacy":
                await event.reply(GROUP_PRIVACY_NOTICE)
                self.notice_seen.add((chat_id, sender_id))
                return

            if command == "/yue-approve":
                if not await self._is_admin(chat_id=chat_id, user_id=sender_id):
                    await event.reply(
                        "Only a group owner or administrator can approve Yue for this group."
                    )
                    return
                if await self.groups.has_pending_cleanup(owner_id=self.owner_id, group_id=chat_id):
                    await event.reply(
                        "A participant withdrawal is still awaiting transcript cleanup. "
                        "The affected participant must retry /yue-stop "
                        "before the group can be re-approved."
                    )
                    return
                already_authorized = await self.groups.is_group_authorized(
                    owner_id=self.owner_id,
                    group_id=chat_id,
                    chat_type=chat_type,
                )
                if not already_authorized:
                    # Re-approval after revocation or a notice-version change must
                    # not revive an old transcript under a fresh consent period.
                    deletion = await self.privacy.erase_telegram_scope(f"group:telegram:{chat_id}")
                    if not deletion.wal_checkpointed:
                        await event.reply(
                            "Yue could not finish clearing the previous group transcript. "
                            "The group remains disabled; please retry /yue-approve later."
                        )
                        return
                await self.groups.authorize_group(
                    owner_id=self.owner_id,
                    group_id=chat_id,
                    chat_type=chat_type,
                    approved_by_user_id=sender_id,
                )
                await event.reply(
                    "This group is approved for Yue's controlled pilot. The command records your "
                    "administrator approval and confirmation that the "
                    "group description clearly discloses "
                    "Yue's AI presence and data processing, "
                    "and that this group is not directed to or "
                    "likely to be accessed by people under 18. Each participant "
                    "must still read /yue-privacy and explicitly send /yue-enable."
                )
                return

            is_authorized = await self.groups.is_group_authorized(
                owner_id=self.owner_id,
                group_id=chat_id,
                chat_type=chat_type,
            )

            if command == "/yue-status":
                if not await self._is_admin(chat_id=chat_id, user_id=sender_id):
                    await event.reply("Only a group administrator can view Yue's group status.")
                    return
                count = await self.groups.participant_count(
                    owner_id=self.owner_id, group_id=chat_id
                )
                cleanup_pending = await self.groups.has_pending_cleanup(
                    owner_id=self.owner_id, group_id=chat_id
                )
                approval_status = "active" if is_authorized else "not active"
                processing_status = (
                    "paused pending withdrawal cleanup"
                    if cleanup_pending
                    else "available subject to participant consent"
                )
                await event.reply(
                    "Yue group status\n"
                    f"Owner allowlist: yes\n"
                    f"Administrator approval: {approval_status}\n"
                    f"Individually opted-in participants: {count}\n"
                    f"Processing: {processing_status}\n"
                    "History backfill and proactive messages: ignored"
                )
                return

            if command == "/yue-revoke":
                if not await self._is_admin(chat_id=chat_id, user_id=sender_id):
                    await event.reply(
                        "Only a group owner or administrator can revoke Yue's group access."
                    )
                    return
                revoked = await self.groups.revoke_group(owner_id=self.owner_id, group_id=chat_id)
                deletion = await self.privacy.erase_telegram_scope(f"group:telegram:{chat_id}")
                self.notice_seen = {item for item in self.notice_seen if item[0] != chat_id}
                if not deletion.wal_checkpointed:
                    await event.reply(
                        "Yue's authorization was revoked and all participant "
                        "opt-ins were disabled, "
                        "but SQLite could not confirm the deletion checkpoint. The group remains "
                        "disabled; retry /yue-approve only after cleanup succeeds."
                    )
                    return
                await event.reply(
                    "Yue's authorization was revoked for this group. All participant opt-ins were "
                    "disabled and the locally stored group transcript and group-derived memories "
                    "were deleted."
                    if revoked or deletion.messages_deleted or deletion.memories_deleted
                    else "Yue had no active authorization here; "
                    "the local group transcript was cleared anyway."
                )
                return

            if command == "/yue-enable":
                if not is_authorized:
                    await event.reply(
                        "Yue is not enabled in this group. The owner must allowlist this group, "
                        "then a group administrator must update the "
                        "disclosure and send /yue-approve."
                    )
                    return
                if await self.groups.has_pending_cleanup(owner_id=self.owner_id, group_id=chat_id):
                    await event.reply(
                        "Group processing is paused while a previous participant withdrawal is "
                        "being cleaned up. The participant who used /yue-stop must retry it."
                    )
                    return
                if (chat_id, sender_id) not in self.notice_seen:
                    await event.reply(
                        GROUP_PRIVACY_NOTICE
                        + "\n\nPlease read this notice, then send /yue-enable again to opt in "
                        "for your messages in this group only."
                    )
                    self.notice_seen.add((chat_id, sender_id))
                    return
                decision = _third_party_egress_decision(self.settings, self.provider)
                if not decision.allowed:
                    await event.reply(
                        "Yue cannot activate group processing yet because the owner's provider "
                        "privacy configuration does not permit third-party data. " + decision.reason
                    )
                    return
                await self.groups.enable_participant(
                    actor_user_id=sender_id,
                    owner_id=self.owner_id,
                    group_id=chat_id,
                    telegram_user_id=sender_id,
                    chat_type=chat_type,
                    provider_id=self.provider_id,
                    affirmative=True,
                    source_message_id=message_id,
                )
                await event.reply(
                    "Your opt-in is active for this group. Yue will only respond to your text "
                    "messages when you mention her or reply to one of her messages. Your opted-in "
                    "messages and bounded opted-in group context may be stored locally and sent to "
                    "Google Gemini under the notice you accepted. Use /yue-stop to withdraw."
                )
                return

            if command == "/yue-stop":
                revoked = await self.groups.revoke_participant(
                    actor_user_id=sender_id,
                    owner_id=self.owner_id,
                    group_id=chat_id,
                    telegram_user_id=sender_id,
                )
                self.notice_seen.discard((chat_id, sender_id))
                if not revoked:
                    await event.reply(
                        "No opt-in record exists for your account in this group. "
                        "Nothing was deleted."
                    )
                    return
                deletion = await self.privacy.erase_telegram_scope(f"group:telegram:{chat_id}")
                if not deletion.wal_checkpointed:
                    await event.reply(
                        "Your opt-in is revoked, but SQLite could not confirm the deletion "
                        "checkpoint. Group processing is paused; retry /yue-stop to finish cleanup."
                    )
                    return
                await self.groups.complete_participant_withdrawal(
                    owner_id=self.owner_id,
                    group_id=chat_id,
                    telegram_user_id=sender_id,
                )
                await event.reply(
                    "Your group opt-in was revoked. Because the group transcript can contain "
                    "combined context, Yue deleted the entire locally stored group transcript and "
                    "group-derived memories. Content already sent to Google cannot be recalled."
                )
                return

            if not is_authorized:
                return
            if await self.groups.has_pending_cleanup(owner_id=self.owner_id, group_id=chat_id):
                if is_yue_mentioned(
                    text=text,
                    username=self.yue_username,
                    entities=getattr(message, "entities", ()) or (),
                    yue_user_id=self.yue_user_id,
                ) or await is_reply_to_yue(event, yue_user_id=self.yue_user_id):
                    await event.reply(
                        "Group processing is temporarily paused while a participant withdrawal "
                        "is being cleaned up. No message was stored or sent to Google."
                    )
                return

            is_enabled = await self.groups.participant_enabled(
                owner_id=self.owner_id,
                group_id=chat_id,
                telegram_user_id=sender_id,
                chat_type=chat_type,
                provider_id=self.provider_id,
            )
            entities = getattr(message, "entities", ()) or ()
            mentioned = is_yue_mentioned(
                text=text,
                username=self.yue_username,
                entities=entities,
                yue_user_id=self.yue_user_id,
            )
            replied = await is_reply_to_yue(event, yue_user_id=self.yue_user_id)
            if not mentioned and not replied:
                return
            if not is_enabled:
                await event.reply(
                    "I haven't stored or sent your message. Read /yue-privacy and send "
                    "/yue-enable if you want Yue to process your messages in this group."
                )
                return
            if len(text) > 5_000:
                await event.reply(
                    "That message is too long for this pilot. Please send up to 5,000 characters."
                )
                return
            decision = _third_party_egress_decision(self.settings, self.provider)
            if not decision.allowed:
                await event.reply(
                    "Yue's third-party provider checks no longer permit this request. No content "
                    "was sent to Google. " + decision.reason
                )
                return
            reply = await self.service.respond(
                text,
                conversation_key=f"group:telegram:{chat_id}",
                audience=ConversationAudience.GROUP,
                third_party_context_consent=True,
                telegram_message_origin=TelegramMessageOrigin(
                    owner_id=self.owner_id,
                    chat_id=chat_id,
                    chat_type=chat_type,
                    telegram_user_id=sender_id,
                    telegram_message_id=message_id,
                ),
            )
            if reply is not None:
                await event.reply(reply)
        except Exception as exc:
            logger.error("Yue Telegram group handler failed (%s)", type(exc).__name__)
            try:
                await event.reply(
                    "Yue could not complete this group request. No automatic retry was made."
                )
            except Exception as reply_exc:
                logger.error("Yue could not send group error notice (%s)", type(reply_exc).__name__)
