"""Retry failure classification and exponential backoff with bounded symmetric jitter."""

import random

from voiceguard.domain import FailureKind
from voiceguard.policy.errors import PermanentEvaluationError, TransientEvaluationError

_TRANSIENT_OS_ERRORS = (
    TimeoutError,
    ConnectionError,
    BrokenPipeError,
    ConnectionResetError,
    ConnectionRefusedError,
    ConnectionAbortedError,
)

_PERMANENT_ERRORS = (
    PermanentEvaluationError,
    ValueError,
    KeyError,
    TypeError,
    PermissionError,
    FileNotFoundError,
    NotADirectoryError,
    IsADirectoryError,
)


def classify_evaluation_failure(exc: BaseException) -> FailureKind:
    """Classify a policy evaluation exception as TRANSIENT or PERMANENT.

    Narrow OSError handling: only explicit network/timeout OSError subclasses are
    treated as TRANSIENT; filesystem/permission OSErrors are classified PERMANENT.
    Unclassified non-OSError exceptions default to TRANSIENT (bounded by
    `max_event_retries`, after which the event transitions to DEAD_LETTER).
    """
    if isinstance(exc, _PERMANENT_ERRORS):
        return FailureKind.PERMANENT
    if isinstance(exc, TransientEvaluationError) or isinstance(exc, _TRANSIENT_OS_ERRORS):
        return FailureKind.TRANSIENT
    if isinstance(exc, OSError):
        return FailureKind.PERMANENT
    return FailureKind.TRANSIENT


def compute_retry_delay_seconds(
    attempt_number: int,
    *,
    base_delay_seconds: float,
    max_delay_seconds: float,
    jitter_ratio: float,
    rng: random.Random | None = None,
) -> float:
    """Compute exponential backoff delay with bounded symmetric jitter.

    `attempt_number` is 1-indexed (1 for the first scheduled retry after initial failure).
    Jitter applies a symmetric multiplier in `[1 - jitter_ratio, 1 + jitter_ratio]`
    around the capped exponential delay, clamped to `[0.1, max_delay_seconds]`.
    """
    if max_delay_seconds < base_delay_seconds:
        raise ValueError("max_delay_seconds must be >= base_delay_seconds")
    if not (0.0 <= jitter_ratio <= 0.5):
        raise ValueError("jitter_ratio must be in [0.0, 0.5]")

    step = max(1, attempt_number)
    raw_delay = min(max_delay_seconds, base_delay_seconds * (2 ** (step - 1)))
    if jitter_ratio == 0.0:
        return round(max(0.1, min(max_delay_seconds, raw_delay)), 6)

    generator = rng if rng is not None else random
    factor = 1.0 + generator.uniform(-jitter_ratio, jitter_ratio)
    jittered = raw_delay * factor
    return round(max(0.1, min(max_delay_seconds, jittered)), 6)
