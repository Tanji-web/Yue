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
from app.telegram.consent import (
    TELEGRAM_CONSENT_NOTICE_VERSION,
    TELEGRAM_CONSENT_POLICY_VERSION,
    TelegramConsentRepository,
)
from app.telegram.group_routing import command_name
from app.telegram.privacy import TelegramPrivacyService
from app.telegram.provider_consent import (
    TELEGRAM_PROVIDER_CONSENT_NOTICE_VERSION,
    TELEGRAM_PROVIDER_CONSENT_POLICY_VERSION,
    TelegramProviderConsentRepository,
)

logger = logging.getLogger(__name__)

GUEST_LOCAL_NOTICE = (
    "Yue is an AI-powered Telegram helper. This private DM is enabled only because the "
    "account was explicitly allowlisted by Yue's owner. If you send /consent after reading "
    "this notice, Yue may store messages from this private chat in encrypted local SQLite. "
    "This local-storage permission does not permit external AI processing. Review /ai-privacy "
    "and separately send /ai-consent before any message or bounded recent history can be sent "
    "to the configured Google Gemini Paid API. The paid service does not use submitted "
    "content to improve Google products, but Google may retain prompts/responses for a limited "
    "period for safety, abuse-prevention and legal purposes; the exact duration is not "
    "published, and human review may occur. This is not Zero Data Retention. The Gemini API "
    "terms require the developer to be at least 18 and prohibit API clients directed towards "
    "or likely to be accessed by people under 18; the owner must not enable this integration "
    "for a group or user audience that does not meet those requirements. The API is restricted "
    "to professional or business development purposes, not consumer use. Do not send "
    "passwords, login codes, API keys, financial credentials, medical records or other highly "
    "sensitive information. Use /stop to revoke both permissions and delete this DM's local "
    "conversation history, or /ai-stop to stop future external processing while retaining "
    "local history. Content already sent to Google cannot be recalled."
)

GUEST_AI_NOTICE = (
    "External AI processing disclosure for this allowlisted private DM. After you review this "
    "notice and send /ai-consent, Yue may send your latest message, bounded recent history "
    "from this DM and Yue's instructions to Google Gemini Developer API through the owner's "
    "configured Paid-tier project. Google states that Paid Services content is not used to "
    "improve its products. Prompts and responses may nevertheless be logged for a limited, "
    "unspecified period for safety, abuse-prevention and legal purposes; human review may "
    "occur, and data may be stored in countries where Google or its agents operate. This is "
    "not Zero Data Retention. Yue's sensitive-content filter remains active, but it is not a "
    "perfect detector. Do not send passwords, login codes, API keys, financial credentials, "
    "medical records or other highly sensitive information. /ai-stop revokes future external "
    "processing while retaining local history; /stop revokes both grants and deletes local "
    "history. Neither command can recall content already sent to Google."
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


class TelegramGuestDMHandler:
    """Consent-gated handler for owner-allowlisted private DMs."""

    def __init__(
        self,
        *,
        settings: Settings,
        owner_id: int,
        allowed_user_ids: set[int],
        provider: InferenceProvider,
        database: Database,
        service: ConversationService,
        local_consents: TelegramConsentRepository,
        provider_consents: TelegramProviderConsentRepository,
        privacy: TelegramPrivacyService,
        started_at: datetime,
    ) -> None:
        self.settings = settings
        self.owner_id = owner_id
        self.allowed_user_ids = set(allowed_user_ids) - {owner_id}
        self.provider = provider
        self.database = database
        self.service = service
        self.local_consents = local_consents
        self.provider_consents = provider_consents
        self.privacy = privacy
        self.started_at = started_at
        self.provider_id = str(provider.provider_id)
        self.local_notice_seen: set[int] = set()
        self.provider_notice_seen: set[int] = set()
        self.handled_message_ids: set[tuple[int, int]] = set()

    async def __call__(self, event: Any) -> None:
        try:
            if getattr(event, "out", False) or not getattr(event, "is_private", False):
                return
            sender_id = getattr(event, "sender_id", None)
            chat_id = getattr(event, "chat_id", None)
            if (
                isinstance(sender_id, bool)
                or not isinstance(sender_id, int)
                or sender_id not in self.allowed_user_ids
                or chat_id != sender_id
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
            if len(self.handled_message_ids) > 2_000:
                self.handled_message_ids.clear()
                self.handled_message_ids.add(scope)

            if getattr(message, "media", None) is not None:
                return
            text = str(getattr(event, "raw_text", "") or "").strip()
            if not text:
                return
            if len(text) > 5_000:
                await event.reply(
                    "That message is too long for this pilot. Please send up to 5,000 characters."
                )
                return
            command = command_name(text)

            if command in {"/start", "/privacy"}:
                await event.reply(GUEST_LOCAL_NOTICE)
                self.local_notice_seen.add(sender_id)
                return
            if command == "/consent":
                if sender_id not in self.local_notice_seen:
                    await event.reply(
                        GUEST_LOCAL_NOTICE + "\n\nPlease read this notice, then send /consent "
                        "again to enable local storage."
                    )
                    self.local_notice_seen.add(sender_id)
                    return
                await self.local_consents.record_consent(
                    actor_user_id=sender_id,
                    telegram_user_id=sender_id,
                    chat_id=sender_id,
                    chat_type="private",
                    policy_version=TELEGRAM_CONSENT_POLICY_VERSION,
                    notice_version=TELEGRAM_CONSENT_NOTICE_VERSION,
                    affirmative=True,
                    source_message_id=message_id,
                )
                await event.reply(
                    "Local-storage consent recorded for this private DM. External AI processing "
                    "is still disabled; review /ai-privacy and send /ai-consent separately."
                )
                return
            if command == "/ai-privacy":
                await event.reply(GUEST_AI_NOTICE)
                self.provider_notice_seen.add(sender_id)
                return
            if command == "/ai-consent":
                local_active = await self.local_consents.has_active_consent(
                    telegram_user_id=sender_id,
                    chat_id=sender_id,
                    chat_type="private",
                )
                if not local_active:
                    await event.reply(
                        "First review /privacy and enable local storage with /consent."
                    )
                    return
                decision = _third_party_egress_decision(self.settings, self.provider)
                if not decision.allowed:
                    await event.reply(
                        "External AI consent was not recorded because the owner's provider "
                        "configuration does not currently permit third-party data. "
                        + decision.reason
                    )
                    return
                if sender_id not in self.provider_notice_seen:
                    await event.reply(
                        GUEST_AI_NOTICE
                        + "\n\nPlease read this disclosure, then send /ai-consent again."
                    )
                    self.provider_notice_seen.add(sender_id)
                    return
                await self.provider_consents.record_consent(
                    actor_user_id=sender_id,
                    telegram_user_id=sender_id,
                    chat_id=sender_id,
                    chat_type="private",
                    provider_id=self.provider_id,
                    policy_version=TELEGRAM_PROVIDER_CONSENT_POLICY_VERSION,
                    notice_version=TELEGRAM_PROVIDER_CONSENT_NOTICE_VERSION,
                    affirmative=True,
                    source_message_id=message_id,
                )
                await event.reply(
                    "Separate external-AI consent is active for this allowlisted private DM. "
                    "Your messages and bounded DM history may be sent to Google Gemini, subject "
                    "to the privacy gate. Use /ai-stop to stop future provider processing or "
                    "/stop to revoke both grants and delete this DM's local history."
                )
                return
            if command == "/ai-stop":
                revoked = await self.provider_consents.revoke_consent(
                    actor_user_id=sender_id,
                    telegram_user_id=sender_id,
                    chat_id=sender_id,
                    chat_type="private",
                    provider_id=self.provider_id,
                )
                self.provider_notice_seen.discard(sender_id)
                await event.reply(
                    "External-AI consent revoked. Future messages from this DM will not be sent "
                    "to Google. Existing local history is retained; content already sent cannot "
                    "be recalled."
                    if revoked
                    else "No active external-AI consent remained. Local history is unchanged."
                )
                return
            if command == "/stop":
                await self.provider_consents.revoke_consent(
                    actor_user_id=sender_id,
                    telegram_user_id=sender_id,
                    chat_id=sender_id,
                    chat_type="private",
                    provider_id=self.provider_id,
                )
                result = await self.privacy.withdraw_consent(
                    actor_user_id=sender_id,
                    telegram_user_id=sender_id,
                    chat_id=sender_id,
                    chat_type="private",
                )
                self.local_notice_seen.discard(sender_id)
                self.provider_notice_seen.discard(sender_id)
                await event.reply(
                    "Both permissions were revoked and this private DM's local history was "
                    "deleted. Content already sent to Google cannot be recalled. Send /start "
                    "to review the notice again."
                    if result.consent_revoked or result.deletion.messages_deleted
                    else "No active local consent remained; local DM history was cleared anyway."
                )
                return
            if command == "/status":
                local_active = await self.local_consents.has_active_consent(
                    telegram_user_id=sender_id, chat_id=sender_id, chat_type="private"
                )
                provider_active = await self.provider_consents.has_active_consent(
                    telegram_user_id=sender_id,
                    chat_id=sender_id,
                    chat_type="private",
                    provider_id=self.provider_id,
                )
                decision = _third_party_egress_decision(self.settings, self.provider)
                await event.reply(
                    "Yue guest-DM status\n"
                    f"Allowlisted: yes\nLocal-storage consent: "
                    f"{'active' if local_active else 'not active'}\n"
                    f"External-AI consent: {'active' if provider_active else 'not active'}\n"
                    f"Third-party provider policy: "
                    f"{'available' if decision.allowed else 'blocked'}\n"
                    f"Provider policy: {decision.reason}"
                )
                return
            if command in {"/help", "/about"}:
                await event.reply(
                    "Yue is an AI helper. This private DM is available because the owner "
                    "allowlisted your Telegram ID. Review /privacy, then /consent, /ai-privacy "
                    "and /ai-consent before sending messages for processing."
                )
                return

            local_active = await self.local_consents.has_active_consent(
                telegram_user_id=sender_id,
                chat_id=sender_id,
                chat_type="private",
            )
            provider_active = await self.provider_consents.has_active_consent(
                telegram_user_id=sender_id,
                chat_id=sender_id,
                chat_type="private",
                provider_id=self.provider_id,
            )
            if not local_active or not provider_active:
                await event.reply(
                    "This message was not stored or sent to an AI provider. Review /privacy and "
                    "complete the separate /consent, /ai-privacy and /ai-consent steps first."
                )
                return
            decision = _third_party_egress_decision(self.settings, self.provider)
            if not decision.allowed:
                await event.reply(
                    "Yue's third-party privacy checks no longer permit this request. "
                    "No content was sent to the provider. " + decision.reason
                )
                return
            reply = await self.service.respond(
                text,
                conversation_key=f"guest:telegram:{sender_id}",
                audience=ConversationAudience.GUEST_DM,
                third_party_context_consent=True,
                telegram_message_origin=TelegramMessageOrigin(
                    owner_id=self.owner_id,
                    chat_id=sender_id,
                    chat_type="private",
                    telegram_user_id=sender_id,
                    telegram_message_id=message_id,
                ),
            )
            if reply is not None:
                await event.reply(reply)
        except Exception as exc:
            logger.error("Yue Telegram guest-DM handler failed (%s)", type(exc).__name__)
            try:
                await event.reply(
                    "Yue could not complete this request. No automatic retry was made. "
                    "Check the privacy status before trying again."
                )
            except Exception as reply_exc:
                logger.error(
                    "Yue could not send guest-DM error notice (%s)", type(reply_exc).__name__
                )
