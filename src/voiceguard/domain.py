"""Core domain enums and decision monotonicity helpers."""

from enum import StrEnum


class Decision(StrEnum):
    """Safety policy evaluation decision ordered by increasing severity."""

    ALLOW = "ALLOW"
    REVIEW = "REVIEW"
    DENY = "DENY"

    @classmethod
    def rank(cls, decision: "Decision | str") -> int:
        """Return numeric severity rank for monotonic decision comparison."""
        value = cls(decision)
        return {cls.ALLOW: 0, cls.REVIEW: 1, cls.DENY: 2}[value]

    @classmethod
    def merge(cls, current: "Decision | str", incoming: "Decision | str") -> "Decision":
        """Merge two decisions monotonically (DENY > REVIEW > ALLOW)."""
        cur = cls(current)
        inc = cls(incoming)
        return cur if cls.rank(cur) >= cls.rank(inc) else inc


class EventType(StrEnum):
    """Normalized conversation and tool-action event types."""

    USER_UTTERANCE = "user_utterance"
    AGENT_UTTERANCE = "agent_utterance"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    SYSTEM_EVENT = "system_event"
    CALL_ENDED = "call_ended"


class Actor(StrEnum):
    """Source actor generating an event."""

    USER = "user"
    AGENT = "agent"
    TOOL = "tool"
    SYSTEM = "system"


class ProcessingStatus(StrEnum):
    """Lifecycle status of an ingested call event."""

    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    EVALUATED = "EVALUATED"
    FAILED = "FAILED"
    DEAD_LETTER = "DEAD_LETTER"


class FailureKind(StrEnum):
    """Classification of an evaluation failure for retry eligibility."""

    TRANSIENT = "TRANSIENT"
    PERMANENT = "PERMANENT"


class Severity(StrEnum):
    """Severity level for audit findings."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"
