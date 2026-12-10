"""Core authentication, Argon2id password hashing, HS256 JWT tokens, CSRF helpers, and rate limiting.

Security invariants:
- Never stores or logs plain-text passwords, password hashes, raw tokens, or secrets.
- Uses Argon2id via argon2-cffi for password hashing.
- Uses cryptographically secure opaque tokens stored only as SHA-256 hashes in PostgreSQL.
- In production, refuses to issue or verify JWTs if AUTH_SECRET_KEY is missing.
"""

import hashlib
import logging
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, Optional, Tuple

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from email_validator import EmailNotValidError, validate_email

from app.core.config import get_settings

logger = logging.getLogger("placementpilot.auth")

# OWASP Password Storage Cheat Sheet memory-safe Argon2id profile (9 MiB, t=4, p=1)
_PASSWORD_HASHER = PasswordHasher(time_cost=4, memory_cost=9216, parallelism=1)
_EPHEMERAL_DEV_SECRET_LOCK = threading.Lock()
_EPHEMERAL_DEV_SECRET: Optional[str] = None

REFRESH_COOKIE_NAME = "pp_refresh_token"
CSRF_COOKIE_NAME = "pp_csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"

_UPPER_RE = re.compile(r"[A-Z]")
_LOWER_RE = re.compile(r"[a-z]")
_DIGIT_RE = re.compile(r"[0-9]")
_SPECIAL_RE = re.compile(r"[^A-Za-z0-9]")


class AuthSecurityError(Exception):
    """Sanitized authentication/validation exception."""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def normalize_email(raw_email: str) -> str:
    """Validate and normalize an email address to lowercase."""
    candidate = (raw_email or "").strip()
    if not candidate:
        raise AuthSecurityError("INVALID_EMAIL", "A valid email address is required.", status_code=422)
    try:
        info = validate_email(candidate, check_deliverability=False)
        return info.normalized.lower()
    except EmailNotValidError:
        raise AuthSecurityError("INVALID_EMAIL", "Please provide a valid email address.", status_code=422) from None


def validate_password_strength(password: str) -> None:
    """Enforce strong password requirements."""
    if not isinstance(password, str) or len(password) < 8:
        raise AuthSecurityError(
            "WEAK_PASSWORD",
            "Password must be at least 8 characters long.",
            status_code=422,
        )
    if len(password) > 128:
        raise AuthSecurityError(
            "WEAK_PASSWORD",
            "Password must not exceed 128 characters.",
            status_code=422,
        )
    if not (
        _UPPER_RE.search(password)
        and _LOWER_RE.search(password)
        and _DIGIT_RE.search(password)
        and _SPECIAL_RE.search(password)
    ):
        raise AuthSecurityError(
            "WEAK_PASSWORD",
            "Password must include uppercase, lowercase, a number, and a special character.",
            status_code=422,
        )


def hash_password(password: str) -> str:
    """Hash a plain-text password using Argon2id."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a password against its stored Argon2id hash."""
    if not password or not password_hash:
        return False
    try:
        return bool(_PASSWORD_HASHER.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def generate_opaque_token(nbytes: int = 36) -> str:
    """Generate a cryptographically secure URL-safe random token."""
    return secrets.token_urlsafe(nbytes)


def generate_numeric_otp(length: int = 6) -> str:
    """Generate a cryptographically secure zero-padded numeric OTP (default 6 digits)."""
    upper = 10 ** length
    return f"{secrets.randbelow(upper):0{length}d}"


def hash_token(raw_token: str) -> str:
    """Hash a raw opaque token using SHA-256 for database storage."""
    return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()


def _get_jwt_signing_key() -> str:
    """Return the configured AUTH_SECRET_KEY or an ephemeral in-memory dev secret."""
    global _EPHEMERAL_DEV_SECRET
    settings = get_settings()
    if settings.auth_secret_key is not None:
        val = settings.auth_secret_key.get_secret_value().strip()
        if val:
            return val

    if settings.environment.strip().lower() == "production":
        raise AuthSecurityError(
            "AUTH_MISCONFIGURED",
            "Authentication service is not properly configured.",
            status_code=503,
        )

    with _EPHEMERAL_DEV_SECRET_LOCK:
        if _EPHEMERAL_DEV_SECRET is None:
            _EPHEMERAL_DEV_SECRET = secrets.token_urlsafe(48)
            logger.warning(
                "AUTH_SECRET_KEY is not set; using an ephemeral per-process secret in non-production mode."
            )
        return _EPHEMERAL_DEV_SECRET


def create_access_token(
    *,
    user_uuid: str,
    user_pk: int,
    institution_pk: int,
    institution_uuid: str,
    role: str,
    session_id: Optional[str] = None,
    expires_minutes: Optional[int] = None,
) -> Tuple[str, int]:
    """Create a short-lived signed HS256 JWT access token. Returns (token, expires_in_seconds)."""
    settings = get_settings()
    ttl_min = expires_minutes if expires_minutes is not None else settings.jwt_access_token_expire_minutes
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=ttl_min)
    payload: Dict[str, Any] = {
        "sub": user_uuid,
        "uid": user_pk,
        "iid": institution_pk,
        "inst": institution_uuid,
        "role": role,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    if session_id:
        payload["sid"] = session_id
    token = jwt.encode(payload, _get_jwt_signing_key(), algorithm="HS256")
    return token, int(ttl_min * 60)


def decode_access_token(token: str) -> Dict[str, Any]:
    """Decode and validate an HS256 JWT access token."""
    try:
        payload = jwt.decode(
            token,
            _get_jwt_signing_key(),
            algorithms=["HS256"],
            options={"require": ["sub", "uid", "iid", "role", "type", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError:
        raise AuthSecurityError("TOKEN_EXPIRED", "Session token has expired. Please refresh or sign in again.", status_code=401) from None
    except jwt.InvalidTokenError:
        raise AuthSecurityError("INVALID_TOKEN", "Invalid authentication token.", status_code=401) from None

    if payload.get("type") != "access":
        raise AuthSecurityError("INVALID_TOKEN", "Invalid token type.", status_code=401)
    return payload


def create_onboarding_token(
    *,
    user_uuid: str,
    user_pk: int,
    institution_pk: int,
    expires_minutes: int = 20,
) -> Tuple[str, int]:
    """Create a narrowly-scoped short-lived JWT valid ONLY for POST /api/auth/complete-profile.

    Its `type="onboarding"` claim is explicitly rejected by decode_access_token and
    get_current_auth so it can NEVER access normal authenticated API routes or dashboards.
    """
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=expires_minutes)
    payload: Dict[str, Any] = {
        "sub": user_uuid,
        "uid": user_pk,
        "iid": institution_pk,
        "type": "onboarding",
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, _get_jwt_signing_key(), algorithm="HS256")
    return token, int(expires_minutes * 60)


def decode_onboarding_token(token: str) -> Dict[str, Any]:
    """Decode and validate a scoped onboarding JWT."""
    try:
        payload = jwt.decode(
            token,
            _get_jwt_signing_key(),
            algorithms=["HS256"],
            options={"require": ["sub", "uid", "iid", "type", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError:
        raise AuthSecurityError(
            "ONBOARDING_TOKEN_EXPIRED",
            "Profile completion session expired. Please sign in to resume profile completion.",
            status_code=401,
        ) from None
    except jwt.InvalidTokenError:
        raise AuthSecurityError(
            "INVALID_ONBOARDING_TOKEN",
            "Invalid profile completion token.",
            status_code=401,
        ) from None

    if payload.get("type") != "onboarding":
        raise AuthSecurityError(
            "INVALID_ONBOARDING_TOKEN",
            "Invalid profile completion token type.",
            status_code=401,
        )
    return payload


def create_pending_signup_cancel_token(
    *,
    user_uuid: str,
    user_pk: int,
    institution_pk: int,
    email: str,
    expires_minutes: int = 30,
) -> Tuple[str, int]:
    """Create a narrowly-scoped short-lived JWT valid ONLY for cancelling an unverified pending student signup.

    Its `type="pending_signup_cancel"` claim is explicitly rejected by decode_access_token,
    decode_onboarding_token, and get_current_auth so it can NEVER be used as a login session
    or profile-completion token.
    """
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=expires_minutes)
    payload: Dict[str, Any] = {
        "sub": user_uuid,
        "uid": user_pk,
        "iid": institution_pk,
        "email": email,
        "type": "pending_signup_cancel",
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, _get_jwt_signing_key(), algorithm="HS256")
    return token, int(expires_minutes * 60)


def decode_pending_signup_cancel_token(token: str) -> Dict[str, Any]:
    """Decode and validate a scoped pending-signup cancellation JWT."""
    try:
        payload = jwt.decode(
            token,
            _get_jwt_signing_key(),
            algorithms=["HS256"],
            options={"require": ["sub", "uid", "iid", "email", "type", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError:
        raise AuthSecurityError(
            "PENDING_SIGNUP_TOKEN_EXPIRED",
            "Pending signup session expired. Sign in with your email and password to resume verification or cancel.",
            status_code=401,
        ) from None
    except jwt.InvalidTokenError:
        raise AuthSecurityError(
            "INVALID_PENDING_SIGNUP_TOKEN",
            "Invalid pending signup cancellation token.",
            status_code=401,
        ) from None

    if payload.get("type") != "pending_signup_cancel":
        raise AuthSecurityError(
            "INVALID_PENDING_SIGNUP_TOKEN",
            "Invalid pending signup cancellation token type.",
            status_code=401,
        )
    return payload


def create_password_reset_token(
    *,
    user_uuid: str,
    user_pk: int,
    jti: str,
    expires_minutes: int = 10,
) -> Tuple[str, int]:
    """Create a narrowly-scoped short-lived JWT valid ONLY for POST /api/auth/password/reset.

    Its `type="password_reset"` claim is explicitly rejected by decode_access_token,
    decode_onboarding_token, decode_pending_signup_cancel_token, and get_current_auth
    so it can NEVER grant login or access any authenticated API route.
    """
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=expires_minutes)
    payload: Dict[str, Any] = {
        "sub": user_uuid,
        "uid": user_pk,
        "jti": jti,
        "type": "password_reset",
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, _get_jwt_signing_key(), algorithm="HS256")
    return token, int(expires_minutes * 60)


def decode_password_reset_token(token: str) -> Dict[str, Any]:
    """Decode and validate a scoped post-OTP password-reset authorization JWT."""
    try:
        payload = jwt.decode(
            token,
            _get_jwt_signing_key(),
            algorithms=["HS256"],
            options={"require": ["sub", "uid", "jti", "type", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError:
        raise AuthSecurityError(
            "PASSWORD_RESET_TOKEN_EXPIRED",
            "Password reset session has expired. Please request a new OTP.",
            status_code=400,
        ) from None
    except jwt.InvalidTokenError:
        raise AuthSecurityError(
            "INVALID_PASSWORD_RESET_TOKEN",
            "Invalid password reset authorization token.",
            status_code=400,
        ) from None

    if payload.get("type") != "password_reset":
        raise AuthSecurityError(
            "INVALID_PASSWORD_RESET_TOKEN",
            "Invalid password reset authorization token type.",
            status_code=400,
        )
    return payload


def log_auth_event(
    event: str,
    *,
    outcome: str,
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
    role: Optional[str] = None,
    request_id: Optional[str] = None,
    detail: Optional[str] = None,
) -> None:
    """Emit structured, secret-free security audit log lines."""
    logger.info(
        "auth_event=%s outcome=%s user_id=%s institution_id=%s role=%s request_id=%s detail=%s",
        event,
        outcome,
        user_id,
        institution_id,
        role,
        request_id or "-",
        (detail or "-")[:160],
    )


class SlidingWindowRateLimiter:
    """In-memory thread-safe sliding-window rate limiter for auth endpoints."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)

    def check_and_record(
        self,
        bucket: str,
        key: str,
        *,
        max_attempts: Optional[int] = None,
        window_seconds: Optional[int] = None,
    ) -> None:
        settings = get_settings()
        limit = max_attempts if max_attempts is not None else settings.auth_rate_limit_max_attempts
        window = window_seconds if window_seconds is not None else settings.auth_rate_limit_window_seconds
        now = time.monotonic()
        cutoff = now - window
        full_key = f"{bucket}:{key}"

        with self._lock:
            dq = self._hits[full_key]
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= limit:
                raise AuthSecurityError(
                    "RATE_LIMITED",
                    "Too many attempts. Please wait a few minutes before trying again.",
                    status_code=429,
                )
            dq.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


auth_rate_limiter = SlidingWindowRateLimiter()
