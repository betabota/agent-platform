from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .enums import (
    ApprovalStatus,
    ExecStatus,
    ExternalActionStatus,
    Gate,
    MissionStatus,
    Risk,
    Severity,
    TaskStatus,
)
from .util import utcnow

JsonType = JSON().with_variant(JSONB(), "postgresql")
TS = DateTime(timezone=True)


def _in(col: str, values: list[str], nullable: bool = False) -> CheckConstraint:
    vals = ",".join(f"'{v}'" for v in values)
    cond = f"{col} IN ({vals})"
    if nullable:
        cond = f"({col} IS NULL OR {cond})"
    return CheckConstraint(cond, name=f"ck_{col}_enum")


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class Agent(Base):
    __tablename__ = "agents"
    __table_args__ = (CheckConstraint("code LIKE 'M1' OR code LIKE 'A%'", name="ck_agent_code"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    code: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    capabilities: Mapped[list] = mapped_column(JsonType, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    definition: Mapped[dict] = mapped_column(JsonType, default=dict, nullable=False)
    llm_config: Mapped[dict] = mapped_column(JsonType, default=dict, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    suspended_by: Mapped[str | None] = mapped_column(String(32))
    suspended_at: Mapped[datetime | None] = mapped_column(TS)
    suspended_until: Mapped[datetime | None] = mapped_column(TS)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow, nullable=False)


class AgentPolicy(Base):
    __tablename__ = "agent_policies"
    __table_args__ = (UniqueConstraint("agent_code", "version"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    agent_code: Mapped[str] = mapped_column(ForeignKey("agents.code"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    policy: Mapped[dict] = mapped_column(JsonType, nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    approved_by: Mapped[str] = mapped_column(String(64), nullable=False)
    approval_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class Integration(Base):
    __tablename__ = "integrations"

    id: Mapped[uuid.UUID] = _uuid_pk()
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)  # implementation class key
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    actions: Mapped[list] = mapped_column(JsonType, nullable=False)
    config: Mapped[dict] = mapped_column(JsonType, default=dict, nullable=False)
    egress_domains: Mapped[list] = mapped_column(JsonType, default=list, nullable=False)
    secret_ref: Mapped[str | None] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class Mission(Base):
    __tablename__ = "missions"
    __table_args__ = (_in("status", MissionStatus.values()),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    brief: Mapped[str] = mapped_column(Text, nullable=False)
    spec: Mapped[dict] = mapped_column(JsonType, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default=MissionStatus.DRAFT.value, nullable=False)
    stage: Mapped[str] = mapped_column(String(32), default="planning", nullable=False)
    plan_artifact: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    external_read_scope: Mapped[dict] = mapped_column(JsonType, default=dict, nullable=False)
    external_frozen: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    budget: Mapped[dict] = mapped_column(JsonType, default=dict, nullable=False)
    usage: Mapped[dict] = mapped_column(JsonType, default=dict, nullable=False)
    data_classification: Mapped[str] = mapped_column(String(16), default="interne", nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(TS)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        _in("status", TaskStatus.values()),
        _in("priority", ["low", "normal", "high", "critical"]),
        Index("tasks_queue_idx", "assigned_agent", "status", "next_attempt_at"),
        Index("tasks_mission_idx", "mission_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    mission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("missions.id"), nullable=False)
    parent_task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id"))
    assigned_agent: Mapped[str] = mapped_column(ForeignKey("agents.code"), nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    step_key: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default=TaskStatus.PENDING.value, nullable=False)
    priority: Mapped[str] = mapped_column(String(16), default="normal", nullable=False)
    payload: Mapped[dict] = mapped_column(JsonType, nullable=False)
    result: Mapped[dict | None] = mapped_column(JsonType)
    error: Mapped[dict | None] = mapped_column(JsonType)
    depends_on: Mapped[list] = mapped_column(JsonType, default=list, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    rework_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(300), unique=True)
    approval_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    external_action_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    lease_until: Mapped[datetime | None] = mapped_column(TS)
    next_attempt_at: Mapped[datetime | None] = mapped_column(TS)
    timeout_s: Mapped[int] = mapped_column(Integer, default=1800, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(TS)
    finished_at: Mapped[datetime | None] = mapped_column(TS)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow, nullable=False)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        _in("trust", ["internal", "external_untrusted"]),
        _in("policy_decision", ["allowed", "blocked"]),
        Index("messages_task_idx", "task_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    mission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("missions.id"), nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id"))
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    from_actor: Mapped[str] = mapped_column(String(32), nullable=False)
    to_actor: Mapped[str] = mapped_column(String(32), nullable=False)
    trust: Mapped[str] = mapped_column(String(32), nullable=False)
    envelope: Mapped[dict] = mapped_column(JsonType, nullable=False)
    policy_decision: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("mission_id", "name", "version"),
        _in("trust", ["internal", "external_untrusted"]),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    mission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("missions.id"), nullable=False)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    produced_by: Mapped[str] = mapped_column(ForeignKey("agents.code"), nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    uri: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), default="text/markdown", nullable=False)
    trust: Mapped[str] = mapped_column(String(32), default="internal", nullable=False)
    quarantined: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    scanned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    metadata_: Mapped[dict] = mapped_column("metadata", JsonType, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (
        _in("gate", Gate.values()),
        _in("status", ApprovalStatus.values()),
        _in("risk", Risk.values(), nullable=True),
        CheckConstraint("(status = 'pending') = (decided_at IS NULL)", name="ck_approval_decided"),
        CheckConstraint(
            "status <> 'approved' OR risk IS NULL OR risk <> 'R4' OR second_confirmation_at IS NOT NULL",
            name="ck_approval_r4_confirm",
        ),
        CheckConstraint("risk IS NULL OR risk <> 'R5' OR status <> 'approved'", name="ck_approval_r5"),
        Index("approvals_status_idx", "status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    mission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("missions.id"))
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id"))
    gate: Mapped[str] = mapped_column(String(4), nullable=False)
    risk: Mapped[str | None] = mapped_column(String(4))
    requested_by: Mapped[str] = mapped_column(String(32), nullable=False)
    subject: Mapped[dict] = mapped_column(JsonType, nullable=False)
    subject_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_ids: Mapped[list] = mapped_column(JsonType, default=list, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default=ApprovalStatus.PENDING.value, nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String(64))
    decision_comment: Mapped[str | None] = mapped_column(Text)
    first_approved_at: Mapped[datetime | None] = mapped_column(TS)
    second_confirmation_at: Mapped[datetime | None] = mapped_column(TS)
    token_hash: Mapped[str | None] = mapped_column(String(64))
    token_expires_at: Mapped[datetime | None] = mapped_column(TS)
    token_used_at: Mapped[datetime | None] = mapped_column(TS)
    requested_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(TS)
    expires_at: Mapped[datetime | None] = mapped_column(TS)


class ExternalAction(Base):
    __tablename__ = "external_actions"
    __table_args__ = (
        _in("risk", ["R3", "R4"]),
        _in("status", ExternalActionStatus.values()),
        CheckConstraint(
            "status NOT IN ('executing','succeeded') OR approval_id IS NOT NULL", name="ck_ext_needs_approval"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    mission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("missions.id"), nullable=False)
    integration: Mapped[str] = mapped_column(ForeignKey("integrations.code"), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    risk: Mapped[str] = mapped_column(String(4), nullable=False)
    request: Mapped[dict] = mapped_column(JsonType, nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    approval_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("approvals.id"))
    status: Mapped[str] = mapped_column(String(32), default=ExternalActionStatus.PROPOSED.value, nullable=False)
    receipt: Mapped[dict | None] = mapped_column(JsonType)
    error: Mapped[dict | None] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    executed_at: Mapped[datetime | None] = mapped_column(TS)


class Execution(Base):
    __tablename__ = "executions"
    __table_args__ = (
        _in("status", ExecStatus.values()),
        _in("risk", Risk.values()),
        Index("executions_task_idx", "task_id", "attempt"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id"), nullable=False)
    agent: Mapped[str] = mapped_column(ForeignKey("agents.code"), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    tool: Mapped[str | None] = mapped_column(String(64))
    risk: Mapped[str] = mapped_column(String(4), nullable=False)
    external_action_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("external_actions.id"))
    input_digest: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default=ExecStatus.RUNNING.value, nullable=False)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    output: Mapped[str | None] = mapped_column(Text)
    metrics: Mapped[dict] = mapped_column(JsonType, default=dict, nullable=False)
    started_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(TS)


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        _in("severity", Severity.values()),
        _in("status", ["open", "contained", "resolved", "false_positive"]),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    mission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("missions.id"))
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="open", nullable=False)
    containment: Mapped[list] = mapped_column(JsonType, default=list, nullable=False)
    timeline: Mapped[list] = mapped_column(JsonType, default=list, nullable=False)
    report_artifact: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artifacts.id"))
    opened_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(TS)


class SecurityEvent(Base):
    __tablename__ = "security_events"
    __table_args__ = (
        _in("severity", Severity.values()),
        Index("security_events_sev_idx", "severity", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    detected_by: Mapped[str] = mapped_column(String(32), nullable=False)
    rule: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    mission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("missions.id"))
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id"))
    agent: Mapped[str | None] = mapped_column(ForeignKey("agents.code"))
    evidence: Mapped[dict] = mapped_column(JsonType, nullable=False)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("incidents.id"))
    handled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class Containment(Base):
    __tablename__ = "containments"
    __table_args__ = (
        _in("measure", [
            "quarantine_task", "quarantine_artifact", "suspend_agent", "revoke_token",
            "block_domain", "freeze_external_actions", "pause_mission", "kill_switch",
        ]),
        _in("severity", Severity.values()),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("incidents.id"))
    measure: Mapped[str] = mapped_column(String(32), nullable=False)
    target: Mapped[str] = mapped_column(String(300), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    applied_by: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    lifted_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    lifted_at: Mapped[datetime | None] = mapped_column(TS)


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        _in("actor_type", ["agent", "owner", "system"]),
        Index("audit_entity_idx", "entity_type", "entity_id"),
        Index("audit_mission_idx", "mission_id", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    mission_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    before: Mapped[Any] = mapped_column(JsonType)
    after: Mapped[Any] = mapped_column(JsonType)
    prev_hash: Mapped[str | None] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), nullable=False)


class ProjectContext(Base):
    __tablename__ = "project_context"
    __table_args__ = (
        _in("scope", ["global", "mission"]),
        CheckConstraint("(scope = 'mission') = (mission_id IS NOT NULL)", name="ck_ctx_scope"),
        UniqueConstraint("scope", "mission_id", "key", "version"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    mission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("missions.id"))
    key: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    value: Mapped[Any] = mapped_column(JsonType, nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, nullable=False)


class PlatformState(Base):
    """Singleton flags (kill switch)."""

    __tablename__ = "platform_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JsonType, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow, nullable=False)
