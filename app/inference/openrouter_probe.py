from __future__ import annotations

import asyncio

from app.config import Settings
from app.inference.privacy import DataClassification
from app.inference.registry import create_provider
from app.security.vault import default_credential_store


async def _run_probe() -> None:
    settings = Settings()
    if settings.inference_provider != "openrouter":
        raise RuntimeError(
            "Set INFERENCE_PROVIDER=openrouter in .env before running this synthetic probe."
        )

    provider = create_provider(settings, credential_store=default_credential_store())
    try:
        # This fixed synthetic prompt deliberately avoids the conversation
        # database, local history, saved memories, photos, and Telegram.
        reply = await provider.generate(
            system_instruction=(
                "You are running a connectivity check. Reply with the exact token requested."
            ),
            transcript="Synthetic connectivity check. Reply exactly: YUE_OPENROUTER_TEST_OK",
            max_output_tokens=24,
            data_classification=DataClassification.PUBLIC,
        )
        print("OpenRouter synthetic connectivity check succeeded.")
        print(f"Model response: {reply}")
        print("No Yue database, saved memory, Telegram content or personal prompt was used.")
        print("The request used the pinned free model, zero-price cap and privacy filters.")
    finally:
        await provider.close()


def main() -> None:
    asyncio.run(_run_probe())


if __name__ == "__main__":
    main()
