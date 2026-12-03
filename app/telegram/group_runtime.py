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
    evaluate_group_third_party_egress,
    provider_profile_from_settings,
)
from app.telegram.access import evaluate_telegram_access
from app.telegram.access_admin import OWNER_ACCESS_COMMANDS
from app.telegram.group_access import (
    TELEGRAM_GROUP_GEMINI_NOTICE_VERSION,
    TELEGRAM_GROUP_LOCAL_NOTICE_VERSION,
    TelegramGroupRepository,
)
from app.telegram.group_routing import command_name, is_reply_to_yue, is_yue_mentioned
from app.telegram.privacy import TelegramPrivacyService

logger = logging.getLogger(__name__)

LOCAL_GROUP_VALIDATION_NOTICE = (
    "Yue is an AI-powered Telegram assistant. This group is running a local-only validation "
    "mode. The group must be selected by Yue's owner and approved by a group administrator "
    "before she can respond. The group description must disclose Yue's presence and this "
    "local-only data-processing test.\n\n"
    "When you read this notice and then send /yue-enable, you explicitly opt in for this one "
    "group. Yue may store in encrypted local SQLite only text messages that YOU send when "
    "you directly mention Yue or reply to one of Yue's messages. Those messages and a bounded "
    "group transcript made only from individually opted-in participants are passed to Yue's "
    "local Mock test adapter. The Mock adapter is not a language model: it does not inspect "
    "or understand your message and returns a fixed diagnostic response. No group content is "
    "sent to Google, Gemini, or another external AI service. Messages from non-opted-in members "
    "are ignored and are not added to Yue's context. Ordinary group conversation, media, "
    "attachments, stickers, voice, and history backfill are not processed. Do not send passwords, "
    "login codes, API keys, financial credentials, medical details, or other sensitive personal "
    "information; this test stores opted-in text locally.\n\n"
    "Use /yue-stop to withdraw your participation. Because a group reply can depend on the "
    "combined opted-in group transcript, withdrawal deletes the entire locally stored group "
    "transcript and group-derived memories, not only your own lines. The group description is "
    "a transparency notice; it does not replace your individual /yue-enable action."
)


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
    "Google cannot be recalled. Yue does not automatically switch providers or retry when Gemini "
    "fails; no AI-generated reply is produced for a failed request. The group description is a "
    "transparency notice; it does not replace your individual /yue-enable action."
)


def _third_party_egress_decision(
    settings: Settings, provider: InferenceProvider
) -> DataEgressDecision:
    actual_provider_id = str(getattr(provider, "provider_id", "")).strip().casefold()
    actual_boundary = str(getattr(provider, "data_boundary", "unknown")).strip().casefold()
    if actual_provider_id == "mock" and actual_boundary == "local":
        # The deterministic Mock adapter has no model and performs no network I/O.
        # This path exists solely to validate Telegram routing and local storage safely.
        return evaluate_data_egress(
            profile=provider_profile_from_settings(settings),
            actual_provider_id=actual_provider_id,
            actual_provider_boundary=actual_boundary,
            classification=DataClassification.GROUP_THIRD_PARTY,
            third_party_context_consent=True,
        )
    if actual_provider_id != "google_gemini" or actual_boundary != "external":
        return DataEgressDecision(
            False,
            "The selected group pilot provider is not an approved local Mock or disclosed "
            "external Google Gemini Paid API. No content was sent to an external provider.",
            actual_provider_id or "unknown",
            DataClassification.GROUP_THIRD_PARTY,
        )
    return evaluate_group_third_party_egress(
        settings,
        actual_provider_id=actual_provider_id,
        actual_provider_boundary=actual_boundary,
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
        self.allowed_group_ids = allowed_group_ids
        self.client = client
        self.provider = provider
        self.database = database
        self.service = service
        self.groups = groups
        self.privacy = privacy
        self.started_at = started_at
        self.provider_id = str(provider.provider_id)
        self.local_validation_mode = (
            self.provider_id.casefold() == "mock"
            and str(getattr(provider, "data_boundary", "unknown")).casefold() == "local"
        )
        self.notice_version = (
            TELEGRAM_GROUP_LOCAL_NOTICE_VERSION
            if self.local_validation_mode
            else TELEGRAM_GROUP_GEMINI_NOTICE_VERSION
        )
        self.notice_seen: set[tuple[int, int]] = set()
        self.handled_message_ids: set[tuple[int, int]] = set()

    def _privacy_notice(self) -> str:
        return LOCAL_GROUP_VALIDATION_NOTICE if self.local_validation_mode else GROUP_PRIVACY_NOTICE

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
            owner_command = text.split(maxsplit=1)[0].split("@", maxsplit=1)[0].casefold()
            chat_type = self._chat_type(event)
            if sender_id == self.owner_id and owner_command in OWNER_ACCESS_COMMANDS:
                # Owner administration commands are handled only in the paired owner's DM.
                # Never store or forward them as group conversation content.
                return

            if command == "/yue-privacy":
                await event.reply(self._privacy_notice())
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
                        "The affected participant must retry /yue-stop before the group "
                        "can be re-approved."
                    )
                    return
                already_authorized = await self.groups.is_group_authorized(
                    owner_id=self.owner_id,
                    group_id=chat_id,
                    chat_type=chat_type,
                    notice_version=self.notice_version,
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
                    notice_version=self.notice_version,
                )
                if self.local_validation_mode:
                    await event.reply(
                        "This group is approved for Yue's local-only validation pilot. "
                        "This records your administrator approval and confirmation that the "
                        "group description discloses Yue's AI presence and local-only processing. "
                        "No group content will be sent to an external AI provider in this mode. "
                        "Each participant must still read /yue-privacy and explicitly send "
                        "/yue-enable."
                    )
                else:
                    await event.reply(
                        "This group is approved for Yue's Google Gemini Paid API pilot. "
                        "The command "
                        "records your administrator approval and confirmation that the group "
                        "description discloses external Gemini processing, and that this group is "
                        "not directed to or likely to be accessed by people under 18. Each "
                        "participant must still read /yue-privacy and explicitly send /yue-enable."
                    )
                return

            is_authorized = await self.groups.is_group_authorized(
                owner_id=self.owner_id,
                group_id=chat_id,
                chat_type=chat_type,
                notice_version=self.notice_version,
            )

            if command == "/yue-status":
                if not await self._is_admin(chat_id=chat_id, user_id=sender_id):
                    await event.reply("Only a group administrator can view Yue's group status.")
                    return
                count = await self.groups.participant_count(
                    owner_id=self.owner_id,
                    group_id=chat_id,
                    provider_id=self.provider_id,
                    notice_version=self.notice_version,
                )
                cleanup_pending = await self.groups.has_pending_cleanup(
                    owner_id=self.owner_id, group_id=chat_id
                )
                approval_status = "active" if is_authorized else "not active"
                provider_mode = (
                    "local Mock validation"
                    if self.local_validation_mode
                    else "Google Gemini Paid API (policy-gated)"
                )
                if not is_authorized:
                    processing_status = "disabled pending administrator approval"
                elif cleanup_pending:
                    processing_status = "paused pending withdrawal cleanup"
                else:
                    egress = _third_party_egress_decision(self.settings, self.provider)
                    processing_status = (
                        "available subject to participant consent"
                        if egress.allowed
                        else "blocked by provider privacy policy"
                    )
                await event.reply(
                    "Yue group status\n"
                    "Owner allowlist: yes\n"
                    f"Administrator approval: {approval_status}\n"
                    f"Individually opted-in participants: {count}\n"
                    f"Provider mode: {provider_mode}\n"
                    f"Processing: {processing_status}\n"
                    "Ordinary messages, media, history backfill and proactive messages: ignored"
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
                        "Yue's authorization was revoked and all participant opt-ins were "
                        "disabled, "
                        "but SQLite could not confirm the deletion checkpoint. The group remains "
                        "disabled; retry /yue-approve only after cleanup succeeds."
                    )
                    return
                await event.reply(
                    "Yue's authorization was revoked for this group. All participant opt-ins were "
                    "disabled and the locally stored group transcript and group-derived memories "
                    "were deleted."
                    if revoked or deletion.messages_deleted or deletion.memories_deleted
                    else (
                        "Yue had no active authorization here; the local group transcript "
                        "was cleared anyway."
                    )
                )
                return

            if command == "/yue-enable":
                if not is_authorized:
                    await event.reply(
                        "Yue is not enabled in this group. The owner must allowlist this group, "
                        "then a group administrator must update the disclosure and send "
                        "/yue-approve."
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
                        self._privacy_notice()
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
                    notice_version=self.notice_version,
                )
                if self.local_validation_mode:
                    await event.reply(
                        "Your opt-in is active for this local-only validation group. Yue will "
                        "only respond to your text messages when you mention her or reply to one "
                        "of her messages. Your opted-in messages and bounded opted-in group "
                        "context are stored locally and passed only to the deterministic Mock "
                        "test adapter. No external AI service receives them. "
                        "Use /yue-stop to withdraw."
                    )
                else:
                    await event.reply(
                        "Your opt-in is active for this group. Yue will only respond to your "
                        "text messages when you mention her or reply to one of her messages. "
                        "Your opted-in messages and bounded opted-in group context may be stored "
                        "locally and sent to Google Gemini under the notice you accepted. "
                        "Use /yue-stop to withdraw."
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
                if self.local_validation_mode:
                    await event.reply(
                        "Your group opt-in was revoked. Because the group transcript can contain "
                        "combined context, Yue deleted the entire locally stored group transcript "
                        "and group-derived memories. Local-only validation does not send group "
                        "content to external AI services. Content that may have been sent under "
                        "a previous provider configuration cannot be recalled."
                    )
                else:
                    await event.reply(
                        "Your group opt-in was revoked. Because the group transcript can contain "
                        "combined context, Yue deleted the entire locally stored group transcript "
                        "and group-derived memories. Content already sent to Google cannot be "
                        "recalled."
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
                notice_version=self.notice_version,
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
                    "Yue's provider checks no longer permit this request. No content "
                    "was sent to an external provider. " + decision.reason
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
