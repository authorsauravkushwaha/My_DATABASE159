"""Small, transactional audit-event helper for security-sensitive mutations."""
from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditEvent


def record_audit_event(
    session: Session,
    *,
    organization_id: str,
    actor_user_id: str | None,
    event_type: str,
    target_type: str,
    target_id: str | None = None,
    project_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Queue a safe-to-store audit event in the caller's transaction.

    Callers must pass only deliberately selected metadata. Credentials, request
    bodies, record contents, and API-key secret values must never be recorded.
    """
    session.add(AuditEvent(
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        event_type=event_type,
        target_type=target_type,
        target_id=target_id,
        project_id=project_id,
        details=details or {},
    ))
