"""Audit log helper."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from .models import AuditLog, User


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def record(
    db: Session,
    request: Request,
    user: User | None,
    action: str,
    target_type: str | None = None,
    target_id: int | None = None,
    detail: dict[str, Any] | None = None,
    username: str | None = None,
    commit: bool = True,
) -> None:
    db.add(
        AuditLog(
            user_id=user.id if user else None,
            username=user.username if user else (username or ""),
            action=action,
            target_type=target_type,
            target_id=target_id,
            detail=detail or {},
            ip=client_ip(request),
        )
    )
    if commit:
        db.commit()
