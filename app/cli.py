from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib.util
import logging
import secrets
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from app.config import Settings
from app.core.pacing import response_delay_seconds
from app.core.persona import ConversationAudience
from app.core.schedule import QuietHours, proactive_message_allowed
from app.core.service import ConversationService
from app.database.connection import Database
from app.inference.image_input import (
    build_visual_memory_note,
    load_local_images,
    parse_image_command,
)
from app.inference.privacy import (
    DataClassification,
    evaluate_data_egress,
    evaluate_group_third_party_egress,
    evaluate_guest_dm_third_party_egress,
    format_privacy_status,
    provider_profile_from_settings,
)
from app.inference.registry import (
    DEFAULT_PROVIDER_REGISTRY,
    create_provider,
    load_provider_api_key,
    provider_descriptor,
    save_provider_api_key,
)
from app.security.migration import export_migration_bundle, import_migration_bundle
from app.security.vault import VaultError, default_credential_store, load_vault
from app.telegram.access_registry import TelegramAccessRepository
from app.telegram.credentials import (
    load_telegram_credentials,
    save_telegram_credentials,
    validate_telegram_credentials,
)
from app.telegram.mtproto import connect_account_only, resolve_session_file
from app.telegram.profile import update_telegram_profile
from app.telegram.runtime import (
    PRIMARY_OWNER_USER_ID_KEY,
    pair_owner_account,
    run_private_owner_listener,
)


def _provider_error_message(exc: Exception, fallback: str) -> str:
    """Return an explicitly sanitized provider message, never raw SDK exception text."""
    message = getattr(exc, "user_message", None)
    if isinstance(message, str) and message.strip():
        return message.strip()
    return fallback


def _database(settings: Settings) -> Database:
    return Database(settings.resolved_database_path(), load_vault())


def _provider_key_is_configured(settings: Settings, provider_id: str) -> bool:
    try:
        return bool(
            load_provider_api_key(
                provider_id,
                settings,
                credential_store=default_credential_store(),
            )
        )
    except Exception:
        return False


async def _init() -> None:
    settings = Settings()
    db = _database(settings)
    await db.initialize()
    print("Yue's local database is ready.")
    print(f"Database: {settings.resolved_database_path()}")
    print("Message and memory text is encrypted before it is written to SQLite.")
    print("The encryption key is stored in Yue's configured secure credential store.")
    print(f"Inference provider: {settings.inference_provider}")
    if settings.inference_provider == "mock":
        print("Mock mode makes no model calls and uses no network or API credits.")


async def _doctor() -> None:
    settings = Settings()
    try:
        db = _database(settings)
        await db.initialize()
        messages = await db.message_count()
        memories = await db.memory_count()
        vault_status = "available"
    except VaultError as exc:
        vault_status = f"unavailable ({exc})"
        messages = memories = 0
    descriptor = provider_descriptor(settings.inference_provider)
    key_status = (
        "not required"
        if not descriptor.requires_api_key
        else (
            "configured"
            if _provider_key_is_configured(settings, descriptor.provider_id)
            else "not configured"
        )
    )
    print("Yue local-first diagnostic")
    print(f"Python: {sys.version.split()[0]}")
    print(f"Platform: {sys.platform}")
    print(f"Database: {settings.resolved_database_path()}")
    print(f"Database encryption: {vault_status}")
    print(f"Inference provider: {descriptor.display_name}")
    print(f"Provider API key: {key_status}")
    print(f"Stored messages: {messages}")
    print(f"Active memories: {memories}")
    gate_status = "cleared" if settings.telegram_ai_policy_cleared else "CLOSED (expected)"
    print(f"Telegram AI policy gate: {gate_status}")


def _set_provider_api_key(provider_id: str) -> None:
    descriptor = provider_descriptor(provider_id)
    if not descriptor.requires_api_key:
        raise ValueError(f"{descriptor.display_name} does not use an API key")
    value = getpass.getpass(f"Paste the {descriptor.display_name} API key (input hidden): ").strip()
    if len(value) < 20:
        raise ValueError("That key looks too short; nothing was saved.")
    try:
        save_provider_api_key(
            provider_id,
            value,
            credential_store=default_credential_store(),
        )
    except Exception as exc:
        if isinstance(exc, ValueError):
            raise
        raise VaultError(
            "Could not save the key to Yue's configured secure credential store. "
            "On Windows, check Credential Manager; on Linux, use the systemd admin runner."
        ) from exc
    print(f"{descriptor.display_name} API key saved to Yue's secure credential store.")
    print("Saving a key does not enable provider data egress; Yue's privacy gate remains separate.")


def _provider_status() -> None:
    settings = Settings()
    selected = provider_descriptor(settings.inference_provider)
    key_status = (
        "not required"
        if not selected.requires_api_key
        else (
            "configured"
            if _provider_key_is_configured(settings, selected.provider_id)
            else "not configured"
        )
    )
    print("Yue inference provider status")
    print(f"Selected provider: {selected.display_name} ({selected.provider_id})")
    print(f"Data boundary: {selected.data_boundary}")
    print(f"Image support: {'yes' if selected.supports_images else 'no'}")
    print(f"API key: {key_status}")
    print(f"Description: {selected.description}")
    print()
    if selected.data_boundary == "local":
        print("External data egress: NONE")
        print("Local model execution: NONE (the mock provider is a deterministic test stub)")
        print("No API calls, network requests, or provider credentials are used.")
    else:
        print(
            format_privacy_status(
                settings,
                actual_provider_id=selected.provider_id,
                actual_provider_boundary=selected.data_boundary,
            )
        )
    group_provider = provider_descriptor(settings.telegram_group_provider)
    print()
    print(
        f"Configured Telegram group external provider: {group_provider.display_name} "
        f"({group_provider.provider_id})"
    )
    print(
        "Effective Telegram group inference: "
        + (
            f"{group_provider.display_name} (external)"
            if settings.telegram_group_ai_enabled
            else "local deterministic Mock (group AI disabled)"
        )
    )
    group_ai_state = "enabled" if settings.telegram_group_ai_enabled else "disabled"
    print(f"Telegram group AI switch: {group_ai_state}")
    print(
        "Telegram group-only third-party egress switch: "
        f"{'enabled' if settings.telegram_group_third_party_egress_enabled else 'disabled'}"
    )
    if group_provider.data_boundary == "external":
        group_decision = evaluate_group_third_party_egress(
            settings,
            actual_provider_id=group_provider.provider_id,
            actual_provider_boundary=group_provider.data_boundary,
            third_party_context_consent=True,
        )
        group_status = "AVAILABLE" if group_decision.allowed else "BLOCKED"
        print(
            "Group-only third-party egress (assuming exact-scope participant consent): "
            f"{group_status} — {group_decision.reason}"
        )
        print(
            "This group-only decision does not widen the global owner-private or guest-DM "
            "third-party allowlist."
        )
    guest_provider = provider_descriptor(settings.telegram_guest_dm_provider)
    print()
    print(
        f"Configured Telegram guest-DM external provider: {guest_provider.display_name} "
        f"({guest_provider.provider_id})"
    )
    print(
        "Effective Telegram guest-DM inference: "
        + (
            f"{guest_provider.display_name} (external)"
            if settings.telegram_guest_dm_ai_enabled
            else "local deterministic Mock (guest-DM AI disabled)"
        )
    )
    print(
        "Telegram guest-DM AI switch: "
        f"{'enabled' if settings.telegram_guest_dm_ai_enabled else 'disabled'}"
    )
    print(
        "Telegram guest-DM-only third-party egress switch: "
        f"{'enabled' if settings.telegram_guest_dm_third_party_egress_enabled else 'disabled'}"
    )
    guest_decision = evaluate_guest_dm_third_party_egress(
        settings,
        actual_provider_id=guest_provider.provider_id,
        actual_provider_boundary=guest_provider.data_boundary,
        third_party_context_consent=True,
    )
    guest_status = "AVAILABLE" if guest_decision.allowed else "BLOCKED"
    print(
        "Guest-DM-only third-party egress (assuming that guest's exact-scope consent): "
        f"{guest_status} — {guest_decision.reason}"
    )
    print(
        "This guest-DM-only decision does not widen the global owner-private or group "
        "third-party allowlist."
    )
    print("No automatic provider fallback is configured.")
    print("Change INFERENCE_PROVIDER in .env to select another registered provider.")


async def _chat() -> None:
    settings = Settings()
    db = _database(settings)
    await db.initialize()
    provider = create_provider(settings, credential_store=default_credential_store())
    provider_name = getattr(provider, "display_name", settings.inference_provider)
    service = ConversationService(settings=settings, database=db, inference=provider)

    print(f"\nYue is ready in local development chat ({provider_name}).")
    if settings.inference_provider == "google_gemini":
        descriptor = provider_descriptor(settings.inference_provider)
        decision = evaluate_data_egress(
            profile=provider_profile_from_settings(settings),
            actual_provider_id=descriptor.provider_id,
            actual_provider_boundary=descriptor.data_boundary,
            classification=DataClassification.PERSONAL,
        )
        if decision.allowed:
            print(
                "Privacy notice: owner-private messages, bounded recent chat history, relevant "
                "retrieved memories, and Yue's persona/system instructions may be sent to "
                "Google Gemini through the Paid-tier API project. Google states Paid Services "
                "content is not used to improve its products, but prompts/responses may be logged "
                "for a limited period for safety, abuse-prevention, and legal purposes, and may "
                "store that data in countries where Google or its agents operate. The published "
                "terms do not state an exact duration; this is not Zero Data Retention. Avoid "
                "sending secrets or highly sensitive information. Third-party and image "
                "egress remain disabled in the current profile.\n"
            )
    if settings.inference_provider == "mock":
        print("Mock mode: no LLM is running, no API calls are made, and no charges can occur.")
    print("Type :help for commands, :quit to leave.\n")
    try:
        while True:
            try:
                text = input("You: ").strip()
            except EOFError:
                print("\nLeaving Yue's local chat.")
                break
            if not text:
                continue
            command = text.split(maxsplit=1)[0].casefold()

            if command in {":quit", ":exit"}:
                print("Yue: See you later. 💜")
                break
            if command == ":help":
                print(
                    "Commands:\n"
                    "  :help                         Show this help\n"
                    "  :status                       Show local status\n"
                    "  :schedule                     Show quiet hours and reply pacing\n"
                    "  :remember [category] <text>   Save a durable memory\n"
                    "                                  Sensitive data requires confirmation\n"
                    "  :remember-sensitive <category> <text>  Confirm before saving\n"
                    "                                  sensitive memory\n"
                    "  :memories                     List saved memories\n"
                    "  :forget <id>                  Delete a memory from the active database\n"
                    "  :edit <id> <category> <text>  Correct an existing memory\n"
                    "  :image / :images              Analyze images only if provider supports it\n"
                    "  :reset                        Start a fresh conversation context\n"
                    "  Run 'uv run companion fresh-start' in PowerShell to erase all old history.\n"
                    "  :quit                         Exit"
                )
                continue
            if command == ":status":
                print(
                    f"Database: {settings.resolved_database_path()}\n"
                    f"Messages: {await db.message_count()} | Memories: {await db.memory_count()}\n"
                    f"Provider: {provider_name} ({settings.inference_provider})"
                )
                continue
            if command == ":schedule":
                quiet_hours = QuietHours(
                    timezone_name=settings.quiet_hours_timezone,
                    start=settings.quiet_hours_start,
                    end=settings.quiet_hours_end,
                    enabled=settings.quiet_hours_enabled,
                )
                quiet_now = quiet_hours.contains()
                proactive_now = proactive_message_allowed(
                    proactive_enabled=settings.proactive_enabled,
                    policy_cleared=settings.telegram_ai_policy_cleared,
                    quiet_hours=quiet_hours,
                )
                print(
                    f"Quiet hours: {settings.quiet_hours_start}–{settings.quiet_hours_end} "
                    f"({settings.quiet_hours_timezone}) — "
                    f"{'active now' if quiet_now else 'inactive now'}\n"
                    "Proactive messaging: "
                    f"{'enabled' if settings.proactive_enabled else 'disabled'}\n"
                    f"Can initiate a proactive message now: {'yes' if proactive_now else 'no'}\n"
                    "Replies to messages you send are not blocked by quiet hours.\n"
                    f"Natural reply pacing: "
                    f"{'enabled' if settings.response_pacing_enabled else 'disabled'} "
                    f"({settings.response_pacing_min_seconds:.1f}–"
                    f"{settings.response_pacing_max_seconds:.1f}s target)"
                )
                continue
            if command == ":remember":
                payload = text[len(":remember") :].strip()
                if not payload:
                    print("Usage: :remember [category] <memory text>")
                    continue
                category, content = _split_category(payload)
                if not content:
                    print("Usage: :remember [category] <memory text>")
                    continue
                try:
                    duplicate_id = await db.find_duplicate_memory(
                        category=category, content=content, sensitivity="normal"
                    )
                    if duplicate_id is not None:
                        print(
                            f"That memory already exists as #{duplicate_id}. "
                            f"Use :edit {duplicate_id} {category} <corrected memory text> "
                            "to update it without creating a duplicate."
                        )
                        continue
                    memory_id = await db.add_memory(category=category, content=content)
                except ValueError as exc:
                    print(f"Not saved: {exc}")
                    continue
                print(f"Saved memory #{memory_id} ({category}).")
                continue
            if command == ":remember-sensitive":
                payload = text[len(":remember-sensitive") :].strip()
                if not payload:
                    print("Usage: :remember-sensitive <category> <memory text>")
                    continue
                category, content = _split_category(payload)
                if not content:
                    print("Usage: :remember-sensitive <category> <memory text>")
                    continue
                confirm = input("This may contain sensitive personal information. Save it? [y/N] ")
                if confirm.strip().casefold() != "y":
                    print("Not saved.")
                    continue
                try:
                    duplicate_id = await db.find_duplicate_memory(
                        category=category, content=content, sensitivity="sensitive"
                    )
                    if duplicate_id is not None:
                        print(
                            f"That sensitive memory already exists as #{duplicate_id}. "
                            f"Use :edit {duplicate_id} {category} <corrected memory text> "
                            "to update it."
                        )
                        continue
                    memory_id = await db.add_memory(
                        category=category,
                        content=content,
                        sensitivity="sensitive",
                    )
                except ValueError as exc:
                    print(f"Not saved: {exc}")
                    continue
                print(f"Saved sensitive memory #{memory_id} ({category}).")
                print(
                    "Sensitive memories are kept local and excluded from external provider context."
                )
                continue
            if command == ":memories":
                memories = await db.list_memories(limit=100)
                if not memories:
                    print("No saved memories yet.")
                for item in memories:
                    scope = (
                        "local-only sensitive" if item["sensitivity"] == "sensitive" else "normal"
                    )
                    print(f"#{item['id']} [{item['category']} | {scope}] {item['content']}")
                continue
            if command == ":edit":
                parts = text.split(maxsplit=3)
                known_categories = {
                    "preference",
                    "fact",
                    "project",
                    "event",
                    "interest",
                    "relationship",
                    "note",
                    "visual",
                }
                if (
                    len(parts) != 4
                    or not parts[1].isdigit()
                    or parts[2].casefold() not in known_categories
                    or not parts[3].strip()
                ):
                    print("Usage: :edit <memory-id> <category> <corrected memory text>")
                    continue
                try:
                    updated = await db.update_memory(
                        int(parts[1]), category=parts[2], content=parts[3]
                    )
                except ValueError as exc:
                    print(f"Not updated: {exc}")
                    continue
                print("Memory corrected." if updated else "No memory with that ID.")
                continue
            if command == ":forget":
                parts = text.split(maxsplit=1)
                if len(parts) != 2 or not parts[1].isdigit():
                    print("Usage: :forget <memory-id>")
                    continue
                removed = await db.forget_memory(int(parts[1]))
                if removed:
                    print(
                        "Memory deleted from the active database. Copies in backups or "
                        "filesystem snapshots are not affected."
                    )
                else:
                    print("No memory with that ID.")
                continue
            if command in {":image", ":images"}:
                if not getattr(provider, "supports_images", False) or not callable(
                    getattr(provider, "generate_with_images", None)
                ):
                    print(
                        f"Image analysis is not supported by {provider_name}. "
                        "No image files were opened or sent to any provider.\n"
                    )
                    continue
                try:
                    image_command = parse_image_command(text)
                    images = load_local_images(image_command.paths)
                except (ValueError, OSError) as exc:
                    print(f"Image input error: {exc}\n")
                    continue

                print(
                    f"This will offer {len(images)} selected image(s) and your question to "
                    f"{provider_name}. Yue's provider privacy gate will decide whether any "
                    "data may leave this device. If the gate blocks the request, no image bytes "
                    "or question will be sent. Continue? [y/N]"
                )
                consent = input("> ").strip().casefold()
                if consent not in {"y", "yes"}:
                    print("Image analysis cancelled. No image was sent.\n")
                    continue
                try:
                    reply = await provider.generate_with_images(
                        system_instruction=service.personality_for(
                            ConversationAudience.OWNER_PRIVATE
                        ),
                        prompt=image_command.prompt,
                        images=images,
                        max_output_tokens=settings.gemini_max_output_tokens,
                    )
                except Exception as exc:
                    logging.getLogger(__name__).error(
                        "Image analysis failed (%s)", type(exc).__name__
                    )
                    message = _provider_error_message(
                        exc,
                        "I couldn't analyze those images just now. Please try again later.",
                    )
                    print(f"Yue: {message}\n")
                    continue

                print(f"Yue: {reply}\n")
                print(
                    "The original image bytes have not been saved by Yue's local database. "
                    "You may separately approve saving an encrypted text-only visual memory. "
                    "It may be included in future provider context only when the privacy gate "
                    "allows that data classification."
                )
                save_visual_memory = (
                    input("Save this visual memory locally? [y/N] ").strip().casefold()
                )
                if save_visual_memory in {"y", "yes"}:
                    try:
                        note = build_visual_memory_note(
                            paths=image_command.paths,
                            prompt=image_command.prompt,
                            analysis=reply,
                        )
                        memory_id = await db.add_memory(
                            category="visual",
                            content=note,
                            confidence=0.85,
                            sensitivity="normal",
                        )
                        print(
                            f"Saved encrypted visual memory #{memory_id}. "
                            f"Use :memories to inspect it or :forget {memory_id} to remove it.\n"
                        )
                    except Exception as exc:
                        logging.getLogger(__name__).error(
                            "Visual memory save failed (%s)", type(exc).__name__
                        )
                        print(
                            "The image analysis succeeded, but I couldn't save the visual "
                            "memory. The original images were not stored.\n"
                        )
                else:
                    print("Visual memory not saved; the image analysis was temporary.\n")
                continue
            if command == ":reset":
                session = await service.reset_context()
                print(
                    f"New conversation context started (session {session}). Saved memories remain."
                )
                continue
            if text.startswith(":"):
                print("Unknown command. Type :help.")
                continue

            try:
                turn_started = monotonic()
                reply = await service.respond(
                    text,
                    conversation_key="owner:local",
                    audience=ConversationAudience.OWNER_PRIVATE,
                )
                if settings.response_pacing_enabled:
                    target_delay = response_delay_seconds(
                        text,
                        reply,
                        minimum=settings.response_pacing_min_seconds,
                        maximum=settings.response_pacing_max_seconds,
                    )
                    remaining_delay = max(0.0, target_delay - (monotonic() - turn_started))
                    if remaining_delay:
                        await asyncio.sleep(remaining_delay)
                print(f"Yue: {reply}\n")
            except Exception as exc:
                logging.getLogger(__name__).error("Generation failed (%s)", type(exc).__name__)
                message = _provider_error_message(
                    exc,
                    "I couldn't complete that turn just now. Your message is saved locally.",
                )
                print(f"Yue: {message}\n")
    finally:
        await provider.close()


def _split_category(payload: str) -> tuple[str, str]:
    known = {
        "preference",
        "fact",
        "project",
        "event",
        "interest",
        "relationship",
        "note",
        "visual",
    }
    parts = payload.split(maxsplit=1)
    if len(parts) == 2 and parts[0].casefold() in known:
        return parts[0].casefold(), parts[1].strip()
    return "note", payload.strip()


async def _fresh_start() -> None:
    """Back up then erase all prior conversations and memories for the new profile."""
    settings = Settings()
    db = _database(settings)
    await db.initialize()
    database_path = settings.resolved_database_path()
    message_count = await db.message_count()
    active_memory_count = await db.memory_count()

    print("Yue character-history reset")
    print(f"Database: {database_path}")
    print(f"Messages to erase: {message_count}")
    print(f"Active memories to erase: {active_memory_count}")
    print("All memory records, including forgotten/superseded entries, will be deleted.")
    print("Old Telegram consent records and membership snapshots will also be deleted.")
    print("Chats must obtain fresh consent under the new role and privacy notice.")
    print("The .env file, credentials, Telegram session, and encryption key will be untouched.")
    print("A SQLite backup will be created before any deletion.")
    confirmation = input('Type "RESET YUE" to continue: ').strip()
    if confirmation != "RESET YUE":
        print("Cancelled. No database records were changed.")
        return

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup_dir = database_path.parent / "backups"
    backup_path = backup_dir / (
        f"{database_path.stem}.pre-fresh-start-{timestamp}{database_path.suffix}"
    )
    await db.backup(backup_path)
    (
        removed_messages,
        removed_memory_records,
        removed_consents,
        removed_members,
    ) = await db.clear_character_history()
    print("Fresh character history created.")
    print(f"Deleted messages: {removed_messages}")
    print(f"Deleted memory records: {removed_memory_records}")
    print(f"Invalidated old Telegram consent records: {removed_consents}")
    print(f"Deleted old Telegram membership snapshots: {removed_members}")
    print(f"Pre-reset SQLite backup (encrypted content fields): {backup_path}")
    print(
        "The backup still contains the old conversation and memory records. Message and "
        "memory content fields are encrypted, but the SQLite backup file itself is not "
        "encrypted as a whole. Delete it after verification if you do not want the old "
        "past retained anywhere in this project."
    )


def _backup(destination: Path) -> None:
    async def run() -> None:
        settings = Settings()
        db = _database(settings)
        await db.initialize()
        result = await db.backup(destination.expanduser().resolve())
        print(f"Encrypted-content database backup created: {result}")
        print(
            "Keep the OS credential-store encryption key safe; "
            "the backup needs it to decrypt content."
        )

    asyncio.run(run())


def _telegram_status() -> None:
    settings = Settings()
    store = default_credential_store()
    try:
        load_telegram_credentials(settings, store=store)
        credentials_status = "configured in the secure credential store"
    except ValueError:
        credentials_status = "not configured (run 'companion telegram configure')"
    except VaultError as exc:
        credentials_status = f"secure credential store unavailable ({exc})"

    session_file = resolve_session_file(settings)
    telethon_status = "installed" if importlib.util.find_spec("telethon") else "not installed"
    print("Yue Telegram connection status")
    print(f"Telethon: {telethon_status}")
    print(f"API credentials: {credentials_status}")
    print(f"Session file: {session_file}")
    print(f"Session file exists: {'yes' if session_file.exists() else 'no'}")
    paired_owner = (
        settings.telegram_owner_user_id
        if settings.telegram_owner_user_id is not None
        else store.get(PRIMARY_OWNER_USER_ID_KEY)
    )
    print(f"Paired owner account: {'configured' if paired_owner else 'not paired'}")
    print(
        "Telegram single-user permission flag: "
        f"{'enabled' if settings.telegram_ai_policy_cleared else 'disabled'}"
    )
    allowed_dm_count: int | None = None
    allowed_group_count: int | None = None
    try:
        owner_id = int(paired_owner) if paired_owner is not None else 0
        if owner_id <= 0:
            raise ValueError("paired owner is not configured")

        async def read_access_counts() -> tuple[int, int]:
            database = _database(settings)
            await database.initialize()
            registry = TelegramAccessRepository(database)
            snapshot = await registry.import_environment_once(
                owner_id=owner_id,
                allowed_dm_user_ids=settings.telegram_allowed_dm_user_ids,
                allowed_group_ids=settings.telegram_allowed_group_ids,
            )
            return len(snapshot.guest_user_ids), len(snapshot.group_ids)

        allowed_dm_count, allowed_group_count = asyncio.run(read_access_counts())
    except Exception as exc:
        # Do not claim .env is current after the one-time import: SQLite is authoritative.
        print(f"Access registry: unavailable ({type(exc).__name__}); counts not shown.")
    print(
        "Owner private chat: selected Gemini text with separate local-storage "
        "and external-AI consent."
    )
    print(
        "Selected guest DMs: "
        f"{allowed_dm_count if allowed_dm_count is not None else 'unknown'} allowlisted ID(s); "
        "individual local consent required; "
        "external-AI consent is required only when guest-DM AI is enabled."
    )
    print(
        "Guest-DM inference: "
        + (
            "Google Gemini Paid API (explicitly enabled; separate guest egress and consent gates)"
            if settings.telegram_guest_dm_ai_enabled
            else "local Mock (default; external guest-DM AI disabled)"
        )
    )
    print(
        "Selected groups: "
        f"{allowed_group_count if allowed_group_count is not None else 'unknown'} "
        "allowlisted ID(s); "
        "administrator approval and "
        "individual /yue-enable required."
    )
    print(
        "Group inference: "
        + (
            "Google Gemini Paid API (explicitly enabled; privacy-gated)"
            if settings.telegram_group_ai_enabled
            else "local Mock (default; external group AI disabled)"
        )
    )
    if settings.telegram_group_local_validation:
        print("Legacy local-validation flag: enabled (compatibility setting only).")
    print("Channels, media, history backfill, voice and proactive messages remain disabled.")


def _telegram_configure() -> None:
    print("Telegram MTProto application credentials")
    print("Get your own api_id and api_hash at https://my.telegram.org → API development tools.")
    api_id = input("API ID: ").strip()
    api_hash = getpass.getpass("API hash (hidden): ").strip()
    phone = input("Yue account phone number in international format (+countrycode...): ").strip()
    credentials = validate_telegram_credentials(api_id, api_hash, phone)
    save_telegram_credentials(credentials, store=default_credential_store())
    print("Telegram API ID, API hash and phone number saved to Yue's secure credential store.")
    print("No Telegram login has been attempted yet.")


async def _telegram_connect() -> None:
    settings = Settings()
    store = default_credential_store()
    credentials = load_telegram_credentials(settings, store=store)
    identity = await connect_account_only(
        settings=settings,
        credentials=credentials,
        store=store,
    )
    username = f"@{identity.username}" if identity.username else "(no public username)"
    print("Telegram account authentication succeeded.")
    print(f"Account: {identity.display_name} ({username})")
    print(f"Telegram user ID: {identity.user_id}")
    print(f"Protected session file: {resolve_session_file(settings)}")
    print("No dialogs, message history, contacts or group membership were read.")
    print("No messages were sent, and automated AI replies remain disabled.")


async def _telegram_pair_owner() -> None:
    settings = Settings()
    store = default_credential_store()
    pairing_code = secrets.token_urlsafe(24)
    print("Yue owner pairing")
    print("Open the private chat with Yue from your own Telegram account.")
    print("Send this one-time command within the next five minutes:")
    print(f"/pair {pairing_code}")
    print("The code is checked in memory and is not stored or logged.")
    await pair_owner_account(
        settings=settings,
        store=store,
        pairing_code=pairing_code,
    )
    print("Owner account paired successfully in Yue's secure credential store.")
    print(
        "Pairing establishes the owner identity. Selected guest DMs or groups require "
        "separate local allowlists and consent gates."
    )


async def _telegram_listen_private() -> None:
    settings = Settings()
    store = default_credential_store()
    print("Yue owner-first Telegram live-text pilot")
    print("The owner-private chat uses separate local-storage and external-AI consent.")
    print(
        "Selected guest DMs and owner-allowlisted groups require independent scope-specific gates."
    )
    print("No provider fallback. Media, voice, old history and proactive messages are disabled.")
    print(
        "Commands: /start, /privacy, /consent, /ai-privacy, /ai-consent, /ai-stop, "
        "/stop, /help, /about and /status."
    )
    await run_private_owner_listener(settings=settings, store=store)


async def _telegram_update_profile() -> None:
    settings = Settings()
    store = default_credential_store()
    print("Yue Telegram profile update")
    print("Display name: Yue | AI Helper")
    print("Bio: AI helper for questions and everyday tasks. Private text-only pilot.")
    print("The username, phone number, profile photo, session and chat history will not change.")
    confirmation = input('Type "UPDATE YUE TELEGRAM PROFILE" to continue: ').strip()
    if confirmation != "UPDATE YUE TELEGRAM PROFILE":
        print("Cancelled. The Telegram profile was not changed.")
        return
    result = await update_telegram_profile(settings=settings, store=store)
    username = f"@{result.username}" if result.username else "(no public username)"
    print("Telegram accepted the profile update.")
    print(f"Display name: {result.display_name}")
    print(f"Bio: {result.about}")
    print(f"Username unchanged: {username}")
    print("No dialogs, messages, contacts or groups were read.")


def _migration_export(destination: Path) -> None:
    settings = Settings()
    store = default_credential_store()
    database = Database(settings.resolved_database_path(), load_vault(store))
    session_file = resolve_session_file(settings)
    print("Yue migration export")
    print("Stop the Telegram listener before continuing; the MTProto session must be idle.")
    confirmation = input('Type "EXPORT YUE MIGRATION" to continue: ').strip()
    if confirmation != "EXPORT YUE MIGRATION":
        print("Cancelled. No migration bundle was created.")
        return
    with tempfile.TemporaryDirectory(prefix="yue-export-") as temporary_dir:
        database_backup = Path(temporary_dir) / "yue.sqlite3"
        asyncio.run(database.backup(database_backup))
        passphrase = getpass.getpass("Migration passphrase (minimum 16 characters): ")
        confirm = getpass.getpass("Confirm migration passphrase: ")
        if passphrase != confirm:
            raise ValueError("Migration passphrases did not match; no bundle was created")
        result = export_migration_bundle(
            database_backup=database_backup,
            session_file=session_file,
            store=store,
            destination=destination,
            passphrase=passphrase,
        )
    print(f"Encrypted migration bundle created: {result}")
    print(
        "The bundle contains the encrypted SQLite database, MTProto session and required "
        "credentials."
    )
    print(
        "Telegram local-storage and external-AI consent grants were cleared in the exported copy."
    )
    print(
        "Keep the passphrase separately. Delete the bundle after successful import "
        "and verification."
    )


def _migration_import(source: Path) -> None:
    settings = Settings()
    store = default_credential_store()
    passphrase = getpass.getpass("Migration passphrase: ")
    database_path, session_file = import_migration_bundle(
        source=source,
        database_path=settings.resolved_database_path(),
        session_file=resolve_session_file(settings),
        store=store,
        passphrase=passphrase,
    )
    print("Yue migration bundle imported successfully.")
    print(f"Database restored to: {database_path}")
    print(f"Telegram session restored to: {session_file}")
    print("No existing database or Telegram session was overwritten.")
    print(
        "Re-read /start and /ai-privacy and explicitly grant both consent permissions "
        "on the new host."
    )


def run() -> None:
    parser = argparse.ArgumentParser(
        prog="companion", description="Yue local-first Telegram helper bot"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("init", help="create the encrypted local database")
    subparsers.add_parser("doctor", help="check local configuration and storage")
    subparsers.add_parser(
        "set-api-key",
        help="legacy alias: securely store the Gemini API key",
    )
    subparsers.add_parser("chat", help="start Yue's local terminal chat")
    subparsers.add_parser(
        "fresh-start",
        help="back up, then erase all prior conversation history and memories",
    )

    provider_parser = subparsers.add_parser("provider", help="manage inference providers")
    provider_commands = provider_parser.add_subparsers(dest="provider_action")
    provider_commands.add_parser("status", help="show selected provider and privacy status")
    provider_key_parser = provider_commands.add_parser(
        "set-key", help="securely store an API key for a registered provider"
    )
    provider_key_parser.add_argument(
        "provider_id",
        choices=[
            item.provider_id
            for item in DEFAULT_PROVIDER_REGISTRY.descriptors()
            if item.requires_api_key
        ],
    )

    telegram_parser = subparsers.add_parser("telegram", help="manage Yue's MTProto connection")
    telegram_commands = telegram_parser.add_subparsers(dest="telegram_action")
    telegram_commands.add_parser("status", help="show Telegram connection and policy status")
    telegram_commands.add_parser("configure", help="securely save Telegram API credentials")
    telegram_commands.add_parser("connect", help="authenticate the account without reading chats")
    telegram_commands.add_parser(
        "pair-owner", help="pair one owner by a one-time code sent from their private account"
    )
    telegram_commands.add_parser(
        "listen-private",
        help="run the one-owner private text pilot with separately consented Gemini",
    )
    telegram_commands.add_parser(
        "update-profile", help="set Yue's Telegram display name and helper-bot bio"
    )
    migration_parser = subparsers.add_parser("migration", help="securely move Yue to another host")
    migration_commands = migration_parser.add_subparsers(dest="migration_action", required=True)
    migration_export_parser = migration_commands.add_parser(
        "export",
        help="encrypt database, Telegram session and credentials into a migration bundle",
    )
    migration_export_parser.add_argument("destination", type=Path)
    migration_import_parser = migration_commands.add_parser(
        "import", help="restore an encrypted migration bundle without overwriting existing data"
    )
    migration_import_parser.add_argument("source", type=Path)

    backup_parser = subparsers.add_parser("backup", help="create a SQLite backup")
    backup_parser.add_argument("destination", type=Path)
    args = parser.parse_args()

    try:
        if args.command == "init":
            asyncio.run(_init())
        elif args.command == "doctor":
            asyncio.run(_doctor())
        elif args.command == "set-api-key":
            _set_provider_api_key("google_gemini")
        elif args.command == "chat":
            asyncio.run(_chat())
        elif args.command == "fresh-start":
            asyncio.run(_fresh_start())
        elif args.command == "provider":
            action = args.provider_action or "status"
            if action == "status":
                _provider_status()
            elif action == "set-key":
                _set_provider_api_key(args.provider_id)
        elif args.command == "telegram":
            action = args.telegram_action or "status"
            if action == "status":
                _telegram_status()
            elif action == "configure":
                _telegram_configure()
            elif action == "connect":
                asyncio.run(_telegram_connect())
            elif action == "pair-owner":
                asyncio.run(_telegram_pair_owner())
            elif action == "listen-private":
                asyncio.run(_telegram_listen_private())
            elif action == "update-profile":
                asyncio.run(_telegram_update_profile())
        elif args.command == "migration":
            if args.migration_action == "export":
                _migration_export(args.destination)
            elif args.migration_action == "import":
                _migration_import(args.source)
        elif args.command == "backup":
            _backup(args.destination)
    except (ValueError, VaultError, OSError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    run()
