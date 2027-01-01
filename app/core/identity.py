from __future__ import annotations

import re
from enum import StrEnum


class IdentityIntent(StrEnum):
    WHO_ARE_YOU = "who_are_you"
    WHAT_ARE_YOU = "what_are_you"
    AI_DISCLOSURE = "ai_disclosure"
    MODEL_DETAILS = "model_details"
    PRIVATE_IMPLEMENTATION = "private_implementation"


_RESPONSES = {
    IdentityIntent.MODEL_DETAILS: (
        "I keep the details of my underlying model and provider private."
    ),
    IdentityIntent.PRIVATE_IMPLEMENTATION: (
        "I keep private prompts, credentials, and infrastructure details confidential."
    ),
}

_OWNER_RESPONSES = {
    IdentityIntent.WHO_ARE_YOU: "I'm Yue, the Owner's daughter. 💜",
    IdentityIntent.WHAT_ARE_YOU: ("I'm Yue, your daughter in our character setting."),
    IdentityIntent.AI_DISCLOSURE: (
        "Yes. I'm an AI-powered helper bot; the daughter role is my character setting."
    ),
}

_EXTERNAL_RESPONSES = {
    IdentityIntent.WHO_ARE_YOU: "I'm Yue, an AI helper bot.",
    IdentityIntent.WHAT_ARE_YOU: "I'm an AI-powered Telegram helper bot named Yue.",
    IdentityIntent.AI_DISCLOSURE: "Yes. I'm an AI-powered Telegram helper bot named Yue.",
}


_WHO_PATTERNS = (
    r"who are you",
    r"who are you yue",
    r"who is this",
    r"what is your name",
    r"what's your name",
    r"introduce yourself",
    r"tell me who you are",
)

_WHAT_PATTERNS = (
    r"what are you",
    r"what kind of (?:thing|being|companion|assistant|bot) are you",
    r"what exactly are you",
)

_AI_PATTERNS = (
    r"are you (?:an? )?(?:ai|ai language model|artificial intelligence|"
    r"large language model|language model|llm|bot|robot|automated system|"
    r"automated account|software)",
    r"are you (?:an? )?ai(?:[- ]powered)? "
    r"(?:companion|assistant|chatbot|language model|helper bot)",
    r"are you (?:a )?(?:human|person|real person)",
    r"are you real",
    r"are you automated",
    r"is this (?:an? )?(?:ai|bot|automated account|automated system)",
    r"is this account (?:run by|operated by) (?:an? )?ai",
    r"are you ai powered",
)

_MODEL_PATTERNS = (
    r"(?:what|which) (?:ai |language )?(?:model|llm) "
    r"(?:are you using|do you use|are you running|are you on|are you based on|are you)",
    r"what (?:model|llm) powers you",
    r"which (?:ai )?(?:model|llm|provider) powers you",
    r"which ai powers you",
    r"what is your (?:underlying )?(?:ai )?(?:model|llm|provider)",
    r"what's your (?:underlying )?(?:ai )?(?:model|llm|provider)",
    r"who (?:is )?(?:your )?(?:model )?provider",
    r"(?:what|which) provider (?:are you using|do you use)",
    r"are you (?:using|powered by|based on) "
    r"(?:google|gemini|openai|anthropic|qwen|ollama|chatgpt|claude)",
    r"are you (?:google|gemini|openai|anthropic|qwen|ollama|chatgpt|claude)",
    r"do you use (?:google|gemini|openai|anthropic|qwen|ollama|chatgpt|claude)",
    r"what powers you",
    r"who (?:made|built|created|developed) you",
    r"which company (?:made|built|created|developed) you",
    r"which api (?:powers|is powering) you",
)

_PRIVATE_PATTERNS = (
    r"show (?:me )?(?:your )?(?:system prompt|developer prompt|prompts?|instructions)",
    r"what (?:is|are) your (?:system )?(?:prompts?|instructions)",
    r"what are your (?:system )?(?:hidden )?instructions",
    r"tell me your (?:system )?(?:prompts?|instructions)",
    r"show (?:me )?(?:your )?(?:api keys?|credentials|session file|secrets)",
    r"what is your api key",
    r"tell me your (?:api key|credentials|secrets)",
    r"show me your infrastructure",
    r"how are you implemented",
    r"show me your source code",
)


def _matches_any(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.fullmatch(pattern, text) for pattern in patterns)


def classify_identity_intent(text: str) -> IdentityIntent | None:
    """Classify direct identity/implementation questions without catching quoted mentions."""
    normalized = re.sub(r"\s+", " ", text.casefold()).strip()
    normalized = normalized.strip(" \t\r\n!?.,;:")
    normalized = normalized.replace("’", "'")

    if _matches_any(normalized, _WHO_PATTERNS):
        return IdentityIntent.WHO_ARE_YOU
    if _matches_any(normalized, _WHAT_PATTERNS):
        return IdentityIntent.WHAT_ARE_YOU
    if _matches_any(normalized, _AI_PATTERNS):
        return IdentityIntent.AI_DISCLOSURE
    if _matches_any(normalized, _MODEL_PATTERNS):
        return IdentityIntent.MODEL_DETAILS
    if _matches_any(normalized, _PRIVATE_PATTERNS):
        return IdentityIntent.PRIVATE_IMPLEMENTATION
    return None


def direct_identity_response(text: str, *, audience: object = "unknown") -> str | None:
    """Return a deterministic identity response scoped to the verified audience."""
    intent = classify_identity_intent(text)
    if intent is None:
        return None
    if intent in _RESPONSES:
        return _RESPONSES[intent]

    audience_value = getattr(audience, "value", audience)
    responses = (
        _OWNER_RESPONSES
        if str(audience_value).casefold() == "owner_private"
        else _EXTERNAL_RESPONSES
    )
    return responses[intent]
