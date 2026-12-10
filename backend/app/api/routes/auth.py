"""Authentication, session refresh/rotation, password management, and controlled onboarding APIs."""

import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_auth, require_placement_officer
from app.core.config import get_settings
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    REFRESH_COOKIE_NAME,
    AuthSecurityError,
    auth_rate_limiter,
    create_access_token,
    create_onboarding_token,
    create_password_reset_token,
    create_pending_signup_cancel_token,
    decode_onboarding_token,
    decode_password_reset_token,
    decode_pending_signup_cancel_token,
    generate_numeric_otp,
    generate_opaque_token,
    hash_password,
    hash_token,
    log_auth_event,
    normalize_email,
    validate_password_strength,
    verify_password,
)
from app.database.auth_models import (
    InstitutionMembershipRecord,
    InstitutionRecord,
    InstitutionRole,
    InstitutionStatus,
    MembershipStatus,
    OfficerInvitationRecord,
    PasswordResetTokenRecord,
    RefreshSessionRecord,
    UserRecord,
)
from app.database.placement_models import StudentProfileRecord
from app.database.session import get_db
from app.services.email_service import (
    send_password_reset_otp_email,
    send_verification_otp_email,
)
from app.services.notice_eligibility import recalculate_notices_for_profile

router = APIRouter(tags=["Authentication & Institutions"])
_onboarding_bearer = HTTPBearer(auto_error=False)

_MAX_FAILED_LOGINS = 5
_LOCKOUT_MINUTES = 15
_OTP_EXPIRY_MINUTES = 5
_OTP_MAX_ATTEMPTS = 5
_OTP_RESEND_COOLDOWN_SECONDS = 60
_OTP_MAX_RESENDS_PER_WINDOW = 5
_OTP_RESEND_WINDOW_MINUTES = 15
_PASSWORD_RESET_OTP_TYPE = "reset_otp"
_PASSWORD_RESET_AUTH_TYPE = "reset_auth"
_PASSWORD_RESET_AUTH_EXPIRY_MINUTES = 10
_PHONE_RE = re.compile(r"^\+?[0-9][0-9\-\s]{6,19}$")


# ---------------------------------------------------------------------------
# Request Schemas (strict extra="forbid" so client cannot smuggle role/user_id)
# ---------------------------------------------------------------------------


class StudentRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(..., min_length=2, max_length=160)
    email: str = Field(..., min_length=5, max_length=255)
    password: str = Field(..., min_length=8, max_length=128)
    confirm_password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    institution_code: str = Field(..., min_length=2, max_length=64)
    # Optional basic academic fields on Step 1; full academic profile is collected in Step 3
    degree: Optional[str] = Field(default=None, min_length=2, max_length=80)
    branch: Optional[str] = Field(default=None, min_length=2, max_length=120)
    graduation_year: Optional[int] = Field(default=None, ge=2020, le=2035)
    cgpa: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    active_backlogs: Optional[int] = Field(default=None, ge=0, le=50)
    student_identifier: Optional[str] = Field(default=None, max_length=64)


class EmailOtpVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=5, max_length=255)
    otp: str = Field(..., min_length=6, max_length=6, pattern="^[0-9]{6}$")


class EmailOtpResendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=5, max_length=255)


class CompleteStudentProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(..., min_length=2, max_length=160)
    degree: str = Field(..., min_length=2, max_length=80)
    branch: str = Field(..., min_length=2, max_length=120)
    graduation_year: int = Field(..., ge=2020, le=2035)
    cgpa: float = Field(..., ge=0.0, le=10.0)
    active_backlogs: int = Field(default=0, ge=0, le=50)
    phone_number: Optional[str] = Field(default=None, max_length=24)
    enrollment_number: Optional[str] = Field(default=None, max_length=64)


class OfficerInviteAcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invitation_token: str = Field(..., min_length=16, max_length=256)
    full_name: str = Field(..., min_length=2, max_length=160)
    password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)
    institution_code: Optional[str] = Field(default=None, max_length=64)


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


class PasswordForgotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255)


class PasswordResetOtpVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255)
    otp: str = Field(..., min_length=6, max_length=6, pattern="^[0-9]{6}$")


class PasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_password: str = Field(..., min_length=8, max_length=128)
    confirm_password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    token: Optional[str] = Field(default=None, min_length=16, max_length=1024)


class EmailVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=16, max_length=256)


class AccountDeactivateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(..., min_length=1, max_length=128)


class OfficerInviteCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=5, max_length=255)
    expires_days: int = Field(default=7, ge=1, le=30)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _client_ip(request: Request) -> str:
    if request.client and request.client.host:
        return str(request.client.host)[:64]
    return "unknown"


def _set_auth_cookies(response: Response, *, refresh_token: str, csrf_token: str) -> None:
    settings = get_settings()
    max_age = settings.refresh_token_expire_days * 24 * 60 * 60
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=max_age,
        path="/api/auth",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=max_age,
        path="/",
    )


def _clear_auth_cookies(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path="/api/auth",
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
    )
    response.delete_cookie(
        key=CSRF_COOKIE_NAME,
        path="/",
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
    )


def _serialize_auth_identity(
    user: UserRecord,
    institution: InstitutionRecord,
    membership: InstitutionMembershipRecord,
    profile: Optional[StudentProfileRecord] = None,
) -> Dict[str, Any]:
    return {
        "user": {
            "user_id": user.user_id,
            "full_name": user.full_name,
            "email": user.email,
            "is_active": user.is_active,
            "is_email_verified": user.is_email_verified,
            "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
            "created_at": user.created_at.isoformat() if user.created_at else None,
        },
        "institution": {
            "institution_id": institution.institution_id,
            "institution_name": institution.institution_name,
            "institution_code": institution.institution_code,
            "email_domain": institution.email_domain,
            "website": institution.website,
            "status": institution.status,
        },
        "membership": {
            "role": membership.role,
            "membership_status": membership.membership_status,
        },
        "student_profile": (
            {
                "full_name": profile.full_name,
                "student_identifier": profile.student_identifier,
                "phone_number": profile.phone_number,
                "degree": profile.degree,
                "branch": profile.branch,
                "graduation_year": profile.graduation_year,
                "cgpa": profile.cgpa,
                "active_backlogs": profile.active_backlogs,
                "is_completed": bool(profile.is_completed),
                "updated_at": profile.updated_at.isoformat() if profile.updated_at else None,
            }
            if profile is not None
            else None
        ),
    }


def _issue_session_and_tokens(
    db: Session,
    *,
    request: Request,
    response: Response,
    user: UserRecord,
    institution: InstitutionRecord,
    membership: InstitutionMembershipRecord,
    token_family_id: Optional[str] = None,
) -> Dict[str, Any]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    raw_refresh = generate_opaque_token(48)
    csrf_token = generate_opaque_token(24)
    session_id = str(uuid4())
    family_id = token_family_id or str(uuid4())

    sess = RefreshSessionRecord(
        session_id=session_id,
        user_id=user.id,
        institution_id=institution.id,
        token_family_id=family_id,
        refresh_token_hash=hash_token(raw_refresh),
        user_agent=(request.headers.get("User-Agent") or "")[:255] or None,
        ip_address=_client_ip(request),
        expires_at=now + timedelta(days=settings.refresh_token_expire_days),
    )
    db.add(sess)
    db.flush()

    access_token, expires_in = create_access_token(
        user_uuid=user.user_id,
        user_pk=user.id,
        institution_pk=institution.id,
        institution_uuid=institution.institution_id,
        role=membership.role,
        session_id=session_id,
    )
    _set_auth_cookies(response, refresh_token=raw_refresh, csrf_token=csrf_token)

    profile = (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.user_id == user.id)
        .first()
        if membership.role == InstitutionRole.STUDENT.value
        else None
    )
    body = _serialize_auth_identity(user, institution, membership, profile)
    body.update(
        {
            "access_token": access_token,
            "token_type": "bearer",
            "expires_in": expires_in,
            "csrf_token": csrf_token,
        }
    )
    return body


def _verify_csrf_for_cookie_request(request: Request) -> None:
    cookie_csrf = request.cookies.get(CSRF_COOKIE_NAME)
    header_csrf = request.headers.get(CSRF_HEADER_NAME)
    if not cookie_csrf or not header_csrf or not secrets.compare_digest(cookie_csrf, header_csrf):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF verification failed.",
        )


# ---------------------------------------------------------------------------
# Public Institution Directory (active non-legacy institutions only)
# ---------------------------------------------------------------------------


@router.get(
    "/api/institutions",
    summary="List active institutions available for student registration",
)
def list_active_institutions(db: Session = Depends(get_db)) -> Dict[str, Any]:
    rows = (
        db.query(InstitutionRecord)
        .filter(
            InstitutionRecord.status == InstitutionStatus.ACTIVE.value,
            InstitutionRecord.is_legacy.is_(False),
        )
        .order_by(InstitutionRecord.institution_name.asc())
        .all()
    )
    return {
        "total": len(rows),
        "items": [
            {
                "institution_id": r.institution_id,
                "institution_name": r.institution_name,
                "institution_code": r.institution_code,
                "email_domain": r.email_domain,
                "website": r.website,
            }
            for r in rows
        ],
    }


# ---------------------------------------------------------------------------
# Student Self-Registration (strictly STUDENT role)
# ---------------------------------------------------------------------------


@router.post(
    "/api/auth/register/student",
    status_code=status.HTTP_201_CREATED,
    summary="Step 1: Register a new student account and send a 6-digit email verification OTP",
)
def register_student(
    payload: StudentRegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Create an unverified Student account and dispatch a 6-digit email OTP.

    Does NOT issue an authenticated dashboard session or refresh cookie until
    the student verifies their email OTP (Step 2), completes their profile (Step 3),
    and signs in explicitly (Step 4).
    """
    try:
        auth_rate_limiter.check_and_record("register", _client_ip(request))
        email = normalize_email(payload.email)
        validate_password_strength(payload.password)
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    if payload.confirm_password is not None and payload.password != payload.confirm_password:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Password and confirm password do not match.",
        )

    inst_code = payload.institution_code.strip().upper()
    institution = (
        db.query(InstitutionRecord)
        .filter(
            InstitutionRecord.institution_code == inst_code,
            InstitutionRecord.status == InstitutionStatus.ACTIVE.value,
            InstitutionRecord.is_legacy.is_(False),
        )
        .first()
    )
    if institution is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or inactive institution code.",
        )

    existing_user = db.query(UserRecord).filter(UserRecord.email == email).first()
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email address already exists.",
        )

    now = datetime.now(timezone.utc)
    otp_code = generate_numeric_otp(6)
    user = UserRecord(
        user_id=str(uuid4()),
        full_name=payload.full_name.strip(),
        email=email,
        password_hash=hash_password(payload.password),
        is_active=True,
        is_email_verified=False,
        email_otp_hash=hash_token(otp_code),
        email_otp_expires_at=now + timedelta(minutes=_OTP_EXPIRY_MINUTES),
        email_otp_attempts=0,
        email_otp_last_sent_at=now,
        email_otp_resend_count=1,
        email_otp_resend_window_start=now,
    )

    try:
        db.add(user)
        db.flush()

        # Role is ALWAYS server-assigned as STUDENT during public registration
        membership = InstitutionMembershipRecord(
            user_id=user.id,
            institution_id=institution.id,
            role=InstitutionRole.STUDENT.value,
            membership_status=MembershipStatus.ACTIVE.value,
        )
        db.add(membership)

        # Create initial incomplete StudentProfile shell preserving any optional Step 1 fields
        profile = StudentProfileRecord(
            profile_key=f"user:{user.user_id}",
            user_id=user.id,
            institution_id=institution.id,
            student_identifier=(
                payload.student_identifier.strip()[:64]
                if payload.student_identifier and payload.student_identifier.strip()
                else None
            ),
            full_name=user.full_name,
            degree=payload.degree.strip() if payload.degree else None,
            branch=payload.branch.strip() if payload.branch else "",
            graduation_year=payload.graduation_year,
            cgpa=payload.cgpa if payload.cgpa is not None else 0.0,
            active_backlogs=payload.active_backlogs if payload.active_backlogs is not None else 0,
            is_completed=False,
        )
        db.add(profile)
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account or enrollment number with these details already exists.",
        ) from None
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not complete student registration.",
        ) from None

    delivery = send_verification_otp_email(
        to_email=user.email,
        full_name=user.full_name,
        otp_code=otp_code,
        expires_minutes=_OTP_EXPIRY_MINUTES,
    )
    if delivery.error or (delivery.delivery_mode == "live" and not delivery.sent_remotely):
        db.rollback()
        log_auth_event(
            "student_registration_email_failed",
            outcome="error",
            institution_id=institution.id,
            detail=f"provider={delivery.provider} code={delivery.error_code or 'delivery_failed'}",
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="We couldn't send your verification email. Please try again.",
        )

    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not complete student registration.",
        ) from None

    log_auth_event(
        "student_registered_pending_otp",
        outcome="success",
        user_id=user.id,
        institution_id=institution.id,
        role=membership.role,
        detail=f"email_provider={delivery.provider} sent_remotely={delivery.sent_remotely}",
    )

    pending_signup_token, pending_signup_expires_in = create_pending_signup_cancel_token(
        user_uuid=user.user_id,
        user_pk=user.id,
        institution_pk=institution.id,
        email=user.email,
    )

    # Never expose the generated OTP in the API response under any environment.
    return {
        "status": "verification_required",
        "next_step": "verify_email_otp",
        "email": user.email,
        "full_name": user.full_name,
        "institution": {
            "institution_id": institution.institution_id,
            "institution_name": institution.institution_name,
            "institution_code": institution.institution_code,
        },
        "membership": {
            "role": membership.role,
            "membership_status": membership.membership_status,
        },
        "otp_expires_in_seconds": _OTP_EXPIRY_MINUTES * 60,
        "resend_cooldown_seconds": _OTP_RESEND_COOLDOWN_SECONDS,
        "pending_signup_token": pending_signup_token,
        "pending_signup_token_expires_in": pending_signup_expires_in,
        "email_delivery_status": "sent" if delivery.sent_remotely else "queued_test",
        "message": f"Account created. We sent a 6-digit verification code to {user.email}.",
    }


@router.post(
    "/api/auth/email/verify-otp",
    summary="Step 2: Verify 6-digit email OTP and return a narrowly-scoped profile-completion token",
)
def verify_email_otp(
    payload: EmailOtpVerifyRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        auth_rate_limiter.check_and_record("otp_verify", _client_ip(request))
        email = normalize_email(payload.email)
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    user = db.query(UserRecord).filter(UserRecord.email == email, UserRecord.is_active.is_(True)).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid email or verification code.",
        )

    if user.is_email_verified:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This email address is already verified. Please proceed to sign in.",
        )

    now = datetime.now(timezone.utc)
    if user.email_otp_expires_at is not None:
        exp = user.email_otp_expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= now:
            # Invalidate the expired OTP hash immediately; retain email_otp_expires_at so
            # subsequent attempts continue returning the clear OTP_EXPIRED recovery state.
            if user.email_otp_hash is not None or int(user.email_otp_attempts or 0) != 0:
                user.email_otp_hash = None
                user.email_otp_attempts = 0
                db.commit()
            log_auth_event("email_otp_verify", outcome="denied", user_id=user.id, detail="otp_expired")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "OTP_EXPIRED",
                    "message": "Your verification code has expired.",
                    "email": user.email,
                    "can_resend": True,
                    "can_cancel_pending": True,
                },
            )

    if not user.email_otp_hash or not user.email_otp_expires_at:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No active verification code found. Please request a new OTP.",
        )

    if int(user.email_otp_attempts or 0) >= _OTP_MAX_ATTEMPTS:
        user.email_otp_hash = None
        user.email_otp_expires_at = None
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Maximum OTP verification attempts reached. Please request a new verification code.",
        )

    submitted_hash = hash_token(payload.otp.strip())
    if not secrets.compare_digest(submitted_hash, user.email_otp_hash):
        user.email_otp_attempts = int(user.email_otp_attempts or 0) + 1
        remaining = max(0, _OTP_MAX_ATTEMPTS - user.email_otp_attempts)
        if remaining == 0:
            user.email_otp_hash = None
            user.email_otp_expires_at = None
        db.commit()
        log_auth_event("email_otp_verify", outcome="denied", user_id=user.id, detail="wrong_otp")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Incorrect verification code. {remaining} attempt(s) remaining."
                if remaining > 0
                else "Incorrect verification code. Maximum attempts exceeded; please request a new OTP."
            ),
        )

    # Mark verified and immediately invalidate OTP so it can never be reused
    user.is_email_verified = True
    user.email_otp_hash = None
    user.email_otp_expires_at = None
    user.email_otp_attempts = 0
    user.updated_at = now

    membership = (
        db.query(InstitutionMembershipRecord)
        .join(InstitutionRecord, InstitutionRecord.id == InstitutionMembershipRecord.institution_id)
        .filter(
            InstitutionMembershipRecord.user_id == user.id,
            InstitutionMembershipRecord.membership_status == MembershipStatus.ACTIVE.value,
            InstitutionRecord.status == InstitutionStatus.ACTIVE.value,
        )
        .first()
    )
    if membership is None:
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No active institution membership found for this account.",
        )

    profile = db.query(StudentProfileRecord).filter(StudentProfileRecord.user_id == user.id).first()
    profile_completed = bool(profile and profile.is_completed)
    db.commit()

    log_auth_event(
        "email_otp_verified",
        outcome="success",
        user_id=user.id,
        institution_id=membership.institution_id,
        role=membership.role,
    )

    if membership.role == InstitutionRole.STUDENT.value and not profile_completed:
        onboarding_token, expires_in = create_onboarding_token(
            user_uuid=user.user_id,
            user_pk=user.id,
            institution_pk=membership.institution_id,
        )
        return {
            "status": "email_verified",
            "next_step": "complete_profile",
            "email": user.email,
            "full_name": user.full_name,
            "institution": {
                "institution_id": membership.institution.institution_id,
                "institution_name": membership.institution.institution_name,
                "institution_code": membership.institution.institution_code,
            },
            "onboarding_token": onboarding_token,
            "expires_in": expires_in,
            "message": "Email verified successfully. Please complete your student profile.",
        }

    return {
        "status": "email_verified",
        "next_step": "login",
        "email": user.email,
        "message": "Email verified successfully. Please sign in to continue.",
    }


@router.post(
    "/api/auth/email/resend-otp",
    summary="Resend a fresh 6-digit email verification OTP with cooldown and frequency limits",
)
def resend_email_otp(
    payload: EmailOtpResendRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        auth_rate_limiter.check_and_record("otp_resend", _client_ip(request))
        email = normalize_email(payload.email)
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    user = db.query(UserRecord).filter(UserRecord.email == email, UserRecord.is_active.is_(True)).first()
    if user is None:
        # Anti-enumeration: do not reveal unknown email addresses
        return {
            "status": "accepted",
            "otp_expires_in_seconds": _OTP_EXPIRY_MINUTES * 60,
            "resend_cooldown_seconds": _OTP_RESEND_COOLDOWN_SECONDS,
            "message": "If an unverified account exists for that email, a fresh verification code has been issued.",
        }

    if user.is_email_verified:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This email address is already verified. Please sign in.",
        )

    now = datetime.now(timezone.utc)
    if user.email_otp_last_sent_at is not None:
        last_sent = user.email_otp_last_sent_at
        if last_sent.tzinfo is None:
            last_sent = last_sent.replace(tzinfo=timezone.utc)
        elapsed = (now - last_sent).total_seconds()
        if elapsed < _OTP_RESEND_COOLDOWN_SECONDS:
            wait = max(1, int(_OTP_RESEND_COOLDOWN_SECONDS - elapsed))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Please wait {wait} second(s) before requesting another verification code.",
            )

    win_start = user.email_otp_resend_window_start
    if win_start is not None:
        if win_start.tzinfo is None:
            win_start = win_start.replace(tzinfo=timezone.utc)
        if (now - win_start) < timedelta(minutes=_OTP_RESEND_WINDOW_MINUTES):
            if int(user.email_otp_resend_count or 0) >= _OTP_MAX_RESENDS_PER_WINDOW:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many OTP resend requests. Please try again later.",
                )
            user.email_otp_resend_count = int(user.email_otp_resend_count or 0) + 1
        else:
            user.email_otp_resend_window_start = now
            user.email_otp_resend_count = 1
    else:
        user.email_otp_resend_window_start = now
        user.email_otp_resend_count = 1

    otp_code = generate_numeric_otp(6)
    user.email_otp_hash = hash_token(otp_code)
    user.email_otp_expires_at = now + timedelta(minutes=_OTP_EXPIRY_MINUTES)
    user.email_otp_attempts = 0
    user.email_otp_last_sent_at = now

    delivery = send_verification_otp_email(
        to_email=user.email,
        full_name=user.full_name,
        otp_code=otp_code,
        expires_minutes=_OTP_EXPIRY_MINUTES,
    )
    if delivery.error or (delivery.delivery_mode == "live" and not delivery.sent_remotely):
        db.rollback()
        log_auth_event(
            "email_otp_resend_failed",
            outcome="error",
            user_id=user.id,
            detail=f"provider={delivery.provider} code={delivery.error_code or 'delivery_failed'}",
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="We couldn't send your verification email. Please try again.",
        )

    db.commit()
    log_auth_event(
        "email_otp_resent",
        outcome="success",
        user_id=user.id,
        detail=f"email_provider={delivery.provider} sent_remotely={delivery.sent_remotely}",
    )

    # Never expose the generated OTP in the API response under any environment.
    return {
        "status": "otp_resent",
        "email": user.email,
        "otp_expires_in_seconds": _OTP_EXPIRY_MINUTES * 60,
        "resend_cooldown_seconds": _OTP_RESEND_COOLDOWN_SECONDS,
        "email_delivery_status": "sent" if delivery.sent_remotely else "queued_test",
        "message": f"A new 6-digit verification code has been sent to {user.email}.",
    }


@router.post(
    "/api/auth/register/cancel-pending",
    summary="Cancel an unverified, incomplete pending student signup using its scoped cancellation token",
)
def cancel_pending_student_signup(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_onboarding_bearer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Safely delete an unverified, incomplete pending student registration.

    Security invariants:
    - Requires a valid short-lived, cryptographically signed `pending_signup_cancel` token
      bound to the specific pending user, institution, and email (never accepts email-only deletion).
    - Refuses to delete verified users, completed student profiles, accounts with prior logins or
      sessions, Placement Officers, Institution Admins, or Institution records.
    - Clears OTP state and deletes pending onboarding rows atomically in a single DB transaction.
    """
    try:
        auth_rate_limiter.check_and_record("cancel_pending", _client_ip(request))
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Pending signup cancellation authorization is required.",
        )

    try:
        token_payload = decode_pending_signup_cancel_token(credentials.credentials)
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    user_pk = token_payload.get("uid")
    user_uuid = token_payload.get("sub")
    inst_pk = token_payload.get("iid")
    token_email = str(token_payload.get("email") or "").strip().lower()

    user = (
        db.query(UserRecord)
        .filter(UserRecord.id == user_pk, UserRecord.user_id == user_uuid)
        .first()
    )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pending signup account was not found or has already been removed.",
        )

    if not user.is_active or user.email.lower() != token_email:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account cannot be cancelled with the provided token.",
        )

    # Guard 1: Never delete verified accounts or accounts that have ever logged in
    if user.is_email_verified or user.last_login_at is not None:
        log_auth_event(
            "pending_signup_cancel_denied",
            outcome="denied",
            user_id=user.id,
            institution_id=inst_pk,
            detail="already_verified_or_logged_in",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Verified accounts cannot be deleted through pending signup cancellation.",
        )

    # Guard 2: Must have ONLY STUDENT membership(s) scoped to the token's institution (never officers/admins)
    memberships = (
        db.query(InstitutionMembershipRecord)
        .filter(InstitutionMembershipRecord.user_id == user.id)
        .all()
    )
    if not memberships or any(
        m.role != InstitutionRole.STUDENT.value or m.institution_id != inst_pk
        for m in memberships
    ):
        log_auth_event(
            "pending_signup_cancel_denied",
            outcome="denied",
            user_id=user.id,
            institution_id=inst_pk,
            detail="non_student_or_scope_mismatch",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only unverified student signups can be cancelled through this action.",
        )

    # Guard 3: Never delete a student whose academic profile is already completed
    profile = (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.user_id == user.id)
        .first()
    )
    if profile is not None and profile.is_completed:
        log_auth_event(
            "pending_signup_cancel_denied",
            outcome="denied",
            user_id=user.id,
            institution_id=inst_pk,
            detail="profile_already_completed",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Completed student accounts cannot be deleted through pending signup cancellation.",
        )

    # Guard 4: Defense-in-depth — refuse if any refresh session exists for this account
    has_sessions = (
        db.query(RefreshSessionRecord.id)
        .filter(RefreshSessionRecord.user_id == user.id)
        .first()
        is not None
    )
    if has_sessions:
        log_auth_event(
            "pending_signup_cancel_denied",
            outcome="denied",
            user_id=user.id,
            institution_id=inst_pk,
            detail="has_active_or_historical_sessions",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Active accounts cannot be deleted through pending signup cancellation.",
        )

    cancelled_email = user.email
    cancelled_user_id = user.id

    try:
        # Clear OTP state and explicitly remove pending onboarding records before deleting user
        # so both PostgreSQL and SQLite clean up all FK children safely in one atomic transaction.
        user.email_otp_hash = None
        user.email_otp_expires_at = None
        user.email_otp_attempts = 0
        user.email_verification_token_hash = None
        user.email_verification_expires_at = None

        db.query(PasswordResetTokenRecord).filter(
            PasswordResetTokenRecord.user_id == user.id
        ).delete(synchronize_session=False)
        if profile is not None:
            db.delete(profile)
        for mem in memberships:
            db.delete(mem)
        db.flush()
        db.delete(user)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not cancel pending signup right now. Please try again.",
        ) from None

    log_auth_event(
        "pending_signup_cancelled",
        outcome="success",
        user_id=cancelled_user_id,
        institution_id=inst_pk,
        role=InstitutionRole.STUDENT.value,
    )

    return {
        "status": "pending_signup_cancelled",
        "email": cancelled_email,
        "message": "Your pending signup has been cancelled and deleted. You can sign up again anytime.",
    }


@router.post(
    "/api/auth/complete-profile",
    summary="Step 3: Complete mandatory student academic profile using the scoped onboarding token",
)
def complete_student_profile(
    payload: CompleteStudentProfileRequest,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_onboarding_bearer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Save and validate the verified student's academic profile and direct them to Login.

    Never issues a normal authenticated session; after completion the student signs in via /api/auth/login.
    """
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Profile completion token required.",
        )

    try:
        token_payload = decode_onboarding_token(credentials.credentials)
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    user_pk = token_payload.get("uid")
    inst_pk = token_payload.get("iid")
    user = db.query(UserRecord).filter(UserRecord.id == user_pk, UserRecord.is_active.is_(True)).first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account unavailable.")
    if not user.is_email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email address before completing your profile.",
        )

    membership = (
        db.query(InstitutionMembershipRecord)
        .join(InstitutionRecord, InstitutionRecord.id == InstitutionMembershipRecord.institution_id)
        .filter(
            InstitutionMembershipRecord.user_id == user.id,
            InstitutionMembershipRecord.institution_id == inst_pk,
            InstitutionMembershipRecord.role == InstitutionRole.STUDENT.value,
            InstitutionMembershipRecord.membership_status == MembershipStatus.ACTIVE.value,
            InstitutionRecord.status == InstitutionStatus.ACTIVE.value,
        )
        .first()
    )
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Active student institution membership required.",
        )

    phone = payload.phone_number.strip() if payload.phone_number and payload.phone_number.strip() else None
    if phone and not _PHONE_RE.match(phone):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Please provide a valid phone number (7–20 digits).",
        )

    enrollment = (
        payload.enrollment_number.strip()[:64]
        if payload.enrollment_number and payload.enrollment_number.strip()
        else None
    )
    if enrollment:
        dup_enroll = (
            db.query(StudentProfileRecord)
            .filter(
                StudentProfileRecord.institution_id == membership.institution_id,
                func.lower(StudentProfileRecord.student_identifier) == enrollment.lower(),
                StudentProfileRecord.user_id != user.id,
            )
            .first()
        )
        if dup_enroll is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This enrollment number is already registered in your institution.",
            )

    now = datetime.now(timezone.utc)
    user.full_name = payload.full_name.strip()
    user.updated_at = now

    profile = db.query(StudentProfileRecord).filter(StudentProfileRecord.user_id == user.id).first()
    if profile is None:
        profile = StudentProfileRecord(
            profile_key=f"user:{user.user_id}",
            user_id=user.id,
            institution_id=membership.institution_id,
            full_name=payload.full_name.strip(),
            degree=payload.degree.strip(),
            branch=payload.branch.strip(),
            graduation_year=payload.graduation_year,
            cgpa=payload.cgpa,
            active_backlogs=payload.active_backlogs,
            phone_number=phone,
            student_identifier=enrollment,
            is_completed=True,
        )
        db.add(profile)
    else:
        profile.full_name = payload.full_name.strip()
        profile.degree = payload.degree.strip()
        profile.branch = payload.branch.strip()
        profile.graduation_year = payload.graduation_year
        profile.cgpa = payload.cgpa
        profile.active_backlogs = payload.active_backlogs
        profile.phone_number = phone
        if enrollment is not None:
            profile.student_identifier = enrollment
        profile.is_completed = True
        profile.updated_at = now

    try:
        db.flush()
        recalculate_notices_for_profile(
            db,
            profile,
            scope_key=profile.profile_key,
            user_id=user.id,
            institution_id=membership.institution_id,
        )
        db.commit()
        db.refresh(profile)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This enrollment number is already registered in your institution.",
        ) from None
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not save student profile.",
        ) from None

    log_auth_event(
        "student_profile_completed",
        outcome="success",
        user_id=user.id,
        institution_id=membership.institution_id,
        role=membership.role,
    )

    return {
        "status": "profile_completed",
        "next_step": "login",
        "email": user.email,
        "message": "Profile completed successfully. Please sign in to access PlacementPilot.",
        "student_profile": {
            "full_name": profile.full_name,
            "degree": profile.degree,
            "branch": profile.branch,
            "graduation_year": profile.graduation_year,
            "cgpa": profile.cgpa,
            "active_backlogs": profile.active_backlogs,
            "phone_number": profile.phone_number,
            "student_identifier": profile.student_identifier,
            "is_completed": profile.is_completed,
        },
    }


# ---------------------------------------------------------------------------
# Controlled Placement Officer Onboarding (Invitation-Only)
# ---------------------------------------------------------------------------


@router.post(
    "/api/auth/invitations/accept",
    status_code=status.HTTP_201_CREATED,
    summary="Accept a controlled institution invitation to activate a Placement Officer account",
)
def accept_officer_invitation(
    payload: OfficerInviteAcceptRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        auth_rate_limiter.check_and_record("invite_accept", _client_ip(request))
        validate_password_strength(payload.password)
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    token_digest = hash_token(payload.invitation_token.strip())
    inv = (
        db.query(OfficerInvitationRecord)
        .filter(OfficerInvitationRecord.token_hash == token_digest)
        .first()
    )
    now = datetime.now(timezone.utc)
    if inv is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This officer invitation token is invalid. Verify the token or contact your institution's authorized Placement Officer.",
        )
    if inv.accepted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This officer invitation has already been accepted and cannot be reused. If you already have a Placement Officer account, please sign in instead.",
        )
    if inv.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This officer invitation has been revoked and cannot be reused. Contact your institution's authorized Placement Officer for a new invitation, or sign in if your account is already active.",
        )
    exp = inv.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp <= now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This officer invitation has expired and cannot be reused. Contact your institution's authorized Placement Officer for a new invitation, or sign in if your account is already active.",
        )

    institution = (
        db.query(InstitutionRecord)
        .filter(
            InstitutionRecord.id == inv.institution_id,
            InstitutionRecord.status == InstitutionStatus.ACTIVE.value,
        )
        .first()
    )
    if institution is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Target institution is inactive or unavailable.",
        )

    existing_user = db.query(UserRecord).filter(UserRecord.email == inv.invited_email).first()
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account already exists for this invited email.",
        )

    user = UserRecord(
        user_id=str(uuid4()),
        full_name=payload.full_name.strip(),
        email=inv.invited_email,
        password_hash=hash_password(payload.password),
        is_active=True,
        is_email_verified=True,
        last_login_at=now,
    )
    try:
        db.add(user)
        db.flush()
        membership = InstitutionMembershipRecord(
            user_id=user.id,
            institution_id=institution.id,
            role=inv.role,
            membership_status=MembershipStatus.ACTIVE.value,
        )
        db.add(membership)
        inv.accepted_at = now
        db.flush()

        auth_body = _issue_session_and_tokens(
            db,
            request=request,
            response=response,
            user=user,
            institution=institution,
            membership=membership,
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not complete officer onboarding.",
        ) from None

    log_auth_event(
        "officer_invitation_accepted",
        outcome="success",
        user_id=user.id,
        institution_id=institution.id,
        role=membership.role,
    )
    return auth_body


# ---------------------------------------------------------------------------
# Login, Refresh Rotation, Logout, Me
# ---------------------------------------------------------------------------


@router.post(
    "/api/auth/login",
    summary="Authenticate a student or placement officer and issue short-lived JWT + HttpOnly refresh cookie",
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    client_ip = _client_ip(request)
    try:
        auth_rate_limiter.check_and_record("login", client_ip)
        email = normalize_email(payload.email)
    except AuthSecurityError as exc:
        if exc.code == "RATE_LIMITED":
            raise HTTPException(status_code=429, detail=exc.message) from None
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        ) from None

    user = db.query(UserRecord).filter(UserRecord.email == email).first()
    now = datetime.now(timezone.utc)

    if user is None:
        log_auth_event("login", outcome="denied", detail="unknown_email")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if not user.is_active:
        log_auth_event("login", outcome="denied", user_id=user.id, detail="inactive_account")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account has been deactivated.",
        )

    if user.locked_until is not None:
        locked_until = user.locked_until
        if locked_until.tzinfo is None:
            locked_until = locked_until.replace(tzinfo=timezone.utc)
        if locked_until > now:
            log_auth_event("login", outcome="denied", user_id=user.id, detail="account_locked")
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Account temporarily locked due to repeated failed login attempts. Try again later.",
            )

    if not verify_password(payload.password, user.password_hash):
        user.failed_login_attempts = int(user.failed_login_attempts or 0) + 1
        if user.failed_login_attempts >= _MAX_FAILED_LOGINS:
            user.locked_until = now + timedelta(minutes=_LOCKOUT_MINUTES)
        db.commit()
        log_auth_event("login", outcome="denied", user_id=user.id, detail="bad_password")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    # Resolve active membership (optionally matching requested institution_code)
    memberships = (
        db.query(InstitutionMembershipRecord)
        .join(InstitutionRecord, InstitutionRecord.id == InstitutionMembershipRecord.institution_id)
        .filter(
            InstitutionMembershipRecord.user_id == user.id,
            InstitutionMembershipRecord.membership_status == MembershipStatus.ACTIVE.value,
            InstitutionRecord.status == InstitutionStatus.ACTIVE.value,
        )
        .all()
    )
    if not memberships:
        log_auth_event("login", outcome="denied", user_id=user.id, detail="no_active_membership")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No active institution membership found for this account.",
        )

    chosen_membership = memberships[0]
    if payload.institution_code:
        wanted = payload.institution_code.strip().upper()
        matched = [m for m in memberships if m.institution.institution_code == wanted]
        if not matched:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have an active membership in the requested institution.",
            )
        chosen_membership = matched[0]

    # Gate 1: Require verified email before issuing any authenticated session
    if not user.is_email_verified:
        log_auth_event(
            "login",
            outcome="denied",
            user_id=user.id,
            institution_id=chosen_membership.institution_id,
            role=chosen_membership.role,
            detail="email_not_verified",
        )
        detail_payload: Dict[str, Any] = {
            "code": "EMAIL_NOT_VERIFIED",
            "message": "Please verify your email address with the 6-digit OTP before signing in.",
            "email": user.email,
        }
        # Student proved knowledge of email + password: issue scoped pending cancellation token
        # so they can also cancel/delete their own incomplete pending signup if desired.
        if chosen_membership.role == InstitutionRole.STUDENT.value and user.last_login_at is None:
            pending_prof = (
                db.query(StudentProfileRecord)
                .filter(StudentProfileRecord.user_id == user.id)
                .first()
            )
            if pending_prof is None or not pending_prof.is_completed:
                pending_tok, pending_exp = create_pending_signup_cancel_token(
                    user_uuid=user.user_id,
                    user_pk=user.id,
                    institution_pk=chosen_membership.institution_id,
                    email=user.email,
                )
                detail_payload["pending_signup_token"] = pending_tok
                detail_payload["pending_signup_token_expires_in"] = pending_exp
                # Surface remaining OTP validity / resend cooldown cleanly for the UI
                if user.email_otp_expires_at is not None:
                    otp_exp = user.email_otp_expires_at
                    if otp_exp.tzinfo is None:
                        otp_exp = otp_exp.replace(tzinfo=timezone.utc)
                    detail_payload["otp_seconds_remaining"] = max(
                        0, int((otp_exp - now).total_seconds())
                    )
                if user.email_otp_last_sent_at is not None:
                    last_sent = user.email_otp_last_sent_at
                    if last_sent.tzinfo is None:
                        last_sent = last_sent.replace(tzinfo=timezone.utc)
                    cd_rem = int(_OTP_RESEND_COOLDOWN_SECONDS - (now - last_sent).total_seconds())
                    detail_payload["resend_cooldown_seconds"] = max(0, cd_rem)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=detail_payload,
        )

    # Gate 2: Students must complete their mandatory academic profile before dashboard login
    if chosen_membership.role == InstitutionRole.STUDENT.value:
        profile = (
            db.query(StudentProfileRecord)
            .filter(StudentProfileRecord.user_id == user.id)
            .first()
        )
        if profile is None or not profile.is_completed:
            onboarding_token, expires_in = create_onboarding_token(
                user_uuid=user.user_id,
                user_pk=user.id,
                institution_pk=chosen_membership.institution_id,
            )
            log_auth_event(
                "login",
                outcome="denied",
                user_id=user.id,
                institution_id=chosen_membership.institution_id,
                role=chosen_membership.role,
                detail="profile_incomplete",
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "PROFILE_INCOMPLETE",
                    "message": "Please complete your student profile before signing in.",
                    "email": user.email,
                    "full_name": user.full_name,
                    "institution": {
                        "institution_id": chosen_membership.institution.institution_id,
                        "institution_name": chosen_membership.institution.institution_name,
                        "institution_code": chosen_membership.institution.institution_code,
                    },
                    "onboarding_token": onboarding_token,
                    "expires_in": expires_in,
                },
            )

    user.failed_login_attempts = 0
    user.locked_until = None
    user.last_login_at = now

    try:
        auth_body = _issue_session_and_tokens(
            db,
            request=request,
            response=response,
            user=user,
            institution=chosen_membership.institution,
            membership=chosen_membership,
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not establish authentication session.",
        ) from None

    log_auth_event(
        "login",
        outcome="success",
        user_id=user.id,
        institution_id=chosen_membership.institution_id,
        role=chosen_membership.role,
    )
    return auth_body


@router.post(
    "/api/auth/refresh",
    summary="Rotate refresh session cookie and issue a new short-lived access token",
)
def refresh_session(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    if not raw_refresh:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No active refresh session found.",
        )
    _verify_csrf_for_cookie_request(request)

    now = datetime.now(timezone.utc)
    sess = (
        db.query(RefreshSessionRecord)
        .filter(RefreshSessionRecord.refresh_token_hash == hash_token(raw_refresh))
        .first()
    )
    if sess is None:
        _clear_auth_cookies(response)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh session.",
        )

    # Reuse detection: if a rotated/revoked token is replayed, revoke the entire token family!
    if sess.revoked_at is not None:
        db.query(RefreshSessionRecord).filter(
            RefreshSessionRecord.token_family_id == sess.token_family_id,
            RefreshSessionRecord.revoked_at.is_(None),
        ).update({"revoked_at": now}, synchronize_session=False)
        db.commit()
        _clear_auth_cookies(response)
        log_auth_event(
            "refresh_token_reuse_detected",
            outcome="denied",
            user_id=sess.user_id,
            institution_id=sess.institution_id,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session revoked due to security check. Please sign in again.",
        )

    exp = sess.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp <= now:
        sess.revoked_at = now
        db.commit()
        _clear_auth_cookies(response)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh session expired. Please sign in again.",
        )

    user = db.query(UserRecord).filter(UserRecord.id == sess.user_id, UserRecord.is_active.is_(True)).first()
    membership = (
        db.query(InstitutionMembershipRecord)
        .filter(
            InstitutionMembershipRecord.user_id == sess.user_id,
            InstitutionMembershipRecord.institution_id == sess.institution_id,
            InstitutionMembershipRecord.membership_status == MembershipStatus.ACTIVE.value,
        )
        .first()
    )
    institution = (
        db.query(InstitutionRecord)
        .filter(
            InstitutionRecord.id == sess.institution_id,
            InstitutionRecord.status == InstitutionStatus.ACTIVE.value,
        )
        .first()
    )
    if user is None or membership is None or institution is None:
        sess.revoked_at = now
        db.commit()
        _clear_auth_cookies(response)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account or institution membership is no longer active.",
        )

    # Rotate refresh token cleanly
    sess.revoked_at = now
    auth_body = _issue_session_and_tokens(
        db,
        request=request,
        response=response,
        user=user,
        institution=institution,
        membership=membership,
        token_family_id=sess.token_family_id,
    )
    # Link replaced_by_session_id
    newest = (
        db.query(RefreshSessionRecord)
        .filter(
            RefreshSessionRecord.token_family_id == sess.token_family_id,
            RefreshSessionRecord.revoked_at.is_(None),
        )
        .order_by(RefreshSessionRecord.id.desc())
        .first()
    )
    if newest is not None:
        sess.replaced_by_session_id = newest.session_id
    db.commit()

    log_auth_event(
        "session_refresh",
        outcome="success",
        user_id=user.id,
        institution_id=institution.id,
        role=membership.role,
    )
    return auth_body


@router.post(
    "/api/auth/logout",
    summary="Revoke current refresh session and clear authentication cookies",
)
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    now = datetime.now(timezone.utc)
    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    if raw_refresh:
        _verify_csrf_for_cookie_request(request)
        sess = (
            db.query(RefreshSessionRecord)
            .filter(RefreshSessionRecord.refresh_token_hash == hash_token(raw_refresh))
            .first()
        )
        if sess is not None:
            db.query(RefreshSessionRecord).filter(
                RefreshSessionRecord.token_family_id == sess.token_family_id,
                RefreshSessionRecord.revoked_at.is_(None),
            ).update({"revoked_at": now}, synchronize_session=False)
            db.commit()
            log_auth_event("logout", outcome="success", user_id=sess.user_id, institution_id=sess.institution_id)
    _clear_auth_cookies(response)
    return {"status": "logged_out"}


@router.get(
    "/api/auth/me",
    summary="Return the currently authenticated user, institution, and role",
)
def get_me(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    profile = (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.user_id == auth.user_id)
        .first()
        if auth.is_student
        else None
    )
    return _serialize_auth_identity(auth.user, auth.institution, auth.membership, profile)


# ---------------------------------------------------------------------------
# Password Management, Email Verification & Account Deactivation
# ---------------------------------------------------------------------------


@router.post(
    "/api/auth/password/change",
    summary="Change password for the currently authenticated user",
)
def change_password(
    payload: PasswordChangeRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    if not verify_password(payload.current_password, auth.user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect.",
        )
    try:
        validate_password_strength(payload.new_password)
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    now = datetime.now(timezone.utc)
    auth.user.password_hash = hash_password(payload.new_password)
    auth.user.updated_at = now
    # Revoke other sessions so stolen sessions cannot persist after password change
    q = db.query(RefreshSessionRecord).filter(
        RefreshSessionRecord.user_id == auth.user_id,
        RefreshSessionRecord.revoked_at.is_(None),
    )
    if auth.session_id:
        q = q.filter(RefreshSessionRecord.session_id != auth.session_id)
    q.update({"revoked_at": now}, synchronize_session=False)
    db.commit()
    log_auth_event("password_change", outcome="success", user_id=auth.user_id, institution_id=auth.institution_id, role=auth.role)
    return {"status": "password_updated"}


def _hash_password_reset_otp(user_id: int, nonce: str, otp_code: str) -> str:
    """Compute a domain-separated, per-record salted SHA-256 hash of a 6-digit reset OTP."""
    return hash_token(f"pwd_otp:{user_id}:{nonce}:{otp_code}")


@router.post(
    "/api/auth/password/forgot",
    summary="Step 1: Issue a 6-digit password reset OTP for any active student or placement officer without account enumeration",
)
def forgot_password(
    payload: PasswordForgotRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        auth_rate_limiter.check_and_record("password_forgot", _client_ip(request))
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    generic_resp: Dict[str, Any] = {
        "status": "accepted",
        "otp_expires_in_seconds": _OTP_EXPIRY_MINUTES * 60,
        "resend_cooldown_seconds": _OTP_RESEND_COOLDOWN_SECONDS,
        "message": "If an active account matches that email address, a 6-digit password reset code has been sent.",
    }
    try:
        email = normalize_email(payload.email)
    except AuthSecurityError:
        return generic_resp

    # Unified lookup for ALL active accounts (Students, Placement Officers, Institution Admins).
    # Intentionally never checks or modifies OfficerInvitationRecord.
    user = (
        db.query(UserRecord)
        .filter(UserRecord.email == email, UserRecord.is_active.is_(True))
        .first()
    )
    if user is None:
        # Mirror the 60-second resend cooldown for unknown emails so repeated requests
        # cannot be used to enumerate whether an email exists.
        try:
            auth_rate_limiter.check_and_record(
                "password_forgot_unknown_cooldown",
                email,
                max_attempts=1,
                window_seconds=_OTP_RESEND_COOLDOWN_SECONDS,
            )
        except AuthSecurityError:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Please wait at least 60 seconds before requesting another password reset code.",
            ) from None
        log_auth_event("password_forgot", outcome="ignored", detail="no_matching_active_user")
        return generic_resp

    now = datetime.now(timezone.utc)

    # Durable server-side 60-second resend cooldown backed by PostgreSQL
    latest_otp = (
        db.query(PasswordResetTokenRecord)
        .filter(
            PasswordResetTokenRecord.user_id == user.id,
            PasswordResetTokenRecord.token_type == _PASSWORD_RESET_OTP_TYPE,
        )
        .order_by(PasswordResetTokenRecord.created_at.desc(), PasswordResetTokenRecord.id.desc())
        .first()
    )
    if latest_otp is not None and latest_otp.created_at is not None:
        last_sent = latest_otp.created_at
        if last_sent.tzinfo is None:
            last_sent = last_sent.replace(tzinfo=timezone.utc)
        elapsed = (now - last_sent).total_seconds()
        if elapsed < _OTP_RESEND_COOLDOWN_SECONDS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Please wait at least 60 seconds before requesting another password reset code.",
            )

    # Enforce per-account resend cap within sliding 15-minute window
    window_cutoff = now - timedelta(minutes=_OTP_RESEND_WINDOW_MINUTES)
    recent_count = (
        db.query(func.count(PasswordResetTokenRecord.id))
        .filter(
            PasswordResetTokenRecord.user_id == user.id,
            PasswordResetTokenRecord.token_type == _PASSWORD_RESET_OTP_TYPE,
            PasswordResetTokenRecord.created_at >= window_cutoff,
        )
        .scalar()
        or 0
    )
    if int(recent_count) >= _OTP_MAX_RESENDS_PER_WINDOW:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many password reset requests. Please try again later.",
        )

    # Invalidate any previously active reset OTPs or reset sessions atomically with the new OTP
    db.query(PasswordResetTokenRecord).filter(
        PasswordResetTokenRecord.user_id == user.id,
        PasswordResetTokenRecord.used_at.is_(None),
    ).update({"used_at": now}, synchronize_session=False)

    otp_code = generate_numeric_otp(6)
    nonce = secrets.token_hex(16)
    reset_record = PasswordResetTokenRecord(
        user_id=user.id,
        token_type=_PASSWORD_RESET_OTP_TYPE,
        token_hash=_hash_password_reset_otp(user.id, nonce, otp_code),
        nonce=nonce,
        attempts=0,
        expires_at=now + timedelta(minutes=_OTP_EXPIRY_MINUTES),
        created_at=now,
    )
    db.add(reset_record)
    db.flush()

    try:
        delivery = send_password_reset_otp_email(
            to_email=user.email,
            full_name=user.full_name,
            otp_code=otp_code,
            expires_minutes=_OTP_EXPIRY_MINUTES,
        )
    except Exception:
        db.rollback()
        log_auth_event(
            "password_forgot_delivery_failed",
            outcome="error",
            user_id=user.id,
            detail="provider=unexpected_exception",
        )
        return generic_resp

    if delivery.error or (delivery.delivery_mode == "live" and not delivery.sent_remotely):
        db.rollback()
        log_auth_event(
            "password_forgot_delivery_failed",
            outcome="error",
            user_id=user.id,
            detail=f"provider={delivery.provider} code={delivery.error_code or 'delivery_failed'}",
        )
        # Preserve anti-enumeration: return identical generic response without leaving
        # an unusable active OTP committed in PostgreSQL.
        return generic_resp

    db.commit()
    log_auth_event(
        "password_forgot",
        outcome="issued",
        user_id=user.id,
        detail=f"email_provider={delivery.provider} sent_remotely={delivery.sent_remotely}",
    )

    # Never expose OTP codes or reset tokens in API responses, logs, or error messages.
    return generic_resp


@router.post(
    "/api/auth/password/verify-otp",
    summary="Step 2: Verify 6-digit password reset OTP and issue a narrowly-scoped single-use reset authorization",
)
def verify_password_reset_otp(
    payload: PasswordResetOtpVerifyRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        auth_rate_limiter.check_and_record("password_otp_verify", _client_ip(request))
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    try:
        email = normalize_email(payload.email)
    except AuthSecurityError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification code.",
        ) from None

    user = (
        db.query(UserRecord)
        .filter(UserRecord.email == email, UserRecord.is_active.is_(True))
        .first()
    )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification code.",
        )

    rec = (
        db.query(PasswordResetTokenRecord)
        .filter(
            PasswordResetTokenRecord.user_id == user.id,
            PasswordResetTokenRecord.token_type == _PASSWORD_RESET_OTP_TYPE,
        )
        .order_by(PasswordResetTokenRecord.created_at.desc(), PasswordResetTokenRecord.id.desc())
        .first()
    )
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification code.",
        )

    now = datetime.now(timezone.utc)
    if rec.used_at is not None:
        if int(rec.attempts or 0) >= _OTP_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": "OTP_MAX_ATTEMPTS",
                    "message": "Maximum verification attempts reached. Please request a new OTP.",
                },
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification code. Please request a new OTP.",
        )

    exp = rec.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp <= now:
        rec.used_at = now
        db.commit()
        log_auth_event("password_reset_otp_verify", outcome="denied", user_id=user.id, detail="otp_expired")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "OTP_EXPIRED",
                "message": "Your verification code has expired. Please request a new OTP.",
            },
        )

    if int(rec.attempts or 0) >= _OTP_MAX_ATTEMPTS:
        rec.used_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "OTP_MAX_ATTEMPTS",
                "message": "Maximum verification attempts reached. Please request a new OTP.",
            },
        )

    submitted_hash = _hash_password_reset_otp(user.id, rec.nonce or "", payload.otp.strip())
    if not secrets.compare_digest(submitted_hash, rec.token_hash):
        rec.attempts = int(rec.attempts or 0) + 1
        remaining = max(0, _OTP_MAX_ATTEMPTS - rec.attempts)
        if remaining == 0:
            rec.used_at = now
        db.commit()
        log_auth_event("password_reset_otp_verify", outcome="denied", user_id=user.id, detail="wrong_otp")
        if remaining == 0:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": "OTP_MAX_ATTEMPTS",
                    "message": "Incorrect verification code. Maximum attempts exceeded; please request a new OTP.",
                },
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "INVALID_OTP",
                "message": f"Incorrect verification code. {remaining} attempt(s) remaining.",
            },
        )

    # Mark OTP consumed immediately (strictly single-use) and issue a narrowly-scoped
    # short-lived reset authorization backed by a single-use server record.
    rec.used_at = now
    db.query(PasswordResetTokenRecord).filter(
        PasswordResetTokenRecord.user_id == user.id,
        PasswordResetTokenRecord.token_type == _PASSWORD_RESET_AUTH_TYPE,
        PasswordResetTokenRecord.used_at.is_(None),
    ).update({"used_at": now}, synchronize_session=False)

    jti = generate_opaque_token(32)
    auth_rec = PasswordResetTokenRecord(
        user_id=user.id,
        token_type=_PASSWORD_RESET_AUTH_TYPE,
        token_hash=hash_token(jti),
        attempts=0,
        expires_at=now + timedelta(minutes=_PASSWORD_RESET_AUTH_EXPIRY_MINUTES),
        created_at=now,
    )
    db.add(auth_rec)
    reset_jwt, expires_in = create_password_reset_token(
        user_uuid=user.user_id,
        user_pk=user.id,
        jti=jti,
        expires_minutes=_PASSWORD_RESET_AUTH_EXPIRY_MINUTES,
    )
    db.commit()

    log_auth_event("password_reset_otp_verify", outcome="success", user_id=user.id)
    return {
        "status": "otp_verified",
        "password_reset_token": reset_jwt,
        "expires_in": expires_in,
        "message": "Verification code confirmed. You may now set your new password.",
    }


@router.post(
    "/api/auth/password/reset",
    summary="Step 3: Complete password reset using a narrowly-scoped post-OTP reset authorization",
)
def reset_password(
    payload: PasswordResetRequest,
    request: Request,
    response: Response,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_onboarding_bearer),
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    try:
        auth_rate_limiter.check_and_record("password_reset", _client_ip(request))
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    if payload.confirm_password is not None and payload.new_password != payload.confirm_password:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="New password and confirm password do not match.",
        )

    try:
        validate_password_strength(payload.new_password)
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    raw_token = (
        credentials.credentials.strip()
        if credentials is not None and credentials.credentials
        else (payload.token.strip() if payload.token else "")
    )
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password reset authorization is required. Please verify your email OTP first.",
        )

    try:
        decoded = decode_password_reset_token(raw_token)
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    uid = decoded.get("uid")
    sub = decoded.get("sub")
    jti = decoded.get("jti")
    if not isinstance(uid, int) or not sub or not jti:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid password reset authorization token.",
        )

    now = datetime.now(timezone.utc)
    rec = (
        db.query(PasswordResetTokenRecord)
        .filter(
            PasswordResetTokenRecord.user_id == uid,
            PasswordResetTokenRecord.token_type == _PASSWORD_RESET_AUTH_TYPE,
            PasswordResetTokenRecord.token_hash == hash_token(str(jti)),
        )
        .first()
    )
    if rec is None or rec.used_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password reset session is invalid or has already been used. Please request a new OTP.",
        )

    exp = rec.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp <= now:
        rec.used_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password reset session has expired. Please request a new OTP.",
        )

    user = (
        db.query(UserRecord)
        .filter(
            UserRecord.id == uid,
            UserRecord.user_id == str(sub),
            UserRecord.is_active.is_(True),
        )
        .first()
    )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password reset session is invalid.",
        )

    user.password_hash = hash_password(payload.new_password)
    user.failed_login_attempts = 0
    user.locked_until = None
    user.updated_at = now
    rec.used_at = now
    # Invalidate any remaining unused password-reset OTPs/tokens for this user
    db.query(PasswordResetTokenRecord).filter(
        PasswordResetTokenRecord.user_id == user.id,
        PasswordResetTokenRecord.used_at.is_(None),
    ).update({"used_at": now}, synchronize_session=False)
    # Revoke ALL existing refresh sessions on password reset
    db.query(RefreshSessionRecord).filter(
        RefreshSessionRecord.user_id == user.id,
        RefreshSessionRecord.revoked_at.is_(None),
    ).update({"revoked_at": now}, synchronize_session=False)
    db.commit()
    _clear_auth_cookies(response)
    log_auth_event("password_reset", outcome="success", user_id=user.id)
    return {
        "status": "password_reset_complete",
        "message": "Your password has been updated. Please sign in with your new password.",
    }


@router.post(
    "/api/auth/email/verify",
    summary="Verify a user's email address using an issued verification token",
)
def verify_email(
    payload: EmailVerifyRequest,
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    now = datetime.now(timezone.utc)
    user = (
        db.query(UserRecord)
        .filter(UserRecord.email_verification_token_hash == hash_token(payload.token.strip()))
        .first()
    )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email verification token is invalid.",
        )
    if user.email_verification_expires_at is not None:
        exp = user.email_verification_expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= now:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email verification token has expired.",
            )
    user.is_email_verified = True
    user.email_verification_token_hash = None
    user.email_verification_expires_at = None
    db.commit()
    log_auth_event("email_verified", outcome="success", user_id=user.id)
    return {"status": "email_verified"}


@router.post(
    "/api/auth/account/deactivate",
    summary="Deactivate the authenticated user's account and revoke all active sessions",
)
def deactivate_account(
    payload: AccountDeactivateRequest,
    response: Response,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    if not verify_password(payload.password, auth.user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password confirmation failed.",
        )
    now = datetime.now(timezone.utc)
    auth.user.is_active = False
    auth.user.updated_at = now
    db.query(RefreshSessionRecord).filter(
        RefreshSessionRecord.user_id == auth.user_id,
        RefreshSessionRecord.revoked_at.is_(None),
    ).update({"revoked_at": now}, synchronize_session=False)
    db.commit()
    _clear_auth_cookies(response)
    log_auth_event(
        "account_deactivated",
        outcome="success",
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        role=auth.role,
    )
    return {"status": "deactivated"}


# ---------------------------------------------------------------------------
# Controlled Placement Officer Invitations (Officer-Only, Same-Institution)
# ---------------------------------------------------------------------------


@router.post(
    "/api/officer/invitations",
    status_code=status.HTTP_201_CREATED,
    summary="Issue an institution-scoped one-time invitation token for a new Placement Officer",
)
def create_officer_invitation(
    payload: OfficerInviteCreateRequest,
    request: Request,
    auth: AuthContext = Depends(require_placement_officer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        auth_rate_limiter.check_and_record("officer_invite_create", f"{auth.user_id}:{_client_ip(request)}")
        invited_email = normalize_email(payload.email)
    except AuthSecurityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    existing_user = db.query(UserRecord).filter(UserRecord.email == invited_email).first()
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email address already exists.",
        )

    raw_token = generate_opaque_token(32)
    now = datetime.now(timezone.utc)
    inv = OfficerInvitationRecord(
        invitation_id=str(uuid4()),
        institution_id=auth.institution_id,
        invited_email=invited_email,
        role=InstitutionRole.PLACEMENT_OFFICER.value,
        token_hash=hash_token(raw_token),
        invited_by_user_id=auth.user_id,
        expires_at=now + timedelta(days=payload.expires_days),
    )
    db.add(inv)
    db.commit()
    db.refresh(inv)
    # Never log the raw invitation token
    log_auth_event(
        "officer_invitation_created",
        outcome="success",
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        role=auth.role,
        detail=f"invitation_id={inv.invitation_id} expires_days={payload.expires_days}",
    )
    # Raw token is returned ONLY once at creation time; database stores only SHA-256 hash
    return {
        "invitation_id": inv.invitation_id,
        "invited_email": inv.invited_email,
        "role": inv.role,
        "status": "pending",
        "institution_code": auth.institution.institution_code,
        "institution_name": auth.institution.institution_name,
        "expires_at": inv.expires_at.isoformat(),
        "created_at": inv.created_at.isoformat() if inv.created_at else now.isoformat(),
        "invitation_token": raw_token,
    }


@router.get(
    "/api/officer/invitations",
    summary="List Placement Officer invitations belonging to the officer's institution (never exposes tokens)",
)
def list_officer_invitations(
    auth: AuthContext = Depends(require_placement_officer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    rows = (
        db.query(OfficerInvitationRecord, UserRecord.full_name)
        .outerjoin(UserRecord, UserRecord.id == OfficerInvitationRecord.invited_by_user_id)
        .filter(OfficerInvitationRecord.institution_id == auth.institution_id)
        .order_by(OfficerInvitationRecord.created_at.desc())
        .limit(50)
        .all()
    )
    now = datetime.now(timezone.utc)
    items: List[Dict[str, Any]] = []
    for r, inviter_name in rows:
        exp = r.expires_at
        if exp is not None and exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        is_expired = bool(exp is not None and exp <= now)
        if r.accepted_at is not None:
            inv_status = "accepted"
        elif r.revoked_at is not None:
            inv_status = "revoked"
        elif is_expired:
            inv_status = "expired"
        else:
            inv_status = "pending"
        items.append(
            {
                "invitation_id": r.invitation_id,
                "invited_email": r.invited_email,
                "role": r.role,
                "status": inv_status,
                "is_expired": is_expired,
                "invited_by_name": inviter_name or "Institution Bootstrap",
                "expires_at": r.expires_at.isoformat() if r.expires_at else None,
                "accepted_at": r.accepted_at.isoformat() if r.accepted_at else None,
                "revoked_at": r.revoked_at.isoformat() if r.revoked_at else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    return {
        "total": len(items),
        "items": items,
    }


@router.post(
    "/api/officer/invitations/{invitation_id}/revoke",
    summary="Revoke a pending Placement Officer invitation within the officer's own institution",
)
def revoke_officer_invitation(
    invitation_id: str,
    auth: AuthContext = Depends(require_placement_officer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    inv = (
        db.query(OfficerInvitationRecord)
        .filter(
            OfficerInvitationRecord.invitation_id == invitation_id,
            OfficerInvitationRecord.institution_id == auth.institution_id,
        )
        .first()
    )
    if inv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invitation not found in your institution.",
        )
    if inv.accepted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This invitation has already been accepted and cannot be revoked.",
        )
    if inv.revoked_at is not None:
        return {
            "invitation_id": inv.invitation_id,
            "status": "revoked",
            "revoked_at": inv.revoked_at.isoformat(),
        }

    now = datetime.now(timezone.utc)
    inv.revoked_at = now
    db.commit()
    log_auth_event(
        "officer_invitation_revoked",
        outcome="success",
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        role=auth.role,
        detail=f"invitation_id={inv.invitation_id}",
    )
    return {
        "invitation_id": inv.invitation_id,
        "invited_email": inv.invited_email,
        "status": "revoked",
        "revoked_at": now.isoformat(),
    }
