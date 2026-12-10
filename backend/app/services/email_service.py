"""Provider-agnostic transactional email service for PlacementPilot (Resend, SMTP, and Mock).

Security & honesty guarantees:
- Never logs OTP codes, reset tokens, API keys, or SMTP passwords.
- Never claims a real email was delivered when running with MockEmailProvider.
- Allows swapping Resend, Amazon SES (via SMTP), Postmark (via SMTP), or a test
  provider without modifying authentication business logic.
"""

import logging
import smtplib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Dict, List, Optional

import httpx

from app.core.config import get_settings

logger = logging.getLogger("placementpilot.email")


@dataclass(frozen=True)
class EmailDeliveryResult:
    """Outcome of a transactional email send attempt."""

    provider: str
    sent_remotely: bool
    delivery_mode: str  # "live" | "mock"
    message_id: Optional[str] = None
    error: Optional[str] = None


class BaseEmailProvider(ABC):
    """Abstract provider interface for sending transactional emails."""

    provider_name: str = "base"

    @abstractmethod
    def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: Optional[str] = None,
    ) -> EmailDeliveryResult:
        """Send an email and return a structured delivery result."""


class ResendEmailProvider(BaseEmailProvider):
    """Transactional email delivery via Resend REST API (https://api.resend.com/emails)."""

    provider_name = "resend"

    def __init__(self, *, api_key: str, from_email: str, timeout_seconds: float = 10.0) -> None:
        self._api_key = api_key
        self._from_email = from_email
        self._timeout = timeout_seconds

    def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: Optional[str] = None,
    ) -> EmailDeliveryResult:
        payload: Dict[str, object] = {
            "from": self._from_email,
            "to": [to_email],
            "subject": subject,
            "text": text_body,
        }
        if html_body:
            payload["html"] = html_body
        try:
            resp = httpx.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self._timeout,
            )
            if 200 <= resp.status_code < 300:
                data = resp.json() if resp.content else {}
                logger.info("email_sent provider=resend status=%s", resp.status_code)
                return EmailDeliveryResult(
                    provider="resend",
                    sent_remotely=True,
                    delivery_mode="live",
                    message_id=str(data.get("id")) if isinstance(data, dict) and data.get("id") else None,
                )
            logger.warning("email_failed provider=resend status=%s", resp.status_code)
            return EmailDeliveryResult(
                provider="resend",
                sent_remotely=False,
                delivery_mode="live",
                error=f"Email provider returned HTTP {resp.status_code}.",
            )
        except httpx.HTTPError:
            logger.warning("email_failed provider=resend reason=network_error")
            return EmailDeliveryResult(
                provider="resend",
                sent_remotely=False,
                delivery_mode="live",
                error="Could not reach transactional email provider.",
            )


class SMTPEmailProvider(BaseEmailProvider):
    """SMTP email delivery supporting Gmail App Password (STARTTLS 587 / SSL 465), SES, Postmark, and campus SMTP."""

    provider_name = "smtp"

    def __init__(
        self,
        *,
        host: str,
        port: int,
        from_email: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        use_tls: bool = True,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._host = host.strip()
        self._port = port
        self._username = username.strip() if username and username.strip() else None
        # Normalize spaces in pasted 16-character Gmail App Passwords without mutating other passwords
        raw_pass = password.strip() if password else None
        if raw_pass and self._host.lower() == "smtp.gmail.com":
            raw_pass = raw_pass.replace(" ", "")
        self._password = raw_pass
        # When EMAIL_FROM is left at the local placeholder, use authenticated SMTP username as sender
        if (
            self._username
            and (not from_email or from_email.strip().lower() == "no-reply@placementpilot.local")
        ):
            self._from_email = self._username
        else:
            self._from_email = from_email.strip()
        self._use_tls = use_tls
        self._timeout = timeout_seconds

    def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: Optional[str] = None,
    ) -> EmailDeliveryResult:
        if not self._host:
            return EmailDeliveryResult(
                provider="smtp",
                sent_remotely=False,
                delivery_mode="live",
                error="SMTP host is not configured.",
            )
        if self._host.lower() == "smtp.gmail.com" and (not self._username or not self._password):
            return EmailDeliveryResult(
                provider="smtp",
                sent_remotely=False,
                delivery_mode="live",
                error="Gmail SMTP username and App Password are required.",
            )

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self._from_email
        msg["To"] = to_email
        msg.set_content(text_body)
        if html_body:
            msg.add_alternative(html_body, subtype="html")
        try:
            if self._port == 465:
                with smtplib.SMTP_SSL(self._host, self._port, timeout=self._timeout) as smtp:
                    smtp.ehlo()
                    if self._username and self._password:
                        smtp.login(self._username, self._password)
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as smtp:
                    smtp.ehlo()
                    if self._use_tls:
                        smtp.starttls()
                        smtp.ehlo()
                    if self._username and self._password:
                        smtp.login(self._username, self._password)
                    smtp.send_message(msg)
            logger.info("email_sent provider=smtp host=%s", self._host)
            return EmailDeliveryResult(
                provider="smtp",
                sent_remotely=True,
                delivery_mode="live",
            )
        except (OSError, smtplib.SMTPException) as exc:
            logger.warning(
                "email_failed provider=smtp host=%s error_type=%s",
                self._host,
                type(exc).__name__,
            )
            return EmailDeliveryResult(
                provider="smtp",
                sent_remotely=False,
                delivery_mode="live",
                error="SMTP delivery failed.",
            )


class MisconfiguredEmailProvider(BaseEmailProvider):
    """Fail-closed provider used when a live provider is requested without valid credentials.

    Never silently falls back to MockEmailProvider.
    """

    def __init__(self, provider_name: str, reason: str) -> None:
        self.provider_name = provider_name
        self._reason = reason

    def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: Optional[str] = None,
    ) -> EmailDeliveryResult:
        logger.warning("email_failed provider=%s reason=misconfigured", self.provider_name)
        return EmailDeliveryResult(
            provider=self.provider_name,
            sent_remotely=False,
            delivery_mode="live",
            error=self._reason,
        )


class MockEmailProvider(BaseEmailProvider):
    """In-memory mock provider for local development & automated tests.

    Explicitly marks sent_remotely=False and delivery_mode='mock' so callers
    never pretend a real external email was transmitted.
    """

    provider_name = "mock"

    def __init__(self) -> None:
        self.outbox: List[Dict[str, str]] = []

    def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: Optional[str] = None,
    ) -> EmailDeliveryResult:
        self.outbox.append(
            {
                "to_email": to_email,
                "subject": subject,
                "text_body": text_body,
            }
        )
        # Never log body or OTP contents
        logger.info("email_recorded provider=mock subject=%s", subject[:60])
        return EmailDeliveryResult(
            provider="mock",
            sent_remotely=False,
            delivery_mode="mock",
            message_id=f"mock-{len(self.outbox)}",
        )

    def clear(self) -> None:
        self.outbox.clear()


_MOCK_EMAIL_PROVIDER = MockEmailProvider()
_EMAIL_PROVIDER_OVERRIDE: Optional[BaseEmailProvider] = None


def set_email_provider_override(provider: Optional[BaseEmailProvider]) -> None:
    """Allow tests to inject a custom BaseEmailProvider cleanly."""
    global _EMAIL_PROVIDER_OVERRIDE
    _EMAIL_PROVIDER_OVERRIDE = provider


def get_mock_email_provider() -> MockEmailProvider:
    return _MOCK_EMAIL_PROVIDER


def get_email_provider() -> BaseEmailProvider:
    """Resolve the active transactional email provider from environment settings.

    Fail-closed guarantee:
    - When EMAIL_PROVIDER=smtp or EMAIL_PROVIDER=resend is configured, NEVER silently
      falls back to MockEmailProvider if credentials/host are missing or delivery fails.
    - When EMAIL_PROVIDER=auto, uses SMTP if SMTP_HOST is set, Resend if RESEND_API_KEY
      is set, and fails closed in production if neither is configured.
    """
    if _EMAIL_PROVIDER_OVERRIDE is not None:
        return _EMAIL_PROVIDER_OVERRIDE

    settings = get_settings()
    mode = (settings.email_provider or "auto").strip().lower()
    resend_key = (
        settings.resend_api_key.get_secret_value().strip()
        if settings.resend_api_key is not None
        else ""
    )
    smtp_pass = (
        settings.smtp_password.get_secret_value().strip()
        if settings.smtp_password is not None
        else None
    )

    if mode == "mock":
        return _MOCK_EMAIL_PROVIDER

    if mode == "smtp":
        if not settings.smtp_host or not settings.smtp_host.strip():
            return MisconfiguredEmailProvider("smtp", "SMTP email delivery is not configured.")
        return SMTPEmailProvider(
            host=settings.smtp_host,
            port=settings.smtp_port,
            from_email=settings.email_from,
            username=settings.smtp_username,
            password=smtp_pass,
            use_tls=settings.smtp_use_tls,
        )

    if mode == "resend":
        if not resend_key:
            return MisconfiguredEmailProvider("resend", "Resend email delivery is not configured.")
        return ResendEmailProvider(api_key=resend_key, from_email=settings.email_from)

    # Auto mode: prefer configured live provider (SMTP or Resend)
    if settings.smtp_host and settings.smtp_host.strip():
        return SMTPEmailProvider(
            host=settings.smtp_host,
            port=settings.smtp_port,
            from_email=settings.email_from,
            username=settings.smtp_username,
            password=smtp_pass,
            use_tls=settings.smtp_use_tls,
        )
    if resend_key:
        return ResendEmailProvider(api_key=resend_key, from_email=settings.email_from)

    if settings.environment.strip().lower() == "production":
        return MisconfiguredEmailProvider("smtp", "No transactional email provider configured.")

    return _MOCK_EMAIL_PROVIDER


def send_verification_otp_email(
    *,
    to_email: str,
    full_name: str,
    otp_code: str,
    expires_minutes: int = 5,
) -> EmailDeliveryResult:
    """Dispatch a 6-digit email verification OTP via the configured provider."""
    provider = get_email_provider()
    subject = "PlacementPilot — Verify your campus email address"
    text_body = (
        f"Hello {full_name},\n\n"
        f"Your PlacementPilot email verification code is: {otp_code}\n\n"
        f"This code expires in {expires_minutes} minutes and can only be used once.\n"
        "If you did not request this signup, you can safely ignore this email.\n"
    )
    html_body = (
        f"<p>Hello <strong>{full_name}</strong>,</p>"
        f"<p>Your PlacementPilot email verification code is:</p>"
        f"<h2 style='letter-spacing:4px;'>{otp_code}</h2>"
        f"<p>This code expires in {expires_minutes} minutes and can only be used once.</p>"
    )
    return provider.send_email(
        to_email=to_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


def send_password_reset_otp_email(
    *,
    to_email: str,
    full_name: str,
    otp_code: str,
    expires_minutes: int = 5,
) -> EmailDeliveryResult:
    """Dispatch a 6-digit password reset OTP via the configured transactional email provider."""
    provider = get_email_provider()
    subject = "PlacementPilot — Password Reset Verification Code"
    text_body = (
        f"Hello {full_name},\n\n"
        "We received a request to reset your PlacementPilot password.\n"
        f"Your 6-digit password reset verification code is: {otp_code}\n\n"
        f"This code expires in {expires_minutes} minutes and can only be used once.\n"
        "If you did not request a password reset, you can safely ignore this email.\n"
    )
    html_body = (
        f"<p>Hello <strong>{full_name}</strong>,</p>"
        f"<p>We received a request to reset your PlacementPilot password. "
        f"Your 6-digit password reset verification code is:</p>"
        f"<h2 style='letter-spacing:4px;'>{otp_code}</h2>"
        f"<p>This code expires in {expires_minutes} minutes and can only be used once.</p>"
        f"<p>If you did not request a password reset, you can safely ignore this email.</p>"
    )
    return provider.send_email(
        to_email=to_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


def send_password_reset_email(
    *,
    to_email: str,
    full_name: str,
    reset_token: str,
) -> EmailDeliveryResult:
    """Legacy helper retained for compatibility; password recovery now uses 6-digit OTPs."""
    provider = get_email_provider()
    subject = "PlacementPilot — Password Reset Request"
    text_body = (
        f"Hello {full_name},\n\n"
        "We received a request to reset your PlacementPilot password.\n"
        f"Your single-use password reset token is:\n\n{reset_token}\n\n"
        "This token expires in 1 hour. If you did not request a reset, ignore this email.\n"
    )
    return provider.send_email(
        to_email=to_email,
        subject=subject,
        text_body=text_body,
    )
