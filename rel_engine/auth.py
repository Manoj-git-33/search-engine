"""Role-based authentication and data-protection helpers."""

from __future__ import annotations

import bcrypt

from rel_engine.models import UserRole


def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def can_view_sensitive(role: UserRole) -> bool:
    """Only administrators may view cost, sales, and bidder details."""
    return role == UserRole.ADMIN


def can_review_findings(role: UserRole) -> bool:
    """Admins and analysts can approve or reject findings."""
    return role in (UserRole.ADMIN, UserRole.ANALYST)


def can_run_research(role: UserRole) -> bool:
    """Admins and analysts can upload files and run research."""
    return role in (UserRole.ADMIN, UserRole.ANALYST)
