"""Bounded, in-memory store for pending human approvals.

Policy evaluation can return ``require_approval`` for a workflow submission.
The server must pause until a human explicitly approves; the agent itself has
no tool that can resolve an approval. This module only bounds and expires the
pending request: it records the approval id, which profile/tool asked for it,
when it was created, when it expires, and its final status.

Approvals are intentionally process-local. They do not survive a restart, but
the decision and its outcome are still written to the audit log by the caller.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

ApprovalStatus = Literal["pending", "approved", "denied", "expired"]

#: How long a submission may wait for a human before failing closed.
DEFAULT_APPROVAL_TIMEOUT_SECONDS = 300.0

#: Upper bound on retained approval records (pending + resolved).
DEFAULT_MAX_PENDING = 256

Clock = Callable[[], datetime]


class UnknownApprovalError(KeyError):
    """Raised when an approval id is not present in the store."""


class ApprovalExpiredError(RuntimeError):
    """Raised when trying to resolve an approval that already expired."""


class ApprovalAlreadyResolvedError(RuntimeError):
    """Raised when trying to resolve an approval more than once."""


@dataclass
class Approval:
    """A single pending or resolved approval request."""

    approval_id: str
    profile: str
    tool: str
    created_at: datetime
    expires_at: datetime
    status: ApprovalStatus = "pending"

    def to_dict(self) -> dict[str, Any]:
        """Serialise the record for tool responses and audit extras."""
        return {
            "approval_id": self.approval_id,
            "profile": self.profile,
            "tool": self.tool,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "status": self.status,
        }


class ApprovalStore:
    """Track pending approvals with a TTL and a bounded size.

    ``clock`` is injectable so tests can advance time deterministically; it
    must return timezone-aware datetimes. Expiry is evaluated lazily on every
    create/get/resolve call, so a stored record is never reported as pending
    past its ``expires_at``.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_APPROVAL_TIMEOUT_SECONDS,
        max_pending: int = DEFAULT_MAX_PENDING,
        clock: Clock | None = None,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_pending < 1:
            raise ValueError("max_pending must be at least 1")
        self._ttl_seconds = ttl_seconds
        self._max_pending = max_pending
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
        self._approvals: dict[str, Approval] = {}

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def __len__(self) -> int:
        self.expire()
        return len(self._approvals)

    def create(
        self,
        *,
        profile: str,
        tool: str,
        ttl_seconds: float | None = None,
    ) -> Approval:
        """Create a pending approval and return it.

        Expired records are purged first; if the store is still at capacity,
        the pending approval that expires soonest is evicted (marked expired)
        so memory stays bounded.
        """
        # Validate the TTL before touching the store: an invalid call must not
        # purge or evict existing approvals.
        ttl = self._ttl_seconds if ttl_seconds is None else ttl_seconds
        if ttl <= 0:
            raise ValueError("ttl_seconds must be positive")

        self.expire()
        if len(self._approvals) >= self._max_pending:
            self._evict_oldest()

        now = self._clock()
        approval = Approval(
            approval_id=uuid.uuid4().hex,
            profile=profile,
            tool=tool,
            created_at=now,
            expires_at=now + timedelta(seconds=ttl),
            status="pending",
        )
        self._approvals[approval.approval_id] = approval
        return approval

    def get(self, approval_id: str) -> Approval | None:
        """Return the approval (expiring it first) or ``None`` if unknown."""
        self.expire()
        return self._approvals.get(approval_id)

    def resolve(self, approval_id: str, *, approved: bool) -> Approval:
        """Resolve a pending approval as approved or denied.

        Raises :class:`UnknownApprovalError` for an unknown id,
        :class:`ApprovalExpiredError` when the TTL already elapsed, and
        :class:`ApprovalAlreadyResolvedError` on a second resolution.
        """
        self.expire()
        approval = self._approvals.get(approval_id)
        if approval is None:
            raise UnknownApprovalError(approval_id)
        if approval.status == "expired":
            raise ApprovalExpiredError(approval_id)
        if approval.status != "pending":
            raise ApprovalAlreadyResolvedError(approval_id)
        approval.status = "approved" if approved else "denied"
        return approval

    def expire(self) -> list[Approval]:
        """Mark pending approvals whose TTL elapsed as expired.

        Returns the records that transitioned from pending to expired in this
        call. Calling it repeatedly is idempotent.
        """
        now = self._clock()
        expired: list[Approval] = []
        for approval in self._approvals.values():
            if approval.status == "pending" and approval.expires_at <= now:
                approval.status = "expired"
                expired.append(approval)
        return expired

    def force_expire(self, approval_id: str) -> Approval:
        """Mark one pending approval expired regardless of the clock.

        Used when an elicitation times out before the store clock crosses the
        TTL boundary (the wait timeout and the store TTL can differ by a few
        microseconds).
        """
        self.expire()
        approval = self._approvals.get(approval_id)
        if approval is None:
            raise UnknownApprovalError(approval_id)
        if approval.status == "pending":
            approval.status = "expired"
        return approval

    def clear(self) -> None:
        """Drop every record (used by tests and server shutdown)."""
        self._approvals.clear()

    def _evict_oldest(self) -> None:
        """Drop the record nearest expiry to keep the store bounded."""
        if not self._approvals:
            return
        oldest = min(self._approvals.values(), key=lambda a: a.expires_at)
        if oldest.status == "pending":
            oldest.status = "expired"
        self._approvals.pop(oldest.approval_id, None)
