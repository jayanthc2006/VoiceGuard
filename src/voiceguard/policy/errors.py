"""Typed policy evaluation errors for explicit transient vs. permanent classification."""


class TransientEvaluationError(Exception):
    """Raised when policy evaluation fails due to a retryable transient condition."""


class PermanentEvaluationError(Exception):
    """Raised when policy evaluation fails due to a non-retryable permanent condition."""
