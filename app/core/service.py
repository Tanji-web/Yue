from __future__ import annotations

import asyncio
import re

from app.config import Settings
from app.core.context_builder import build_memory_notes, build_transcript
from app.core.identity import direct_identity_response
from app.core.persona import ConversationAudience, load_personality
from app.database.connection import Database, TelegramMessageOrigin
from app.inference.base import InferenceProvider, ProviderRequestError
from app.inference.privacy import (
    DataClassification,
    classify_message_data,
    evaluate_data_egress,
    evaluate_group_third_party_egress,
    evaluate_guest_dm_third_party_egress,
    provider_profile_from_settings,
)

_REFERENCE_FOLLOW_UP_TERMS = {
    "again",
    "earlier",
    "favorite",
    "favourite",
    "it",
    "now",
    "one",
    "same",
    "that",
    "them",
    "these",
    "this",
    "those",
    "which",
    "remember",
    "recall",
}


def _is_reference_follow_up(text: str) -> bool:
    """Detect short follow-ups that depend on the immediately preceding topic."""
    terms = {term.casefold() for term in re.findall(r"[\w'-]{2,}", text)}
    return bool(terms & _REFERENCE_FOLLOW_UP_TERMS)


class ConversationService:
    """Provider-independent conversation orchestration for Yue's local application."""

    def __init__(
        self,
        *,
        settings: Settings,
        database: Database,
        inference: InferenceProvider,
    ) -> None:
        self.settings = settings
        self.database = database
        self.inference = inference
        self._provider_privacy_profile = provider_profile_from_settings(settings)
        # Keep the service-level and adapter-level policy snapshots identical.
        # This is an optional adapter extension; test/local providers need not implement it.
        set_privacy_profile = getattr(inference, "set_privacy_profile", None)
        if callable(set_privacy_profile):
            set_privacy_profile(self._provider_privacy_profile)
        self.personality_path = settings.resolved_personality_path()
        self._personalities = {
            audience: load_personality(self.personality_path, audience=audience)
            for audience in ConversationAudience
        }
        # Backwards-compatible neutral persona. It is intentionally safe for
        # unknown/external contexts and contains no owner-private narration.
        self.personality = self._personalities[ConversationAudience.UNKNOWN]
        self._turn_lock = asyncio.Lock()

    def personality_for(self, audience: ConversationAudience | str) -> str:
        """Return the prompt for a trusted, explicitly selected audience."""
        try:
            selected = ConversationAudience(audience)
        except ValueError as exc:
            raise ValueError(f"Unsupported conversation audience: {audience!r}") from exc
        return self._personalities[selected]

    async def respond(
        self,
        text: str,
        *,
        conversation_key: str = "unknown:local",
        audience: ConversationAudience | str = ConversationAudience.UNKNOWN,
        third_party_context_consent: bool = False,
        telegram_message_origin: TelegramMessageOrigin | None = None,
    ) -> str | None:
        try:
            selected_audience = ConversationAudience(audience)
        except ValueError as exc:
            raise ValueError(f"Unsupported conversation audience: {audience!r}") from exc

        expected_prefix = {
            ConversationAudience.OWNER_PRIVATE: "owner:",
            ConversationAudience.GUEST_DM: "guest:",
            ConversationAudience.GROUP: "group:",
            ConversationAudience.UNKNOWN: "unknown:",
        }[selected_audience]
        if not conversation_key.startswith(expected_prefix):
            raise ValueError(
                f"Conversation key must start with {expected_prefix!r} "
                f"for audience {selected_audience.value!r}"
            )

        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Message cannot be empty")
        async with self._turn_lock:
            if telegram_message_origin is None:
                await self.database.save_message(
                    conversation_key=conversation_key,
                    role="user",
                    content=cleaned,
                )
            else:
                saved_id = await self.database.save_telegram_message(
                    conversation_key=conversation_key,
                    content=cleaned,
                    origin=telegram_message_origin,
                )
                if saved_id is None:
                    return None
            # Direct identity and internal-detail questions use deterministic
            # disclosure rules. They do not cross the inference-provider boundary.
            identity_reply = direct_identity_response(cleaned, audience=selected_audience)
            if identity_reply is not None:
                await self.database.save_message(
                    conversation_key=conversation_key,
                    role="assistant",
                    content=identity_reply,
                )
                return identity_reply

            history = await self.database.recent_messages(
                conversation_key=conversation_key,
                limit=self.settings.context_message_limit,
                include_telegram_user_ids=selected_audience is ConversationAudience.GROUP,
            )
            transcript = build_transcript(
                history,
                char_budget=self.settings.context_char_budget,
                owner_private=selected_audience is ConversationAudience.OWNER_PRIVATE,
                # The owner ID comes from the application's trusted Telegram provenance,
                # never from a display name or participant-supplied message text.
                group_owner_user_id=(
                    telegram_message_origin.owner_id
                    if selected_audience is ConversationAudience.GROUP
                    and telegram_message_origin is not None
                    else None
                ),
            )
            # Owner memories (including saved visual memories) are private.
            # Guest, group and unknown contexts never retrieve them.
            memories = []
            if selected_audience is ConversationAudience.OWNER_PRIVATE:
                memories = await self.database.retrieve_memories(
                    cleaned,
                    limit=self.settings.memory_retrieval_limit,
                )
            if selected_audience is ConversationAudience.OWNER_PRIVATE and _is_reference_follow_up(
                cleaned
            ):
                # Short referential messages need the recent transcript to identify their
                # subject. Search this bounded context separately.
                contextual_memories = await self.database.retrieve_memories(
                    transcript,
                    limit=self.settings.memory_retrieval_limit,
                )
                seen_ids = {int(memory["id"]) for memory in memories}
                for memory in contextual_memories:
                    memory_id = int(memory["id"])
                    if memory_id not in seen_ids:
                        memories.append(memory)
                        seen_ids.add(memory_id)
                    if len(memories) >= self.settings.memory_retrieval_limit:
                        break
            memory_notes = build_memory_notes(memories)
            # Classify the complete outbound payload, not just the latest user
            # message. A secret in recent history or a retrieved memory must also
            # block the provider call.
            system_instruction = self.personality_for(selected_audience)
            if memory_notes:
                system_instruction += "\n\n" + memory_notes
            # Scan user-controlled content and retrieved notes, not static
            # persona instructions (which may mention terms such as "API key"
            # as security guidance and would otherwise cause false positives).
            outbound_content = "\n\n".join((cleaned, transcript, memory_notes))
            classification = classify_message_data(
                audience=selected_audience.value,
                text=outbound_content,
            )
            provider_id = getattr(self.inference, "provider_id", "")
            actual_boundary = getattr(self.inference, "data_boundary", "unknown")
            if (
                selected_audience is ConversationAudience.GROUP
                and classification is DataClassification.GROUP_THIRD_PARTY
                and actual_boundary == "external"
            ):
                decision = evaluate_group_third_party_egress(
                    self.settings,
                    actual_provider_id=provider_id,
                    actual_provider_boundary=actual_boundary,
                    third_party_context_consent=third_party_context_consent,
                    profile=self._provider_privacy_profile,
                )
            elif (
                selected_audience is ConversationAudience.GUEST_DM
                and classification is DataClassification.GUEST_DM_THIRD_PARTY
                and actual_boundary == "external"
            ):
                decision = evaluate_guest_dm_third_party_egress(
                    self.settings,
                    actual_provider_id=provider_id,
                    actual_provider_boundary=actual_boundary,
                    third_party_context_consent=third_party_context_consent,
                    profile=self._provider_privacy_profile,
                )
            else:
                decision = evaluate_data_egress(
                    profile=self._provider_privacy_profile,
                    actual_provider_id=provider_id,
                    actual_provider_boundary=actual_boundary,
                    classification=classification,
                    third_party_context_consent=(
                        third_party_context_consent
                        and selected_audience
                        in {ConversationAudience.GUEST_DM, ConversationAudience.GROUP}
                    ),
                )
            if not decision.allowed:
                # Keep the received message locally, but do not send it to the
                # provider. Persist the explanation so a restart does not erase it.
                if classification.value == "sensitive":
                    blocked_reply = (
                        "This message or its recent context appears to contain sensitive "
                        "details. I kept it on this device; nothing was sent to an external "
                        "AI provider."
                    )
                else:
                    blocked_reply = (
                        "I kept that message on this device. I haven't sent its content to an "
                        "external AI provider because the privacy checks are not complete. "
                        "Review the provider privacy settings before trying again."
                    )
                await self.database.save_message(
                    conversation_key=conversation_key,
                    role="assistant",
                    content=blocked_reply,
                )
                return blocked_reply

            try:
                reply = await self.inference.generate(
                    system_instruction=system_instruction,
                    transcript=transcript,
                    max_output_tokens=self.settings.gemini_max_output_tokens,
                    data_classification=classification,
                    third_party_context_consent=third_party_context_consent,
                )
            except ProviderRequestError as exc:
                # Adapters expose only a sanitized user_message. Persist that safe
                # status as the assistant half of this turn so the next prompt does
                # not inherit an orphaned user message. Unexpected programming errors
                # still propagate to the caller and are not silently swallowed.
                reply = exc.user_message
            await self.database.save_message(
                conversation_key=conversation_key,
                role="assistant",
                content=reply,
            )
            return reply

    async def reset_context(self) -> int:
        async with self._turn_lock:
            return await self.database.reset_session()
