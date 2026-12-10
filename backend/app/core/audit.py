"""
TRACE-TEL — Hash-chained append-only audit log writer.

Every API action that mutates state (or sensitive read) calls ``log_event()``.
Each entry is linked to the previous via SHA-256(fields + prev_entry_hash),
forming a Merkle-chain that lets the ``/audit/verify`` endpoint detect any
tampering.

Serialisation guarantee
-----------------------
PostgreSQL advisory locks (``pg_advisory_xact_lock``) are used to serialise
concurrent writes so that the ``prev_entry_hash`` → ``entry_hash`` chain is
never broken by a race condition.  The lock key is a fixed 64-bit integer
(``0x54524345544C`` = "TRACETEL" in ASCII) used only for audit chain writes.

GENESIS_HASH
------------
The very first entry uses ``"0" * 64`` as its ``prev_entry_hash``.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog
from app.core.security import compute_audit_entry_hash

# Genesis block: the prev_entry_hash for the very first audit log entry.
GENESIS_HASH: str = "0" * 64

# Advisory lock key — unique 64-bit integer for TRACE-TEL audit serialisation.
_AUDIT_LOCK_KEY: int = 0x5452414345544C  # "TRACETL" ASCII


async def log_event(
    db: AsyncSession,
    action_type: str,
    outcome: str,
    actor_id: str | uuid.UUID | None = None,
    actor_username: str | None = None,
    actor_role: str | None = None,
    client_ip: str | None = None,
    target_resource: str | None = None,
    context: dict[str, Any] | None = None,
) -> AuditLog:
    """
    Append one entry to the audit log within the caller's DB transaction.

    Steps:
      1. Acquire a PostgreSQL advisory transaction lock (serialises concurrent writes).
      2. Fetch the ``entry_hash`` of the last row (or GENESIS_HASH if none).
      3. Reserve the exact next sequence ID on PostgreSQL (or calculate it for
         SQLite tests), then compute the hash against that ID.
      4. INSERT the row with the reserved ID and flush.

    PostgreSQL sequences are non-transactional, so a failed insert may leave a
    gap. Reserving the ID before hashing keeps the chain valid across gaps.

    The DB-level ``BEFORE UPDATE OR DELETE`` trigger prevents any subsequent
    mutation of these rows, so the chain is permanently preserved.

    Parameters
    ----------
    db:               AsyncSession already associated with an open transaction.
    action_type:      Verb describing the action, e.g. "LOGIN_SUCCESS".
    outcome:          "SUCCESS" | "DENIED" | "ERROR"
    actor_id:         UUID of the acting user (None for pre-auth events).
    actor_username:   Username string (denormalised for readability in reports).
    actor_role:       Role string at time of action.
    client_ip:        Client IP address string (optional).
    target_resource:  The resource affected, e.g. "/api/v1/cases/abc123".
    context:          Arbitrary dict stored as JSONB.  Sensitive values must
                      be omitted by the caller.
    """
    ctx: dict[str, Any] = context or {}
    actor_id_str: str | None = str(actor_id) if actor_id is not None else None

    # ------------------------------------------------------------------
    # 1. Serialise concurrent audit writes via advisory lock
    # ------------------------------------------------------------------
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _AUDIT_LOCK_KEY})

    # ------------------------------------------------------------------
    # 2. Get previous entry_hash (or GENESIS_HASH)
    # ------------------------------------------------------------------
    result = await db.execute(
        select(AuditLog.seq_id, AuditLog.entry_hash)
        .order_by(AuditLog.seq_id.desc())
        .limit(1)
    )
    last_row = result.one_or_none()

    if last_row is None:
        prev_hash = GENESIS_HASH
    else:
        prev_hash = last_row.entry_hash

    if db.get_bind().dialect.name == "postgresql":
        sequence_result = await db.execute(
            text("SELECT nextval('audit_logs_seq_id_seq')")
        )
        next_seq_id = int(sequence_result.scalar_one())
    else:
        next_seq_id = 1 if last_row is None else last_row.seq_id + 1

    # ------------------------------------------------------------------
    # 3. Compute the new entry_hash
    # ------------------------------------------------------------------
    now_utc = datetime.now(tz=timezone.utc)
    entry_hash = compute_audit_entry_hash(
        seq_id=next_seq_id,
        event_time_utc=now_utc,
        actor_id=actor_id_str,
        action_type=action_type,
        target_resource=target_resource,
        outcome=outcome,
        context_json=ctx,
        prev_entry_hash=prev_hash,
    )

    # ------------------------------------------------------------------
    # 4. Insert the new row
    # ------------------------------------------------------------------
    log_entry = AuditLog(
        seq_id=next_seq_id,
        event_time_utc=now_utc,
        actor_id=uuid.UUID(actor_id_str) if actor_id_str else None,
        actor_username=actor_username,
        actor_role=actor_role,
        client_ip=client_ip,
        action_type=action_type,
        target_resource=target_resource,
        outcome=outcome,
        context_json=ctx,
        prev_entry_hash=prev_hash,
        entry_hash=entry_hash,
    )
    db.add(log_entry)
    await db.flush()  # Assign seq_id from DB sequence without committing

    return log_entry
