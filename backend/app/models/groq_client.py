"""Groq LLM client implementation built on the official Groq Python SDK."""

import inspect
import logging
import re
import time
from typing import Any, Callable, Dict, Optional, Union

import groq
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from app.core.config import Settings, get_settings
from app.models.llm_base import (
    BaseLLMClient,
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMRateLimitError,
    LLMResponse,
    LLMResponseError,
    LLMUsage,
)

logger = logging.getLogger(__name__)

PLACEHOLDER_API_KEYS = frozenset({"your_groq_api_key_here", "changeme", "replace_me"})
_REASONING_MODEL_MARKERS = ("gpt-oss", "deepseek-r1", "qwq")
_MIN_REASONING_MAX_TOKENS = 1536
_RETRY_REASONING_MAX_TOKENS = 2560
_TRANSIENT_HTTP_STATUSES = frozenset({500, 502, 503, 504})
_INVALID_REQUEST_HTTP_STATUSES = frozenset({400, 422})
_MODEL_NOT_FOUND_CODES = frozenset({"model_not_found", "model_decommissioned"})
_SAFE_ERR_IDENT_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,64}$")
_SECRET_PREFIXES = ("gsk_", "sk-", "xkeysib-", "re_", "bearer")
_DAILY_QUOTA_MARKERS = (
    "tokens per day",
    "(tpd)",
    " tpd",
    "requests per day",
    "(rpd)",
    "daily token",
    "daily limit",
)
_WAIT_HINT_RE = re.compile(r"try\s+again\s+in\s+(?:(\d+)m)?(\d+(?:\.\d+)?)s", re.IGNORECASE)


def _extract_retry_after_seconds(exc: Exception) -> Optional[float]:
    """Safely parse Retry-After header (seconds) from a provider HTTP exception."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is not None:
        raw_header = headers.get("retry-after") or headers.get("Retry-After")
        if raw_header is not None:
            try:
                val = float(str(raw_header).strip())
                if val >= 0:
                    return val
            except ValueError:
                pass

    # Fallback: check structured error message for "try again in XmYs"
    body = getattr(exc, "body", None)
    msg_text = ""
    if isinstance(body, dict):
        err_obj = body.get("error")
        if isinstance(err_obj, dict):
            msg_text = str(err_obj.get("message") or "")
    if not msg_text:
        msg_text = str(exc)
    match = _WAIT_HINT_RE.search(msg_text)
    if match:
        mins = float(match.group(1) or 0)
        secs = float(match.group(2) or 0)
        return mins * 60.0 + secs
    return None


def _is_daily_quota_error(exc: Exception, retry_after_seconds: Optional[float]) -> bool:
    """Detect daily token/request quota exhaustion that should not be retried."""
    if retry_after_seconds is not None and retry_after_seconds > 60.0:
        return True
    body = getattr(exc, "body", None)
    haystack = ""
    if isinstance(body, dict):
        err_obj = body.get("error")
        if isinstance(err_obj, dict):
            haystack = str(err_obj.get("message") or "").lower()
    if not haystack:
        haystack = str(exc).lower()
    return any(marker in haystack for marker in _DAILY_QUOTA_MARKERS)


def _is_reasoning_model(model_name: str) -> bool:
    """Return True for Groq reasoning models that consume completion tokens on internal thinking."""
    lowered = model_name.strip().lower()
    return any(marker in lowered for marker in _REASONING_MODEL_MARKERS)


def _supports_parameter(fn: Any, param_name: str) -> bool:
    """Return True when the callable accepts param_name explicitly or via **kwargs."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    if param_name in sig.parameters:
        return True
    return any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in sig.parameters.values()
    )


def _sanitize_error_ident(value: Any) -> Optional[str]:
    """Allow only short identifier-like error metadata; never pass prose or secrets."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or not _SAFE_ERR_IDENT_RE.fullmatch(cleaned):
        return None
    if cleaned.lower().startswith(_SECRET_PREFIXES):
        return None
    return cleaned


def _extract_safe_provider_error_meta(exc: Exception) -> Dict[str, Optional[str]]:
    """Extract sanitized non-sensitive error metadata (type, code, param) from a Groq error."""
    body = getattr(exc, "body", None)
    err_obj = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err_obj, dict):
        return {"type": None, "code": None, "param": None}
    return {
        "type": _sanitize_error_ident(err_obj.get("type")),
        "code": _sanitize_error_ident(err_obj.get("code")),
        "param": _sanitize_error_ident(err_obj.get("param")),
    }


class GroqClientConfig(BaseModel):
    """Validated runtime configuration for GroqLLMClient."""

    model_config = ConfigDict(extra="forbid")

    api_key: SecretStr = Field(..., repr=False)
    model: str = Field(..., min_length=1)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=1024, ge=1, le=32768)


class GroqLLMClient(BaseLLMClient):
    """Reusable Groq chat completion client with validation and structured errors."""

    provider = "groq"

    def __init__(
        self,
        api_key: Optional[Union[str, SecretStr]] = None,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        settings: Optional[Settings] = None,
        client: Optional[Any] = None,
        max_retries: Optional[int] = None,
        base_backoff_seconds: float = 1.0,
        max_retry_wait_seconds: float = 10.0,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        resolved_settings = settings or get_settings()

        raw_secret = (
            api_key if api_key is not None else resolved_settings.groq_api_key
        )
        if isinstance(raw_secret, SecretStr):
            extracted_key = raw_secret.get_secret_value()
        elif isinstance(raw_secret, str):
            extracted_key = raw_secret
        else:
            extracted_key = ""

        cleaned_api_key = extracted_key.strip()
        if not cleaned_api_key or cleaned_api_key.lower() in PLACEHOLDER_API_KEYS:
            raise LLMConfigurationError(
                "GROQ_API_KEY is missing or set to a placeholder value. "
                "Provide a valid API key via the GROQ_API_KEY environment variable."
            )

        raw_model = model if model is not None else resolved_settings.groq_model
        cleaned_model = raw_model.strip() if isinstance(raw_model, str) else ""
        while (
            len(cleaned_model) >= 2
            and cleaned_model[0] == cleaned_model[-1]
            and cleaned_model[0] in ("'", '"')
        ):
            cleaned_model = cleaned_model[1:-1].strip()
        resolved_temperature = (
            temperature
            if temperature is not None
            else resolved_settings.groq_temperature
        )
        resolved_max_tokens = (
            max_tokens if max_tokens is not None else resolved_settings.groq_max_tokens
        )

        try:
            self.config = GroqClientConfig(
                api_key=SecretStr(cleaned_api_key),
                model=cleaned_model,
                temperature=resolved_temperature,
                max_tokens=resolved_max_tokens,
            )
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}"
                for err in exc.errors()
            )
            raise LLMConfigurationError(
                f"Invalid Groq client configuration: {details}"
            ) from None

        # Extract the raw secret only at the moment of Groq SDK initialization.
        self._client = (
            client
            if client is not None
            else groq.Groq(api_key=self.config.api_key.get_secret_value())
        )
        # Production clients retry transient 429/5xx/network errors with backoff;
        # injected test clients default to 0 retries unless explicitly configured.
        self._max_retries = (
            max(0, int(max_retries))
            if max_retries is not None
            else (2 if client is None else 0)
        )
        self._base_backoff_seconds = max(0.0, float(base_backoff_seconds))
        self._max_retry_wait_seconds = max(0.0, float(max_retry_wait_seconds))
        self._sleep: Callable[[float], None] = (
            sleep_fn if sleep_fn is not None else time.sleep
        )

    def __repr__(self) -> str:
        return (
            f"GroqLLMClient(provider={self.provider!r}, model={self.config.model!r}, "
            f"temperature={self.config.temperature!r}, max_tokens={self.config.max_tokens!r})"
        )

    def generate(
        self,
        system_prompt: str,
        user_message: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        """Send system and user messages to Groq and return a structured LLMResponse."""
        if not isinstance(system_prompt, str) or not system_prompt.strip():
            raise LLMConfigurationError("system_prompt must be a non-empty string.")
        if not isinstance(user_message, str) or not user_message.strip():
            raise LLMConfigurationError("user_message must be a non-empty string.")

        effective_temperature = (
            self.config.temperature if temperature is None else temperature
        )
        effective_max_tokens = (
            self.config.max_tokens if max_tokens is None else max_tokens
        )

        if (
            isinstance(effective_temperature, bool)
            or not isinstance(effective_temperature, (int, float))
            or not (0.0 <= float(effective_temperature) <= 2.0)
        ):
            raise LLMConfigurationError(
                "temperature must be a number between 0.0 and 2.0."
            )
        effective_temperature = float(effective_temperature)

        if (
            isinstance(effective_max_tokens, bool)
            or not isinstance(effective_max_tokens, int)
            or not (1 <= effective_max_tokens <= 32768)
        ):
            raise LLMConfigurationError(
                "max_tokens must be an integer between 1 and 32768."
            )

        messages = [
            {"role": "system", "content": system_prompt.strip()},
            {"role": "user", "content": user_message.strip()},
        ]

        is_reasoning = _is_reasoning_model(self.config.model)
        wants_json = "json" in system_prompt.lower()
        request_max_tokens = effective_max_tokens
        if is_reasoning and max_tokens is None:
            # Reasoning models share max_tokens between reasoning and final content;
            # guarantee enough room so message.content is not truncated to empty.
            request_max_tokens = max(effective_max_tokens, _MIN_REASONING_MAX_TOKENS)

        include_reasoning_effort = is_reasoning
        use_max_completion_tokens = is_reasoning

        try:
            completion = self._invoke_completion(
                messages=messages,
                temperature=effective_temperature,
                max_tokens=request_max_tokens,
                is_reasoning=is_reasoning,
                use_json_object=False,
                include_reasoning_effort=include_reasoning_effort,
                use_max_completion_tokens=use_max_completion_tokens,
            )
        except LLMResponseError as exc:
            if (
                is_reasoning
                and exc.status_code == 400
                and exc.provider_error_param in {"reasoning_effort", "max_completion_tokens"}
            ):
                if exc.provider_error_param == "reasoning_effort":
                    include_reasoning_effort = False
                elif exc.provider_error_param == "max_completion_tokens":
                    use_max_completion_tokens = False
                logger.warning(
                    "Groq rejected optional reasoning parameter '%s'; retrying once without it",
                    exc.provider_error_param,
                    extra={
                        "provider": self.provider,
                        "model": self.config.model,
                        "operation": "chat.completions.create",
                        "rejected_param": exc.provider_error_param,
                    },
                )
                completion = self._invoke_completion(
                    messages=messages,
                    temperature=effective_temperature,
                    max_tokens=request_max_tokens,
                    is_reasoning=is_reasoning,
                    use_json_object=False,
                    include_reasoning_effort=include_reasoning_effort,
                    use_max_completion_tokens=use_max_completion_tokens,
                )
            else:
                raise

        # If a reasoning model exhausted its budget or returned empty content,
        # retry once with low reasoning effort, expanded token budget, and
        # json_object constrained output when the prompt requests JSON.
        if is_reasoning and not self._has_non_empty_content(completion):
            first_choice = (getattr(completion, "choices", None) or [None])[0]
            logger.warning(
                "Groq reasoning model returned empty content; retrying once with expanded budget",
                extra={
                    "provider": self.provider,
                    "model": self.config.model,
                    "operation": "chat.completions.create",
                    "finish_reason": getattr(first_choice, "finish_reason", None),
                    "previous_max_tokens": request_max_tokens,
                },
            )
            retry_max_tokens = min(
                max(request_max_tokens + 1024, _RETRY_REASONING_MAX_TOKENS),
                32768,
            )
            try:
                completion = self._invoke_completion(
                    messages=messages,
                    temperature=min(max(effective_temperature, 0.3), 2.0),
                    max_tokens=retry_max_tokens,
                    is_reasoning=True,
                    use_json_object=wants_json,
                    include_reasoning_effort=include_reasoning_effort,
                    use_max_completion_tokens=use_max_completion_tokens,
                )
            except LLMResponseError as exc:
                if not wants_json or exc.status_code not in (None, 400, 422):
                    raise
                # If Groq's json_object validator returned HTTP 400/422, try once plain.
                completion = self._invoke_completion(
                    messages=messages,
                    temperature=min(max(effective_temperature, 0.3), 2.0),
                    max_tokens=retry_max_tokens,
                    is_reasoning=True,
                    use_json_object=False,
                    include_reasoning_effort=include_reasoning_effort,
                    use_max_completion_tokens=use_max_completion_tokens,
                )

        return self._parse_completion(completion)

    def _invoke_completion(
        self,
        *,
        messages: list,
        temperature: float,
        max_tokens: int,
        is_reasoning: bool,
        use_json_object: bool = False,
        include_reasoning_effort: Optional[bool] = None,
        use_max_completion_tokens: Optional[bool] = None,
    ) -> Any:
        """Invoke the Groq SDK with structured logging and sanitized error mapping."""
        create_fn = self._client.chat.completions.create
        send_max_completion_tokens = (
            is_reasoning
            if use_max_completion_tokens is None
            else use_max_completion_tokens
        ) and _supports_parameter(create_fn, "max_completion_tokens")
        send_reasoning_effort = (
            is_reasoning
            if include_reasoning_effort is None
            else include_reasoning_effort
        ) and _supports_parameter(create_fn, "reasoning_effort")

        request_kwargs: Dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
        }
        if send_max_completion_tokens:
            request_kwargs["max_completion_tokens"] = max_tokens
        else:
            request_kwargs["max_tokens"] = max_tokens
        if send_reasoning_effort:
            request_kwargs["reasoning_effort"] = "low"
        if use_json_object:
            request_kwargs["response_format"] = {"type": "json_object"}

        for attempt in range(self._max_retries + 1):
            try:
                return self._client.chat.completions.create(**request_kwargs)
            except (groq.AuthenticationError, groq.PermissionDeniedError) as exc:
                logger.error(
                    "Groq authentication failure",
                    extra={
                        "provider": self.provider,
                        "model": self.config.model,
                        "operation": "chat.completions.create",
                        "failure_category": "authentication",
                        "status_code": getattr(exc, "status_code", None),
                    },
                )
                raise LLMAuthenticationError(
                    "Groq authentication failed. Verify that GROQ_API_KEY is valid "
                    "and has permission to access the configured model."
                ) from None
            except groq.RateLimitError as exc:
                status_code = getattr(exc, "status_code", 429)
                retry_after = _extract_retry_after_seconds(exc)
                daily_quota = _is_daily_quota_error(exc, retry_after)

                if daily_quota:
                    logger.warning(
                        "Groq daily token quota exhausted (not retrying)",
                        extra={
                            "provider": self.provider,
                            "model": self.config.model,
                            "operation": "chat.completions.create",
                            "failure_category": "daily_quota_exceeded",
                            "status_code": status_code,
                            "retry_after_seconds": retry_after,
                        },
                    )
                    raise LLMRateLimitError(
                        "Groq daily token quota has been reached. Please wait for the quota "
                        "window to reset or try again later.",
                        is_daily_quota=True,
                        retry_after_seconds=retry_after,
                    ) from None

                if attempt < self._max_retries:
                    delay = (
                        min(retry_after, self._max_retry_wait_seconds)
                        if retry_after is not None
                        else min(
                            self._base_backoff_seconds * (2 ** attempt),
                            self._max_retry_wait_seconds,
                        )
                    )
                    logger.warning(
                        "Groq transient rate limit (attempt %d/%d); backing off %.2fs",
                        attempt + 1,
                        self._max_retries + 1,
                        delay,
                        extra={
                            "provider": self.provider,
                            "model": self.config.model,
                            "operation": "chat.completions.create",
                            "failure_category": "rate_limit_retry",
                            "status_code": status_code,
                            "retry_after_seconds": retry_after,
                        },
                    )
                    if delay > 0:
                        self._sleep(delay)
                    continue

                logger.warning(
                    "Groq rate limit reached",
                    extra={
                        "provider": self.provider,
                        "model": self.config.model,
                        "operation": "chat.completions.create",
                        "failure_category": "rate_limit",
                        "status_code": status_code,
                        "retry_after_seconds": retry_after,
                    },
                )
                raise LLMRateLimitError(
                    "Groq rate limit exceeded. Please retry after a short delay.",
                    is_daily_quota=False,
                    retry_after_seconds=retry_after,
                ) from None
            except (groq.APITimeoutError, groq.APIConnectionError) as exc:
                is_timeout = isinstance(exc, groq.APITimeoutError)
                if attempt < self._max_retries:
                    delay = min(
                        self._base_backoff_seconds * (2 ** attempt),
                        self._max_retry_wait_seconds,
                    )
                    logger.warning(
                        "Groq %s (attempt %d/%d); retrying in %.2fs",
                        type(exc).__name__,
                        attempt + 1,
                        self._max_retries + 1,
                        delay,
                        extra={
                            "provider": self.provider,
                            "model": self.config.model,
                            "operation": "chat.completions.create",
                            "failure_category": "timeout_retry" if is_timeout else "connection_retry",
                        },
                    )
                    if delay > 0:
                        self._sleep(delay)
                    continue

                logger.error(
                    "Groq connection/timeout failure (%s)",
                    type(exc).__name__,
                    extra={
                        "provider": self.provider,
                        "model": self.config.model,
                        "operation": "chat.completions.create",
                        "failure_category": "timeout" if is_timeout else "connection",
                    },
                )
                raise LLMConnectionError(
                    "Failed to connect to Groq API. Check network connectivity and try again.",
                    is_timeout=is_timeout,
                ) from None
            except (
                groq.APIResponseValidationError,
                groq.APIStatusError,
                groq.APIError,
                groq.GroqError,
            ) as exc:
                status_code = getattr(exc, "status_code", None)
                if status_code in _TRANSIENT_HTTP_STATUSES and attempt < self._max_retries:
                    delay = min(
                        self._base_backoff_seconds * (2 ** attempt),
                        self._max_retry_wait_seconds,
                    )
                    logger.warning(
                        "Groq temporary outage HTTP %s (attempt %d/%d); retrying in %.2fs",
                        status_code,
                        attempt + 1,
                        self._max_retries + 1,
                        delay,
                        extra={
                            "provider": self.provider,
                            "model": self.config.model,
                            "operation": "chat.completions.create",
                            "failure_category": "provider_outage_retry",
                            "status_code": status_code,
                        },
                    )
                    if delay > 0:
                        self._sleep(delay)
                    continue

                err_meta = _extract_safe_provider_error_meta(exc)
                is_model_not_found = (
                    status_code == 404
                    or err_meta["code"] in _MODEL_NOT_FOUND_CODES
                )
                category = (
                    "payload_too_large"
                    if status_code == 413
                    else "provider_outage"
                    if status_code in _TRANSIENT_HTTP_STATUSES
                    else "model_not_found"
                    if is_model_not_found
                    else "invalid_request"
                    if status_code in _INVALID_REQUEST_HTTP_STATUSES
                    else "api_error"
                )
                logger.error(
                    "Groq API error (%s, status=%s, category=%s, provider_type=%s, provider_code=%s, provider_param=%s)",
                    type(exc).__name__,
                    status_code,
                    category,
                    err_meta["type"],
                    err_meta["code"],
                    err_meta["param"],
                    extra={
                        "provider": self.provider,
                        "model": self.config.model,
                        "operation": "chat.completions.create",
                        "failure_category": category,
                        "status_code": status_code,
                        "provider_error_type": err_meta["type"],
                        "provider_error_code": err_meta["code"],
                        "provider_error_param": err_meta["param"],
                    },
                )
                if status_code == 413:
                    raise LLMResponseError(
                        "The request exceeded the Groq model's per-request token limit (HTTP 413). "
                        "Please start a new chat or shorten the request.",
                        error_category="payload_too_large",
                        status_code=413,
                        provider_error_type=err_meta["type"],
                        provider_error_code=err_meta["code"],
                        provider_error_param=err_meta["param"],
                    ) from None
                if status_code in _TRANSIENT_HTTP_STATUSES:
                    raise LLMResponseError(
                        "Groq API returned a temporary server error response. Please retry shortly.",
                        error_category="provider_outage",
                        status_code=status_code,
                        provider_error_type=err_meta["type"],
                        provider_error_code=err_meta["code"],
                        provider_error_param=err_meta["param"],
                    ) from None
                if is_model_not_found:
                    raise LLMResponseError(
                        "The configured Groq model is unavailable or not found for this account.",
                        error_category="model_not_found",
                        status_code=status_code,
                        provider_error_type=err_meta["type"],
                        provider_error_code=err_meta["code"],
                        provider_error_param=err_meta["param"],
                    ) from None
                if status_code in _INVALID_REQUEST_HTTP_STATUSES:
                    raise LLMResponseError(
                        f"Groq API rejected the request with HTTP {status_code}.",
                        error_category="invalid_request",
                        status_code=status_code,
                        provider_error_type=err_meta["type"],
                        provider_error_code=err_meta["code"],
                        provider_error_param=err_meta["param"],
                    ) from None
                raise LLMResponseError(
                    "Groq API returned an unexpected error response.",
                    error_category=category,
                    status_code=status_code,
                    provider_error_type=err_meta["type"],
                    provider_error_code=err_meta["code"],
                    provider_error_param=err_meta["param"],
                ) from None
            except Exception as exc:
                logger.exception(
                    "Unexpected error during Groq completion (%s)",
                    type(exc).__name__,
                    extra={
                        "provider": self.provider,
                        "model": self.config.model,
                        "operation": "chat.completions.create",
                        "failure_category": "unexpected",
                    },
                )
                raise LLMResponseError(
                    "Unexpected error occurred during the Groq completion request.",
                    error_category="unexpected",
                ) from None

        raise LLMResponseError(
            "Groq completion failed after exhausting retry attempts.",
            error_category="retries_exhausted",
        )

    @staticmethod
    def _has_non_empty_content(completion: Any) -> bool:
        choices = getattr(completion, "choices", None)
        if not choices or not isinstance(choices, list):
            return False
        message = getattr(choices[0], "message", None)
        raw_content = getattr(message, "content", None) if message is not None else None
        return isinstance(raw_content, str) and bool(raw_content.strip())

    def _parse_completion(self, completion: Any) -> LLMResponse:
        """Validate and extract a clean LLMResponse from the Groq SDK response object."""
        choices = getattr(completion, "choices", None)
        if not choices or not isinstance(choices, list):
            logger.error(
                "Groq response missing choices",
                extra={
                    "provider": self.provider,
                    "model": self.config.model,
                    "operation": "parse_completion",
                    "failure_category": "missing_choices",
                },
            )
            raise LLMResponseError(
                "Groq returned an unexpected response with no completion choices.",
                error_category="missing_choices",
            )

        first_choice = choices[0]
        message = getattr(first_choice, "message", None)
        raw_content = getattr(message, "content", None) if message is not None else None
        if not isinstance(raw_content, str) or not raw_content.strip():
            logger.error(
                "Groq returned empty completion content (finish_reason=%s, has_reasoning=%s)",
                getattr(first_choice, "finish_reason", None),
                bool(getattr(message, "reasoning", None)) if message is not None else False,
                extra={
                    "provider": self.provider,
                    "model": self.config.model,
                    "operation": "parse_completion",
                    "failure_category": "empty_content",
                    "finish_reason": getattr(first_choice, "finish_reason", None),
                },
            )
            raise LLMResponseError(
                "Groq returned an empty or non-text completion message.",
                error_category="empty_content",
            )

        finish_reason = getattr(first_choice, "finish_reason", None)
        response_model = getattr(completion, "model", None) or self.config.model

        usage_obj = getattr(completion, "usage", None)
        usage: Optional[LLMUsage] = None
        if usage_obj is not None:
            try:
                usage = LLMUsage(
                    prompt_tokens=int(getattr(usage_obj, "prompt_tokens", 0) or 0),
                    completion_tokens=int(
                        getattr(usage_obj, "completion_tokens", 0) or 0
                    ),
                    total_tokens=int(getattr(usage_obj, "total_tokens", 0) or 0),
                )
            except (TypeError, ValueError, ValidationError):
                raise LLMResponseError(
                    "Groq returned malformed token usage metadata.",
                    error_category="malformed_usage",
                ) from None

        return LLMResponse(
            content=raw_content.strip(),
            model=str(response_model),
            provider=self.provider,
            finish_reason=str(finish_reason) if finish_reason is not None else None,
            usage=usage,
        )
