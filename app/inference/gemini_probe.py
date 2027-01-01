from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from typing import Protocol

from app.config import Settings
from app.inference.gemini_probe_contract import (
    CONFIRMATION_TEXT,
    PROBE_MARKER,
    PROBE_MODEL_ID,
    PROBE_PROMPT,
    PROBE_SYSTEM_INSTRUCTION,
)

__all__ = [
    "CONFIRMATION_TEXT",
    "PROBE_MARKER",
    "PROBE_MODEL_ID",
    "PROBE_PROMPT",
    "PROBE_SYSTEM_INSTRUCTION",
    "GeminiProbeError",
    "_safe_failure_hint",
    "_safe_http_status",
    "run_synthetic_probe",
]


class CredentialReader(Protocol):
    def get(self, name: str) -> str | None: ...


class SyntheticProbeAdapter(Protocol):
    async def generate_synthetic_probe(self) -> str: ...

    async def close(self) -> None: ...


AdapterFactory = Callable[[str, Settings], SyntheticProbeAdapter]


class GeminiProbeError(RuntimeError):
    """The fixed, synthetic Gemini connectivity check could not complete."""


def _load_api_key(settings: Settings, credential_store: CredentialReader | None) -> str:
    if settings.gemini_api_key is not None:
        configured = settings.gemini_api_key.get_secret_value().strip()
        if configured:
            return configured

    if credential_store is None:
        from app.security.vault import default_credential_store

        credential_store = default_credential_store()

    # Match the provider registry's current key name and legacy Gemini key name.
    value = credential_store.get("inference-api-key:google_gemini")
    if not value:
        value = credential_store.get("gemini-api-key")
    if not value or not value.strip():
        raise GeminiProbeError(
            "Gemini API key is not configured. Save it with "
            "'uv run companion provider set-key google_gemini'."
        )
    return value.strip()


def _create_adapter(api_key: str, settings: Settings) -> SyntheticProbeAdapter:
    # Lazy import keeps the normal Mock CLI path independent of Google's SDK.
    from app.inference.gemini import GeminiAdapter

    return GeminiAdapter(
        api_key=api_key,
        model=PROBE_MODEL_ID,
        temperature=0.4,
        settings=settings,
    )


async def run_synthetic_probe(
    *,
    settings: Settings | None = None,
    credential_store: CredentialReader | None = None,
    adapter_factory: AdapterFactory | None = None,
) -> str:
    """Send the adapter's one hard-coded public test prompt after confirmation.

    This narrow probe is an explicit, user-authorized exception for synthetic
    content only. It does not alter the provider privacy profile or open normal
    chat/message egress. It never reads the DB, memories, persona file, images,
    Telegram state, or caller-supplied prompt text.
    """
    active_settings = settings or Settings()
    if active_settings.inference_provider != "google_gemini":
        raise GeminiProbeError(
            "Select INFERENCE_PROVIDER=google_gemini in .env before running this probe."
        )
    if active_settings.gemini_model != PROBE_MODEL_ID:
        raise GeminiProbeError(
            f"This probe is restricted to {PROBE_MODEL_ID}; "
            f"the configured model is {active_settings.gemini_model!r}."
        )

    api_key = _load_api_key(active_settings, credential_store)
    adapter = (adapter_factory or _create_adapter)(api_key, active_settings)
    try:
        reply = await adapter.generate_synthetic_probe()
        if not reply:
            raise GeminiProbeError("Gemini returned an empty response.")
        if PROBE_MARKER not in reply:
            raise GeminiProbeError(
                "Gemini responded, but the expected synthetic test marker was missing. "
                "The response was not saved."
            )
        return reply
    finally:
        await adapter.close()


def _safe_http_status(exc: Exception) -> int | None:
    """Return only a valid HTTP status code; never expose provider error bodies."""
    for attribute in ("status_code", "code"):
        code = getattr(exc, attribute, None)
        if type(code) is int and 100 <= code <= 599:
            return code
    return None


def _safe_failure_hint(status_code: int | None) -> str:
    """Give category-level guidance without printing request or response content."""
    if status_code is None:
        return "No HTTP status code was exposed. Check the sanitized provider dashboard details."
    if 500 <= status_code <= 599:
        return (
            "Google returned a server-side error. This can be transient; "
            "do not change the API key, model, or privacy settings "
            "based on this result alone."
        )
    if status_code == 429:
        return (
            "Google returned a rate-limit/quota response. Check the "
            "selected AI Studio project's usage and limits."
        )
    if status_code in {401, 403}:
        return (
            "Google rejected authentication or project permission. "
            "Check the key's project and API restrictions."
        )
    if 400 <= status_code <= 499:
        return (
            "Google rejected the request. Check model availability "
            "and request compatibility before retrying."
        )
    return (
        "Check the provider dashboard before deciding whether "
        "another synthetic attempt is appropriate."
    )


def main() -> int:
    settings = Settings()
    print("Yue — Gemini synthetic-only connectivity test")
    print(f"Configured provider: {settings.inference_provider}")
    print(f"Configured model: {settings.gemini_model}")
    print()
    print("This sends one fixed, artificial prompt to Google Gemini Developer API.")
    print("Google's free tier may use submitted prompts and responses to improve its products;")
    print("human reviewers may process content. Do not use this command for real conversations.")
    print()
    print("The probe does NOT read or send:")
    print("  - Yue's SQLite database, messages, or saved memories")
    print("  - personality.md or owner/guest identity details")
    print("  - images, local files, Telegram chats, or group messages")
    print("The normal Gemini privacy gate remains unchanged and closed.")
    print("One SDK attempt is configured; automatic retries are disabled.")
    print()
    try:
        confirmation = input(f'Type exactly "{CONFIRMATION_TEXT}" to continue: ').strip()
    except EOFError:
        print("Cancelled. No request was sent.")
        return 0
    if confirmation != CONFIRMATION_TEXT:
        print("Cancelled. No request was sent.")
        return 0

    try:
        reply = asyncio.run(run_synthetic_probe(settings=settings))
    except Exception as exc:  # CLI boundary: keep secrets and request data out of diagnostics.
        status_code = _safe_http_status(exc)
        label = type(exc).__name__
        if status_code is not None:
            label += f", HTTP {status_code}"
        print(
            f"Gemini synthetic probe failed ({label}). No response was saved.",
            file=sys.stderr,
        )
        print(_safe_failure_hint(status_code), file=sys.stderr)
        return 1

    print("\nGemini synthetic probe succeeded.")
    print(f"Model: {PROBE_MODEL_ID}")
    print("Response (displayed only; not saved to Yue's database):")
    print(reply)
    print("\nNormal conversation and Telegram egress remain subject to their existing gates.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
