from __future__ import annotations


class PlatformError(Exception):
    status_code = 400

    def __init__(self, message: str, code: str = "error", **details):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details


class NotFound(PlatformError):
    status_code = 404


class Conflict(PlatformError):
    status_code = 409


class PolicyViolation(PlatformError):
    status_code = 403


class ApprovalError(PlatformError):
    status_code = 403


class AgentError(Exception):
    """Raised by agents; carries the error class of §12."""

    def __init__(self, error_class: str, code: str, message: str, retryable: bool | None = None):
        super().__init__(message)
        self.error_class = error_class
        self.code = code
        self.message = message
        self.retryable = retryable


class NeedsInput(Exception):
    def __init__(self, question: str):
        super().__init__(question)
        self.question = question
