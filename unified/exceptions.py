"""Unified-system exception hierarchy."""

from __future__ import annotations

__all__ = [
    "ClarificationNeeded",
    "IngestionError",
    "RequestError",
    "UnifiedError",
]


class UnifiedError(RuntimeError):
    """Base exception for unified-system failures."""


class IngestionError(UnifiedError):
    """Raised when an uploaded video cannot be validated/stored."""


class RequestError(UnifiedError):
    """Raised when a user request cannot be executed."""


class ClarificationNeeded(UnifiedError):
    """Raised (as a response, not a crash) when a request is ambiguous.

    Carries no partial execution: callers present ``question`` to the
    user and re-issue with the clarified parameters.
    """

    def __init__(self, question: str) -> None:
        super().__init__(question)
        self.question = question
