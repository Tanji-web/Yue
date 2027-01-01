from __future__ import annotations

import math
import random


def response_delay_seconds(
    user_message: str,
    assistant_reply: str,
    *,
    minimum: float = 0.4,
    maximum: float = 3.0,
    jitter: float | None = None,
) -> float:
    """Estimate a small, bounded presentation pause for a natural reply rhythm.

    This is not an availability simulator: it never invents human activity or
    delays replies by minutes/hours. Existing model generation time counts
    toward the target latency in the caller.
    """
    if not math.isfinite(minimum) or not math.isfinite(maximum):
        raise ValueError("Response pacing bounds must be finite")
    if minimum < 0 or maximum < minimum:
        raise ValueError("Response pacing requires 0 <= minimum <= maximum")

    if jitter is None:
        jitter = random.uniform(0.0, 0.35)
    if not math.isfinite(jitter) or jitter < 0:
        raise ValueError("Response pacing jitter must be a finite non-negative value")

    input_weight = min(len(user_message.strip()) / 600.0, 1.0) * 0.4
    reply_weight = min(len(assistant_reply.strip()) / 800.0, 1.0) * 1.2
    target = minimum + input_weight + reply_weight + jitter
    return min(maximum, max(minimum, target))
