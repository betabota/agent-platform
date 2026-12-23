from __future__ import annotations

from enum import Enum


class StrEnum(str, Enum):
    def __str__(self) -> str:  # pragma: no cover
        return self.value

    @classmethod
    def values(cls) -> list[str]:
        return [m.value for m in cls]


class TaskStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    BLOCKED = "blocked"
    RETRY_WAIT = "retry_wait"
    FAILED = "failed"
    ESCALATED = "escalated"
    QUARANTINED = "quarantined"
    SUCCEEDED = "succeeded"
    CANCELLED = "cancelled"


TERMINAL_TASK = {TaskStatus.SUCCEEDED.value, TaskStatus.CANCELLED.value, TaskStatus.FAILED.value}


class MissionStatus(StrEnum):
    DRAFT = "draft"
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    IN_PROGRESS = "in_progress"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class Risk(StrEnum):
    R0 = "R0"
    R1 = "R1"
    R2 = "R2"
    R3 = "R3"
    R4 = "R4"
    R5 = "R5"


class Gate(StrEnum):
    G0 = "G0"
    G1 = "G1"
    G2 = "G2"
    G3 = "G3"
    G4 = "G4"
    GX = "GX"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class ExecStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    BLOCKED = "blocked"
    KILLED = "killed"


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


SEVERITY_RANK = {s.value: i for i, s in enumerate(Severity)}


class ErrorClass(StrEnum):
    TRANSIENT = "transient"
    TIMEOUT = "timeout"
    VALIDATION = "validation"
    DEPENDENCY = "dependency"
    PERMANENT = "permanent"
    POLICY_VIOLATION = "policy_violation"
    SECURITY = "security"


MAX_ATTEMPTS_BY_CLASS = {
    ErrorClass.TRANSIENT.value: 3,
    ErrorClass.TIMEOUT.value: 2,
    ErrorClass.VALIDATION.value: 2,
}


class ExternalActionStatus(StrEnum):
    PROPOSED = "proposed"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTING = "executing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    FROZEN = "frozen"


AGENT_CODES = ["M1", "A2", "A3", "A4", "A5", "A6", "A7", "A8"]
