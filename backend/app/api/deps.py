"""Reusable FastAPI authentication and role-based access control (RBAC) dependencies.

All identity, institution membership, and role checks are enforced strictly on the
backend against PostgreSQL — client-supplied user_id, institution_id, or role values
are never trusted for access control.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.security import AuthSecurityError, decode_access_token, log_auth_event
from app.database.auth_models import (
    InstitutionMembershipRecord,
    InstitutionRecord,
    InstitutionRole,
    InstitutionStatus,
    MembershipStatus,
    RefreshSessionRecord,
    UserRecord,
)
from app.database.session import get_db

_bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthContext:
    """Server-verified identity and tenant context resolved per request."""

    user: UserRecord
    institution: InstitutionRecord
    membership: InstitutionMembershipRecord
    role: str
    session_id: Optional[str] = None

    @property
    def user_id(self) -> int:
        return self.user.id

    @property
    def user_uuid(self) -> str:
        return self.user.user_id

    @property
    def institution_id(self) -> int:
        return self.institution.id

    @property
    def institution_uuid(self) -> str:
        return self.institution.institution_id

    @property
    def is_student(self) -> bool:
        return self.role == InstitutionRole.STUDENT.value

    @property
    def is_officer(self) -> bool:
        return self.role in (
            InstitutionRole.PLACEMENT_OFFICER.value,
            InstitutionRole.INSTITUTION_ADMIN.value,
        )

    @property
    def profile_key(self) -> str:
        return f"user:{self.user.user_id}"

    @property
    def institution_scope_key(self) -> str:
        return f"inst:{self.institution.institution_id}"


def get_current_auth(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> AuthContext:
    """Authenticate Bearer JWT and verify active user, membership, institution, and session."""
    req_id = request.headers.get("X-Request-ID")
    if credentials is None or not credentials.credentials:
        log_auth_event("auth_missing", outcome="denied", request_id=req_id)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        payload = decode_access_token(credentials.credentials)
    except AuthSecurityError as exc:
        log_auth_event("token_validation", outcome="denied", request_id=req_id, detail=exc.code)
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
            headers={"WWW-Authenticate": "Bearer"},
        ) from None

    user_pk = payload.get("uid")
    inst_pk = payload.get("iid")
    session_id = payload.get("sid")

    if not isinstance(user_pk, int) or not isinstance(inst_pk, int):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = db.query(UserRecord).filter(UserRecord.id == user_pk).first()
    if user is None or not user.is_active:
        log_auth_event("user_inactive_or_missing", outcome="denied", user_id=user_pk, request_id=req_id)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is inactive or unavailable.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Check server-side session revocation if access token is tied to a session_id
    if session_id:
        sess = (
            db.query(RefreshSessionRecord)
            .filter(
                RefreshSessionRecord.session_id == str(session_id),
                RefreshSessionRecord.user_id == user.id,
            )
            .first()
        )
        if sess is None or sess.revoked_at is not None:
            log_auth_event("session_revoked", outcome="denied", user_id=user.id, request_id=req_id)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session has been revoked. Please sign in again.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        exp = sess.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session has expired. Please sign in again.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    membership = (
        db.query(InstitutionMembershipRecord)
        .filter(
            InstitutionMembershipRecord.user_id == user.id,
            InstitutionMembershipRecord.institution_id == inst_pk,
            InstitutionMembershipRecord.membership_status == MembershipStatus.ACTIVE.value,
        )
        .first()
    )
    if membership is None:
        log_auth_event(
            "membership_invalid",
            outcome="denied",
            user_id=user.id,
            institution_id=inst_pk,
            request_id=req_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No active institution membership found for this account.",
        )

    institution = (
        db.query(InstitutionRecord)
        .filter(
            InstitutionRecord.id == inst_pk,
            InstitutionRecord.status == InstitutionStatus.ACTIVE.value,
        )
        .first()
    )
    if institution is None:
        log_auth_event(
            "institution_inactive",
            outcome="denied",
            user_id=user.id,
            institution_id=inst_pk,
            request_id=req_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Institution is inactive or unavailable.",
        )

    # Always derive role from the database membership record, never trusting stale/client claims
    return AuthContext(
        user=user,
        institution=institution,
        membership=membership,
        role=membership.role,
        session_id=str(session_id) if session_id else None,
    )


def get_current_user(auth: AuthContext = Depends(get_current_auth)) -> UserRecord:
    """Return the authenticated UserRecord."""
    return auth.user


def require_authenticated_user(auth: AuthContext = Depends(get_current_auth)) -> AuthContext:
    """Require an authenticated user with an active institution membership."""
    return auth


def require_institution_membership(auth: AuthContext = Depends(get_current_auth)) -> AuthContext:
    """Alias emphasizing verified active institution membership."""
    return auth


def require_student(auth: AuthContext = Depends(get_current_auth)) -> AuthContext:
    """Require an authenticated Student membership."""
    if not auth.is_student:
        log_auth_event(
            "role_check_student",
            outcome="denied",
            user_id=auth.user_id,
            institution_id=auth.institution_id,
            role=auth.role,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action requires a Student account.",
        )
    return auth


def require_placement_officer(auth: AuthContext = Depends(get_current_auth)) -> AuthContext:
    """Require an authenticated Placement Officer (or Institution Admin) membership."""
    if not auth.is_officer:
        log_auth_event(
            "role_check_officer",
            outcome="denied",
            user_id=auth.user_id,
            institution_id=auth.institution_id,
            role=auth.role,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Placement Officer privileges are required for this action.",
        )
    return auth


def require_same_institution(
    auth: AuthContext,
    target_institution_id: Optional[int],
    *,
    resource_label: str = "resource",
) -> None:
    """Reject cross-institution access with 403 Forbidden and safe audit logging."""
    if target_institution_id is None or target_institution_id != auth.institution_id:
        log_auth_event(
            "cross_institution_access",
            outcome="denied",
            user_id=auth.user_id,
            institution_id=auth.institution_id,
            role=auth.role,
            detail=f"Denied {resource_label}",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to access this resource.",
        )


def require_resource_ownership(
    auth: AuthContext,
    *,
    owner_user_id: Optional[int],
    owner_institution_id: Optional[int],
    resource_label: str = "resource",
) -> None:
    """Reject cross-student or cross-institution access to a private user-owned resource."""
    if (
        owner_institution_id != auth.institution_id
        or owner_user_id is None
        or owner_user_id != auth.user_id
    ):
        log_auth_event(
            "resource_ownership_denied",
            outcome="denied",
            user_id=auth.user_id,
            institution_id=auth.institution_id,
            role=auth.role,
            detail=f"Denied {resource_label}",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to access this resource.",
        )
