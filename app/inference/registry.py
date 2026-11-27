from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from app.config import Settings
from app.inference.base import InferenceProvider
from app.security.vault import SecretStore


@dataclass(frozen=True)
class ProviderDescriptor:
    provider_id: str
    display_name: str
    data_boundary: str
    supports_images: bool
    requires_api_key: bool
    description: str


ProviderFactory = Callable[[Settings, SecretStore | None], InferenceProvider]


class ProviderRegistry:
    """Small explicit registry; providers are imported only when selected."""

    def __init__(self) -> None:
        self._providers: dict[str, tuple[ProviderDescriptor, ProviderFactory]] = {}

    def register(self, descriptor: ProviderDescriptor, factory: ProviderFactory) -> None:
        provider_id = _validate_provider_id(descriptor.provider_id)
        if provider_id in self._providers:
            raise ValueError(f"Inference provider {provider_id!r} is already registered")
        if descriptor.data_boundary not in {"local", "external"}:
            raise ValueError("Provider data boundary must be 'local' or 'external'")
        self._providers[provider_id] = (descriptor, factory)

    def descriptors(self) -> tuple[ProviderDescriptor, ...]:
        return tuple(item[0] for item in self._providers.values())

    def descriptor(self, provider_id: str) -> ProviderDescriptor:
        normalized = _validate_provider_id(provider_id)
        try:
            return self._providers[normalized][0]
        except KeyError as exc:
            raise ValueError(f"Unsupported inference provider: {normalized}") from exc

    def create(
        self,
        provider_id: str,
        *,
        settings: Settings,
        credential_store: SecretStore | None = None,
    ) -> InferenceProvider:
        normalized = _validate_provider_id(provider_id)
        try:
            _, factory = self._providers[normalized]
        except KeyError as exc:
            raise ValueError(f"Unsupported inference provider: {normalized}") from exc
        return factory(settings, credential_store)


def _validate_provider_id(provider_id: str) -> str:
    normalized = str(provider_id).strip().casefold()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", normalized):
        raise ValueError("Provider ID must be a simple lowercase identifier")
    return normalized


def provider_credential_name(provider_id: str) -> str:
    """Return a namespaced OS-credential-store key for one provider."""
    return f"inference-api-key:{_validate_provider_id(provider_id)}"


def save_provider_api_key(
    provider_id: str,
    api_key: str,
    *,
    credential_store: SecretStore,
) -> None:
    normalized = _validate_provider_id(provider_id)
    cleaned = api_key.strip()
    if len(cleaned) < 20:
        raise ValueError("The API key looks too short; nothing was saved")
    if normalized == "mock":
        raise ValueError("The mock provider does not use an API key")
    credential_store.set(provider_credential_name(normalized), cleaned)
    # Preserve compatibility with existing Gemini deployments and older CLI use.
    if normalized == "google_gemini":
        credential_store.set("gemini-api-key", cleaned)


def load_provider_api_key(
    provider_id: str,
    settings: Settings,
    *,
    credential_store: SecretStore | None,
) -> str | None:
    normalized = _validate_provider_id(provider_id)
    if normalized == "google_gemini" and settings.gemini_api_key is not None:
        configured = settings.gemini_api_key.get_secret_value().strip()
        if configured:
            return configured
    if credential_store is None:
        return None
    value = credential_store.get(provider_credential_name(normalized))
    if value:
        return value.strip() or None
    # Read old Gemini key names without requiring the user to configure again.
    if normalized == "google_gemini":
        legacy_value = credential_store.get("gemini-api-key")
        return legacy_value.strip() if legacy_value and legacy_value.strip() else None
    return None


def _create_mock(settings: Settings, credential_store: SecretStore | None) -> InferenceProvider:
    del settings, credential_store
    from app.inference.mock import MockInferenceProvider

    return MockInferenceProvider()


def _create_gemini(settings: Settings, credential_store: SecretStore | None) -> InferenceProvider:
    api_key = load_provider_api_key("google_gemini", settings, credential_store=credential_store)
    if not api_key:
        raise ValueError(
            "Gemini API key is not configured. Use 'uv run companion provider set-key "
            "google_gemini' to store it securely in Yue's secure credential store."
        )
    # Lazy import: running in mock mode does not import or initialize Google's SDK.
    try:
        from app.inference.gemini import GeminiAdapter
    except ImportError as exc:
        raise RuntimeError(
            "The Gemini SDK is not installed in this environment. The mock provider "
            "continues to work without it."
        ) from exc
    return GeminiAdapter(
        api_key=api_key,
        model=settings.gemini_model,
        temperature=settings.gemini_temperature,
        settings=settings,
    )


def _create_openrouter(
    settings: Settings, credential_store: SecretStore | None
) -> InferenceProvider:
    api_key = load_provider_api_key("openrouter", settings, credential_store=credential_store)
    if not api_key:
        raise ValueError(
            "OpenRouter API key is not configured. Use 'uv run companion provider set-key "
            "openrouter'. The key will be stored in Yue's secure credential store."
        )
    # Lazy import: Mock mode does not initialize any external provider code.
    from app.inference.openrouter import OpenRouterAdapter

    return OpenRouterAdapter(
        api_key=api_key,
        settings=settings,
        temperature=settings.gemini_temperature,
    )


DEFAULT_PROVIDER_REGISTRY = ProviderRegistry()
DEFAULT_PROVIDER_REGISTRY.register(
    ProviderDescriptor(
        provider_id="mock",
        display_name="Mock (no model)",
        data_boundary="local",
        supports_images=False,
        requires_api_key=False,
        description="Deterministic testing provider; no model and no network access.",
    ),
    _create_mock,
)
DEFAULT_PROVIDER_REGISTRY.register(
    ProviderDescriptor(
        provider_id="google_gemini",
        display_name="Google Gemini Developer API",
        data_boundary="external",
        supports_images=True,
        requires_api_key=True,
        description=(
            "External Google Gemini API; personal-content egress requires a reviewed Paid-tier "
            "privacy profile. Sensitive content remains blocked."
        ),
    ),
    _create_gemini,
)
DEFAULT_PROVIDER_REGISTRY.register(
    ProviderDescriptor(
        provider_id="openrouter",
        display_name="OpenRouter (free, privacy-filtered)",
        data_boundary="external",
        supports_images=False,
        requires_api_key=True,
        description=(
            "Pinned Gemma 4 free variant. Requests require ZDR, data-collection denial, "
            "no provider fallback, strict parameter support and a zero-price cap."
        ),
    ),
    _create_openrouter,
)


def create_provider(
    settings: Settings,
    *,
    credential_store: SecretStore | None = None,
    registry: ProviderRegistry = DEFAULT_PROVIDER_REGISTRY,
) -> InferenceProvider:
    """Create the configured provider without importing unselected SDKs."""
    return registry.create(
        settings.inference_provider,
        settings=settings,
        credential_store=credential_store,
    )


def provider_descriptor(
    provider_id: str, *, registry: ProviderRegistry = DEFAULT_PROVIDER_REGISTRY
) -> ProviderDescriptor:
    return registry.descriptor(provider_id)
