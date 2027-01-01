from __future__ import annotations

from typing import Protocol

from app.inference.privacy import DataClassification


class ProviderRequestError(RuntimeError):
    """A provider failure with a sanitized, user-safe message.

    Adapters must never put raw response bodies, request contents, headers,
    API keys, or URLs containing credentials into ``user_message``.
    """

    def __init__(self, user_message: str) -> None:
        cleaned = user_message.strip()
        if not cleaned:
            cleaned = (
                "The AI provider could not complete this request. No automatic retry was made."
            )
        if len(cleaned) > 1_200:
            cleaned = cleaned[:1_197] + "..."
        self.user_message = cleaned
        super().__init__(cleaned)


class InferenceProvider(Protocol):
    provider_id: str
    data_boundary: str

    async def generate(
        self,
        *,
        system_instruction: str,
        transcript: str,
        max_output_tokens: int,
        data_classification: DataClassification,
        third_party_context_consent: bool = False,
    ) -> str: ...

    async def close(self) -> None: ...
