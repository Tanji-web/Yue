from __future__ import annotations

from app.inference.privacy import DataClassification


class MockInferenceProvider:
    """Deterministic zero-network provider for safe development and test runs.

    This is deliberately not an LLM. It does not inspect or echo the supplied
    transcript and exists to exercise Yue's orchestration without API usage,
    billing, or external data transfer.
    """

    provider_id = "mock"
    display_name = "Mock (no model)"
    data_boundary = "local"
    supports_images = False

    async def generate(
        self,
        *,
        system_instruction: str,
        transcript: str,
        max_output_tokens: int,
        data_classification: DataClassification = DataClassification.UNKNOWN,
        third_party_context_consent: bool = False,
    ) -> str:
        del system_instruction, transcript, max_output_tokens
        del data_classification, third_party_context_consent
        return (
            "Local Mock test successful: Yue received your message, but no language model "
            "was called and no data was sent to an external service."
        )

    async def close(self) -> None:
        return None
