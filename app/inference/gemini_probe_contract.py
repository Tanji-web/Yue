from __future__ import annotations

# This is the only payload the adapter's synthetic-only exception can transmit.
# Keep these values static: do not add caller-supplied text, history, files, or memory.
PROBE_MODEL_ID = "gemini-3.1-flash-lite"
PROBE_SYSTEM_INSTRUCTION = (
    "You are Yue, a friendly AI helper bot. Be clear, approachable, concise, and natural. "
    "Be truthful that you are an AI assistant. This is a synthetic test; do not claim access "
    "to memories, files, people, or conversations."
)
PROBE_PROMPT = (
    "This is a synthetic connectivity and response-style test. A student asks: "
    "'Why does the sky look blue?' Explain in two short sentences and end with this exact "
    "marker: YUE_GEMINI_SYNTHETIC_OK. No real user data is included."
)
PROBE_MARKER = "YUE_GEMINI_SYNTHETIC_OK"
CONFIRMATION_TEXT = "SEND ONE SYNTHETIC GEMINI REQUEST"
