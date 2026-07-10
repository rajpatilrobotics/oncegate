"""PostgreSQL persistence model for operations and immutable attempts."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative metadata shared by the runtime and Alembic."""


class Operation(Base):
    """One stable business operation addressed by scope and idempotency key."""

    __tablename__ = "operations"
    __table_args__ = (
        UniqueConstraint(
            "scope",
            "idempotency_key",
            name="uq_operations_scope_idempotency_key",
        ),
        CheckConstraint(
            "char_length(id) BETWEEN 4 AND 64 AND id ~ '^op_[A-Za-z0-9_-]+$'",
            name="ck_operations_id_format",
        ),
        CheckConstraint("char_length(scope) BETWEEN 3 AND 100", name="ck_operations_scope_length"),
        CheckConstraint(
            "char_length(idempotency_key) BETWEEN 3 AND 200",
            name="ck_operations_idempotency_key_length",
        ),
        CheckConstraint(
            "char_length(action) BETWEEN 1 AND 100",
            name="ck_operations_action_length",
        ),
        CheckConstraint(
            "jsonb_typeof(intent_json) = 'object'",
            name="ck_operations_intent_is_object",
        ),
        CheckConstraint(
            "fingerprint ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_operations_fingerprint_format",
        ),
        CheckConstraint(
            "state IN ('CLAIMED', 'RELEASED', 'SUCCEEDED', 'AMBIGUOUS')",
            name="ck_operations_state_values",
        ),
        CheckConstraint("current_attempt >= 1", name="ck_operations_current_attempt_positive"),
        CheckConstraint(
            "result_json IS NULL OR jsonb_typeof(result_json) = 'object'",
            name="ck_operations_result_is_object",
        ),
        CheckConstraint(
            "(state = 'SUCCEEDED' AND result_json IS NOT NULL AND completed_at IS NOT NULL) "
            "OR (state <> 'SUCCEEDED' AND result_json IS NULL AND completed_at IS NULL)",
            name="ck_operations_success_result_consistency",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope: Mapped[str] = mapped_column(String(100), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    intent_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB(none_as_null=True),
        nullable=False,
    )
    fingerprint: Mapped[str] = mapped_column(String(71), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    current_attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.clock_timestamp(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.clock_timestamp(),
        onupdate=func.clock_timestamp(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    attempts: Mapped[list["Attempt"]] = relationship(
        back_populates="operation",
        lazy="raise",
        passive_deletes=True,
    )


class Attempt(Base):
    """One execution permission and its immutable eventual resolution."""

    __tablename__ = "attempts"
    __table_args__ = (
        CheckConstraint("attempt_number >= 1", name="ck_attempts_number_positive"),
        CheckConstraint(
            "owner_id IS NULL OR char_length(owner_id) <= 100",
            name="ck_attempts_owner_id_length",
        ),
        CheckConstraint("octet_length(token_hash) = 32", name="ck_attempts_token_hash_length"),
        CheckConstraint(
            "status IN ('ACTIVE', 'EXPIRED', 'RESOLVED')",
            name="ck_attempts_status_values",
        ),
        CheckConstraint(
            "resolution_outcome IS NULL "
            "OR resolution_outcome IN ('SUCCEEDED', 'NOT_EXECUTED', 'UNKNOWN')",
            name="ck_attempts_resolution_outcome_values",
        ),
        CheckConstraint(
            "resolution_json IS NULL OR jsonb_typeof(resolution_json) = 'object'",
            name="ck_attempts_resolution_is_object",
        ),
        CheckConstraint(
            "resolution_fingerprint IS NULL OR resolution_fingerprint ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_attempts_resolution_fingerprint_format",
        ),
        CheckConstraint(
            "(status = 'RESOLVED' "
            "AND resolution_outcome IS NOT NULL "
            "AND resolution_json IS NOT NULL "
            "AND resolution_fingerprint IS NOT NULL "
            "AND resolved_at IS NOT NULL) "
            "OR (status IN ('ACTIVE', 'EXPIRED') "
            "AND resolution_outcome IS NULL "
            "AND resolution_json IS NULL "
            "AND resolution_fingerprint IS NULL "
            "AND resolved_at IS NULL)",
            name="ck_attempts_resolution_consistency",
        ),
        Index("uq_attempts_token_hash", "token_hash", unique=True),
        Index(
            "uq_attempts_one_active_per_operation",
            "operation_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    operation_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("operations.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False)
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolution_outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    resolution_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True),
        nullable=True,
    )
    resolution_fingerprint: Mapped[str | None] = mapped_column(String(71), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.clock_timestamp(),
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    operation: Mapped[Operation] = relationship(back_populates="attempts", lazy="raise")
