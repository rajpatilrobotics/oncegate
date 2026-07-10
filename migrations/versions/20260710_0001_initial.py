"""Create OnceGate operation and attempt tables.

Revision ID: 20260710_0001
Revises:
Create Date: 2026-07-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20260710_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "operations",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=100), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column(
            "intent_json",
            postgresql.JSONB(astext_type=sa.Text(), none_as_null=True),
            nullable=False,
        ),
        sa.Column("fingerprint", sa.String(length=71), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("current_attempt", sa.Integer(), nullable=False),
        sa.Column(
            "result_json",
            postgresql.JSONB(astext_type=sa.Text(), none_as_null=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "char_length(action) BETWEEN 1 AND 100",
            name="ck_operations_action_length",
        ),
        sa.CheckConstraint(
            "current_attempt >= 1",
            name="ck_operations_current_attempt_positive",
        ),
        sa.CheckConstraint(
            "fingerprint ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_operations_fingerprint_format",
        ),
        sa.CheckConstraint(
            "char_length(id) BETWEEN 4 AND 64 AND id ~ '^op_[A-Za-z0-9_-]+$'",
            name="ck_operations_id_format",
        ),
        sa.CheckConstraint(
            "char_length(idempotency_key) BETWEEN 3 AND 200",
            name="ck_operations_idempotency_key_length",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(intent_json) = 'object'",
            name="ck_operations_intent_is_object",
        ),
        sa.CheckConstraint(
            "result_json IS NULL OR jsonb_typeof(result_json) = 'object'",
            name="ck_operations_result_is_object",
        ),
        sa.CheckConstraint(
            "char_length(scope) BETWEEN 3 AND 100",
            name="ck_operations_scope_length",
        ),
        sa.CheckConstraint(
            "state IN ('CLAIMED', 'RELEASED', 'SUCCEEDED', 'AMBIGUOUS')",
            name="ck_operations_state_values",
        ),
        sa.CheckConstraint(
            "(state = 'SUCCEEDED' AND result_json IS NOT NULL AND completed_at IS NOT NULL) "
            "OR (state <> 'SUCCEEDED' AND result_json IS NULL AND completed_at IS NULL)",
            name="ck_operations_success_result_consistency",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "scope",
            "idempotency_key",
            name="uq_operations_scope_idempotency_key",
        ),
    )

    op.create_table(
        "attempts",
        sa.Column("operation_id", sa.String(length=64), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.String(length=100), nullable=True),
        sa.Column("token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolution_outcome", sa.String(length=16), nullable=True),
        sa.Column(
            "resolution_json",
            postgresql.JSONB(astext_type=sa.Text(), none_as_null=True),
            nullable=True,
        ),
        sa.Column("resolution_fingerprint", sa.String(length=71), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "attempt_number >= 1",
            name="ck_attempts_number_positive",
        ),
        sa.CheckConstraint(
            "owner_id IS NULL OR char_length(owner_id) <= 100",
            name="ck_attempts_owner_id_length",
        ),
        sa.CheckConstraint(
            "resolution_fingerprint IS NULL OR resolution_fingerprint ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_attempts_resolution_fingerprint_format",
        ),
        sa.CheckConstraint(
            "resolution_json IS NULL OR jsonb_typeof(resolution_json) = 'object'",
            name="ck_attempts_resolution_is_object",
        ),
        sa.CheckConstraint(
            "resolution_outcome IS NULL "
            "OR resolution_outcome IN ('SUCCEEDED', 'NOT_EXECUTED', 'UNKNOWN')",
            name="ck_attempts_resolution_outcome_values",
        ),
        sa.CheckConstraint(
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
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'EXPIRED', 'RESOLVED')",
            name="ck_attempts_status_values",
        ),
        sa.CheckConstraint(
            "octet_length(token_hash) = 32",
            name="ck_attempts_token_hash_length",
        ),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["operations.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("operation_id", "attempt_number"),
    )

    op.create_index("uq_attempts_token_hash", "attempts", ["token_hash"], unique=True)
    op.create_index(
        "uq_attempts_one_active_per_operation",
        "attempts",
        ["operation_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )


def downgrade() -> None:
    op.drop_index("uq_attempts_one_active_per_operation", table_name="attempts")
    op.drop_index("uq_attempts_token_hash", table_name="attempts")
    op.drop_table("attempts")
    op.drop_table("operations")
