from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.inference.gemini import GeminiAdapter, OutboundDataBlocked
from app.inference.image_input import LocalImage
from app.inference.privacy import DataClassification, ProviderPrivacyProfile


class FakeModels:
    def __init__(self) -> None:
        self.kwargs = None

    async def generate_content(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(text="I can see the supplied image.")


def _test_business_profile() -> ProviderPrivacyProfile:
    return ProviderPrivacyProfile(
        provider_id="test-provider",
        account_tier="test-only",
        boundary="external",
        application_use_case="business",
        application_use_case_confirmed=True,
        policy_reviewed=True,
        policy_url="https://example.test/terms",
        policy_revision="test-fixture-v1",
        valid_until=date.today() + timedelta(days=2),
        consumer_use_allowed=False,
        developer_eligibility_confirmed=True,
        audience_eligibility_confirmed=True,
        training_status="not_used",
        human_review_status="not_possible",
        human_review_disclosed=False,
        retention_days=0,
        retention_verified=True,
        max_retention_days=0,
        allowed_classifications=frozenset({DataClassification.PERSONAL}),
        image_egress_enabled=True,
    )


async def test_generate_with_images_builds_multimodal_request_after_gate_passes() -> None:
    adapter = GeminiAdapter.__new__(GeminiAdapter)
    adapter.model = "test-model"
    adapter.temperature = 0.7
    # Test-only identity override: the mocked transport does not contact Google.
    adapter.provider_id = "test-provider"
    adapter.privacy_profile = _test_business_profile()
    models = FakeModels()
    adapter.client = SimpleNamespace(aio=SimpleNamespace(models=models))

    response = await adapter.generate_with_images(
        system_instruction="Yue persona",
        prompt="Compare these images.",
        images=[LocalImage(mime_type="image/png", data=b"\x89PNG\r\n\x1a\nexample")],
        max_output_tokens=200,
    )

    assert response == "I can see the supplied image."
    assert models.kwargs is not None
    assert models.kwargs["model"] == "test-model"
    assert len(models.kwargs["contents"]) == 3
    assert "do not identify real people" in models.kwargs["config"].system_instruction


async def test_generate_with_images_is_blocked_by_default_profile_without_sending_bytes() -> None:
    adapter = GeminiAdapter.__new__(GeminiAdapter)
    adapter.model = "test-model"
    adapter.temperature = 0.7
    adapter.privacy_profile = ProviderPrivacyProfile(
        provider_id="google_gemini",
        account_tier="free",
        boundary="external",
        application_use_case="consumer",
        application_use_case_confirmed=False,
        policy_reviewed=False,
        policy_url="",
        policy_revision="",
        valid_until=None,
        consumer_use_allowed=False,
        developer_eligibility_confirmed=False,
        audience_eligibility_confirmed=False,
        training_status="unknown",
        human_review_status="unknown",
        human_review_disclosed=False,
        retention_days=None,
        retention_verified=False,
        max_retention_days=0,
        allowed_classifications=frozenset({DataClassification.PUBLIC}),
    )
    models = FakeModels()
    adapter.client = SimpleNamespace(aio=SimpleNamespace(models=models))

    response = await adapter.generate_with_images(
        system_instruction="Yue persona",
        prompt="Compare these images.",
        images=[LocalImage(mime_type="image/png", data=b"private-image-bytes")],
        max_output_tokens=200,
    )

    assert "No image bytes or question were sent" in response
    assert models.kwargs is None


async def test_text_generation_blocks_before_provider_request_when_profile_is_default() -> None:
    adapter = GeminiAdapter.__new__(GeminiAdapter)
    adapter.model = "gemini-3.1-flash-lite"
    adapter.temperature = 0.7
    adapter.privacy_profile = ProviderPrivacyProfile(
        provider_id="google_gemini",
        account_tier="free",
        boundary="external",
        application_use_case="consumer",
        application_use_case_confirmed=False,
        policy_reviewed=False,
        policy_url="",
        policy_revision="",
        valid_until=None,
        consumer_use_allowed=False,
        developer_eligibility_confirmed=False,
        audience_eligibility_confirmed=False,
        training_status="unknown",
        human_review_status="unknown",
        human_review_disclosed=False,
        retention_days=None,
        retention_verified=False,
        max_retention_days=0,
        allowed_classifications=frozenset({DataClassification.PUBLIC}),
    )
    models = FakeModels()
    adapter.client = SimpleNamespace(aio=SimpleNamespace(models=models))

    with pytest.raises(OutboundDataBlocked):
        await adapter.generate(
            system_instruction="Yue persona",
            transcript="Personal owner conversation",
            max_output_tokens=100,
            data_classification=DataClassification.PERSONAL,
        )
    assert models.kwargs is None


async def test_generate_with_images_rejects_empty_image_list() -> None:
    adapter = GeminiAdapter.__new__(GeminiAdapter)
    with pytest.raises(ValueError, match="At least one image"):
        await adapter.generate_with_images(
            system_instruction="Yue persona",
            prompt="Describe it.",
            images=[],
            max_output_tokens=100,
        )


async def test_generate_with_images_blocks_sensitive_prompt_before_provider_request() -> None:
    adapter = GeminiAdapter.__new__(GeminiAdapter)
    adapter.model = "test-model"
    adapter.temperature = 0.7
    adapter.provider_id = "test-provider"
    adapter.privacy_profile = _test_business_profile()
    models = FakeModels()
    adapter.client = SimpleNamespace(aio=SimpleNamespace(models=models))

    response = await adapter.generate_with_images(
        system_instruction="Yue persona",
        prompt="Please use this API key: sk-abcdefghijklmnop123456",
        images=[LocalImage(mime_type="image/png", data=b"private-image-bytes")],
        max_output_tokens=200,
    )

    assert "No image bytes or question were sent" in response
    assert models.kwargs is None


async def test_generate_cannot_mislabel_a_recognizable_secret_as_public() -> None:
    adapter = GeminiAdapter.__new__(GeminiAdapter)
    adapter.model = "test-model"
    adapter.temperature = 0.7
    adapter.provider_id = "test-provider"
    adapter.privacy_profile = _test_business_profile()
    models = FakeModels()
    adapter.client = SimpleNamespace(aio=SimpleNamespace(models=models))

    with pytest.raises(OutboundDataBlocked):
        await adapter.generate(
            system_instruction="Yue persona",
            transcript="The API key is sk-abcdefghijklmnop123456",
            max_output_tokens=100,
            data_classification=DataClassification.PUBLIC,
        )

    assert models.kwargs is None


async def test_generate_with_images_stays_disabled_even_when_personal_text_is_allowed() -> None:
    adapter = GeminiAdapter.__new__(GeminiAdapter)
    adapter.model = "test-model"
    adapter.temperature = 0.7
    adapter.provider_id = "test-provider"
    profile = _test_business_profile()
    adapter.privacy_profile = ProviderPrivacyProfile(
        provider_id=profile.provider_id,
        account_tier=profile.account_tier,
        boundary=profile.boundary,
        application_use_case=profile.application_use_case,
        application_use_case_confirmed=profile.application_use_case_confirmed,
        policy_reviewed=profile.policy_reviewed,
        policy_url=profile.policy_url,
        policy_revision=profile.policy_revision,
        valid_until=profile.valid_until,
        consumer_use_allowed=profile.consumer_use_allowed,
        developer_eligibility_confirmed=profile.developer_eligibility_confirmed,
        audience_eligibility_confirmed=profile.audience_eligibility_confirmed,
        training_status=profile.training_status,
        human_review_status=profile.human_review_status,
        human_review_disclosed=profile.human_review_disclosed,
        retention_days=profile.retention_days,
        retention_verified=profile.retention_verified,
        max_retention_days=profile.max_retention_days,
        allowed_classifications=profile.allowed_classifications,
        retention_mode=profile.retention_mode,
        retention_uncertainty_accepted=profile.retention_uncertainty_accepted,
        image_egress_enabled=False,
    )
    models = FakeModels()
    adapter.client = SimpleNamespace(aio=SimpleNamespace(models=models))

    response = await adapter.generate_with_images(
        system_instruction="Yue persona",
        prompt="Compare these images.",
        images=[LocalImage(mime_type="image/png", data=b"private-image-bytes")],
        max_output_tokens=200,
    )

    assert "Image analysis is disabled" in response
    assert "No image bytes or question were sent" in response
    assert models.kwargs is None
