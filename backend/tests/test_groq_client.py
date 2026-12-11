"""Unit tests for Groq configuration and GroqLLMClient using mocked responses."""

import logging
import traceback
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import groq
import httpx
import pytest
from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.models.groq_client import GroqLLMClient
from app.models.llm_base import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMRateLimitError,
    LLMResponse,
    LLMResponseError,
)


def _make_mock_completion(
    content: str = "Structured response from mocked Groq.",
    model: str = "llama-3.3-70b-versatile",
    finish_reason: str = "stop",
    prompt_tokens: int = 24,
    completion_tokens: int = 12,
    total_tokens: int = 36,
) -> SimpleNamespace:
    """Build a lightweight fake Groq ChatCompletion object."""
    return SimpleNamespace(
        model=model,
        choices=[
            SimpleNamespace(
                finish_reason=finish_reason,
                message=SimpleNamespace(content=content),
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        ),
    )


def _make_httpx_response(status_code: int) -> httpx.Response:
    """Build an offline httpx.Response suitable for instantiating Groq SDK errors."""
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return httpx.Response(status_code=status_code, request=request)


def _make_injected_client(side_effect=None, return_value=None) -> MagicMock:
    """Create a mocked Groq SDK client object with chat.completions.create configured."""
    mock_sdk = MagicMock()
    if side_effect is not None:
        mock_sdk.chat.completions.create.side_effect = side_effect
    else:
        mock_sdk.chat.completions.create.return_value = (
            return_value if return_value is not None else _make_mock_completion()
        )
    return mock_sdk


# ---------------------------------------------------------------------------
# Configuration tests
# ---------------------------------------------------------------------------


def test_settings_loads_groq_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_settings() should load all four Groq variables from environment variables."""
    monkeypatch.setenv("GROQ_API_KEY", "gsk_fake_test_key_12345")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.1-8b-instant")
    monkeypatch.setenv("GROQ_TEMPERATURE", "0.4")
    monkeypatch.setenv("GROQ_MAX_TOKENS", "512")
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert isinstance(settings.groq_api_key, SecretStr)
        assert settings.groq_api_key.get_secret_value() == "gsk_fake_test_key_12345"
        assert settings.groq_model == "llama-3.1-8b-instant"
        assert settings.groq_temperature == 0.4
        assert settings.groq_max_tokens == 512
        # Secret must not appear in repr output
        assert "gsk_fake_test_key_12345" not in repr(settings)
    finally:
        get_settings.cache_clear()


def test_settings_groq_defaults_when_env_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset Groq env vars should produce safe defaults without requiring an API key."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    monkeypatch.delenv("GROQ_TEMPERATURE", raising=False)
    monkeypatch.delenv("GROQ_MAX_TOKENS", raising=False)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.groq_api_key is None
        assert settings.groq_model == "openai/gpt-oss-20b"
        assert settings.groq_temperature == 0.2
        assert settings.groq_max_tokens == 1024
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize(
    ("raw_model", "expected_model"),
    [
        ('"openai/gpt-oss-20b"', "openai/gpt-oss-20b"),
        ("'openai/gpt-oss-20b'", "openai/gpt-oss-20b"),
        ('  "openai/gpt-oss-20b"  ', "openai/gpt-oss-20b"),
        ('""', "openai/gpt-oss-20b"),
    ],
)
def test_settings_sanitizes_wrapped_quotes_on_groq_model(
    monkeypatch: pytest.MonkeyPatch,
    raw_model: str,
    expected_model: str,
) -> None:
    """Accidental wrapping quotes in GROQ_MODEL env vars must be stripped safely."""
    monkeypatch.setenv("GROQ_MODEL", raw_model)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.groq_model == expected_model
    finally:
        get_settings.cache_clear()


def test_settings_rejects_invalid_numeric_env_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed GROQ_TEMPERATURE or GROQ_MAX_TOKENS values must raise ValueError."""
    monkeypatch.setenv("GROQ_TEMPERATURE", "not_a_number")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValueError, match="GROQ_TEMPERATURE"):
            get_settings()
    finally:
        get_settings.cache_clear()

    monkeypatch.delenv("GROQ_TEMPERATURE", raising=False)
    monkeypatch.setenv("GROQ_MAX_TOKENS", "abc")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValueError, match="GROQ_MAX_TOKENS"):
            get_settings()
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Initialization & validation tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_key", [None, "", "   ", "your_groq_api_key_here"])
def test_groq_client_rejects_missing_or_placeholder_api_key(bad_key) -> None:
    """Missing, blank, or placeholder API keys must raise LLMConfigurationError."""
    settings = Settings(groq_api_key=bad_key)
    with pytest.raises(LLMConfigurationError, match="GROQ_API_KEY"):
        GroqLLMClient(settings=settings, client=_make_injected_client())


@pytest.mark.parametrize(
    "kwargs",
    [
        {"model": "   "},
        {"temperature": -0.1},
        {"temperature": 2.5},
        {"max_tokens": 0},
    ],
)
def test_groq_client_rejects_invalid_config_values(kwargs: dict) -> None:
    """Out-of-range model, temperature, or max_tokens must raise LLMConfigurationError."""
    settings = Settings(groq_api_key="gsk_fake_key")
    with pytest.raises(LLMConfigurationError, match="Invalid Groq client configuration"):
        GroqLLMClient(settings=settings, client=_make_injected_client(), **kwargs)


def test_groq_client_initializes_official_sdk_without_network() -> None:
    """GroqLLMClient should instantiate groq.Groq with the validated API key."""
    settings = Settings(
        groq_api_key="gsk_fake_key_999",
        groq_model="llama-3.3-70b-versatile",
        groq_temperature=0.3,
        groq_max_tokens=256,
    )
    with patch("app.models.groq_client.groq.Groq") as mock_groq_cls:
        client = GroqLLMClient(settings=settings)
        mock_groq_cls.assert_called_once_with(api_key="gsk_fake_key_999")
        assert client.config.model == "llama-3.3-70b-versatile"
        assert "gsk_fake_key_999" not in repr(client.config)


# ---------------------------------------------------------------------------
# Generation & override tests
# ---------------------------------------------------------------------------


def test_groq_client_generate_returns_structured_response() -> None:
    """generate() should forward system/user messages and return a typed LLMResponse."""
    mock_sdk = _make_injected_client(
        return_value=_make_mock_completion(
            content="  Eligible for round 1  ",
            model="llama-3.3-70b-versatile",
            finish_reason="stop",
            prompt_tokens=30,
            completion_tokens=10,
            total_tokens=40,
        )
    )
    settings = Settings(
        groq_api_key="gsk_fake_key",
        groq_model="llama-3.3-70b-versatile",
        groq_temperature=0.2,
        groq_max_tokens=512,
    )
    client = GroqLLMClient(settings=settings, client=mock_sdk)

    response = client.generate(
        system_prompt="You are a concise assistant.",
        user_message="Summarize placement eligibility.",
    )

    assert isinstance(response, LLMResponse)
    assert response.content == "Eligible for round 1"
    assert response.model == "llama-3.3-70b-versatile"
    assert response.provider == "groq"
    assert response.finish_reason == "stop"
    assert response.usage is not None
    assert response.usage.prompt_tokens == 30
    assert response.usage.completion_tokens == 10
    assert response.usage.total_tokens == 40

    mock_sdk.chat.completions.create.assert_called_once_with(
        model="llama-3.3-70b-versatile",
        messages=[
            {"role": "system", "content": "You are a concise assistant."},
            {"role": "user", "content": "Summarize placement eligibility."},
        ],
        temperature=0.2,
        max_tokens=512,
    )


def test_groq_client_generate_respects_per_call_overrides() -> None:
    """Per-call temperature and max_tokens overrides should be passed to Groq SDK."""
    mock_sdk = _make_injected_client()
    client = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=mock_sdk,
    )

    client.generate(
        system_prompt="System prompt",
        user_message="User message",
        temperature=0.7,
        max_tokens=128,
    )

    call_kwargs = mock_sdk.chat.completions.create.call_args.kwargs
    assert call_kwargs["model"] == "openai/gpt-oss-20b"
    assert call_kwargs["temperature"] == 0.7
    assert call_kwargs["max_completion_tokens"] == 128
    assert "max_tokens" not in call_kwargs
    assert call_kwargs["reasoning_effort"] == "low"


def test_groq_client_generate_rejects_empty_prompts_and_invalid_overrides() -> None:
    """Blank prompts or out-of-range/wrong-type overrides raise LLMConfigurationError without SDK calls."""
    mock_sdk = _make_injected_client()
    client = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=mock_sdk,
    )

    with pytest.raises(LLMConfigurationError, match="system_prompt"):
        client.generate(system_prompt="   ", user_message="Hello")

    with pytest.raises(LLMConfigurationError, match="user_message"):
        client.generate(system_prompt="System", user_message="")

    with pytest.raises(LLMConfigurationError, match="temperature"):
        client.generate(system_prompt="System", user_message="Hello", temperature=3.0)

    with pytest.raises(LLMConfigurationError, match="max_tokens"):
        client.generate(system_prompt="System", user_message="Hello", max_tokens=0)

    mock_sdk.chat.completions.create.assert_not_called()


@pytest.mark.parametrize(
    "invalid_temperature",
    ["0.5", True, False, -0.1, 2.1, float("nan"), float("inf")],
)
def test_groq_client_rejects_invalid_temperature_types_and_bounds(
    invalid_temperature,
) -> None:
    """String, boolean, or out-of-range temperatures raise LLMConfigurationError and never call SDK."""
    mock_sdk = _make_injected_client()
    client = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=mock_sdk,
    )

    with pytest.raises(LLMConfigurationError, match="temperature"):
        client.generate(
            system_prompt="System",
            user_message="Hello",
            temperature=invalid_temperature,  # type: ignore[arg-type]
        )

    mock_sdk.chat.completions.create.assert_not_called()


@pytest.mark.parametrize(
    "invalid_max_tokens",
    [True, False, 0, -5, 32769, 50000, "100", 12.5],
)
def test_groq_client_rejects_invalid_max_tokens_types_and_bounds(
    invalid_max_tokens,
) -> None:
    """Boolean, non-int, or out-of-bounds (>32768) max_tokens raise LLMConfigurationError and never call SDK."""
    mock_sdk = _make_injected_client()
    client = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=mock_sdk,
    )

    with pytest.raises(LLMConfigurationError, match="max_tokens"):
        client.generate(
            system_prompt="System",
            user_message="Hello",
            max_tokens=invalid_max_tokens,  # type: ignore[arg-type]
        )

    mock_sdk.chat.completions.create.assert_not_called()


def test_groq_client_accepts_valid_int_temperature_and_max_tokens_bounds() -> None:
    """Valid integer temperature (0 or 1) and boundary max_tokens (1 and 32768) are accepted."""
    mock_sdk = _make_injected_client()
    client = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=mock_sdk,
    )

    client.generate("System", "Hello", temperature=1, max_tokens=32768)

    call_kwargs = mock_sdk.chat.completions.create.call_args.kwargs
    assert call_kwargs["temperature"] == 1.0
    assert isinstance(call_kwargs["temperature"], float)
    assert call_kwargs["max_completion_tokens"] == 32768
    assert "max_tokens" not in call_kwargs


# ---------------------------------------------------------------------------
# Structured error handling tests
# ---------------------------------------------------------------------------


def test_groq_client_maps_authentication_errors() -> None:
    """Groq AuthenticationError and PermissionDeniedError map to LLMAuthenticationError."""
    auth_error = groq.AuthenticationError(
        message="Invalid API key",
        response=_make_httpx_response(401),
        body=None,
    )
    client = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=_make_injected_client(side_effect=auth_error),
    )
    with pytest.raises(LLMAuthenticationError, match="authentication failed"):
        client.generate("System", "User")

    perm_error = groq.PermissionDeniedError(
        message="Forbidden",
        response=_make_httpx_response(403),
        body=None,
    )
    client_perm = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=_make_injected_client(side_effect=perm_error),
    )
    with pytest.raises(LLMAuthenticationError, match="authentication failed"):
        client_perm.generate("System", "User")


def test_groq_client_maps_rate_limit_error() -> None:
    """Groq RateLimitError maps cleanly to LLMRateLimitError."""
    rate_error = groq.RateLimitError(
        message="Too many requests",
        response=_make_httpx_response(429),
        body=None,
    )
    client = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=_make_injected_client(side_effect=rate_error),
    )

    with pytest.raises(LLMRateLimitError, match="rate limit"):
        client.generate("System", "User")


def test_groq_client_maps_connection_and_timeout_errors() -> None:
    """Groq APIConnectionError and APITimeoutError map to LLMConnectionError."""
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    conn_error = groq.APIConnectionError(message="DNS failed", request=request)
    client_conn = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=_make_injected_client(side_effect=conn_error),
    )
    with pytest.raises(LLMConnectionError, match="Failed to connect"):
        client_conn.generate("System", "User")

    timeout_error = groq.APITimeoutError(request=request)
    client_timeout = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=_make_injected_client(side_effect=timeout_error),
    )
    with pytest.raises(LLMConnectionError, match="Failed to connect"):
        client_timeout.generate("System", "User")


def test_groq_client_maps_api_status_and_malformed_responses() -> None:
    """Server errors and empty/malformed responses map to LLMResponseError."""
    server_error = groq.InternalServerError(
        message="Upstream server error",
        response=_make_httpx_response(500),
        body=None,
    )
    client_500 = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=_make_injected_client(side_effect=server_error),
    )
    with pytest.raises(LLMResponseError, match="error response"):
        client_500.generate("System", "User")

    # Empty choices list
    empty_choices = SimpleNamespace(choices=[], model="llama-3.3-70b-versatile")
    client_empty_choices = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=_make_injected_client(return_value=empty_choices),
    )
    with pytest.raises(LLMResponseError, match="no completion choices"):
        client_empty_choices.generate("System", "User")

    # Empty text content
    empty_content = _make_mock_completion(content="   ")
    client_empty_content = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=_make_injected_client(return_value=empty_content),
    )
    with pytest.raises(LLMResponseError, match="empty or non-text"):
        client_empty_content.generate("System", "User")

    # Malformed usage metadata
    bad_usage = SimpleNamespace(
        model="llama-3.3-70b-versatile",
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="ok"))],
        usage=SimpleNamespace(prompt_tokens="invalid", completion_tokens=1, total_tokens=1),
    )
    client_bad_usage = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key"),
        client=_make_injected_client(return_value=bad_usage),
    )
    with pytest.raises(LLMResponseError, match="malformed token usage"):
        client_bad_usage.generate("System", "User")


# ---------------------------------------------------------------------------
# Secret handling & serialization security tests
# ---------------------------------------------------------------------------


def test_secret_api_key_never_leaks_in_python_or_json_serialization() -> None:
    """GROQ_API_KEY must be masked in Python-mode, JSON-mode, repr, and str outputs."""
    secret = "gsk_super_secret_value_do_not_leak"
    settings = Settings(groq_api_key=secret)
    client = GroqLLMClient(settings=settings, client=_make_injected_client())

    # Settings: Python-mode model_dump, JSON-mode model_dump, model_dump_json, repr/str
    settings_py_dump = settings.model_dump(mode="python")
    settings_json_dump = settings.model_dump(mode="json")
    settings_json_str = settings.model_dump_json()

    assert isinstance(settings_py_dump["groq_api_key"], SecretStr)
    assert secret not in repr(settings_py_dump)
    assert secret not in str(settings_py_dump)
    assert settings_json_dump["groq_api_key"] == "**********"
    assert secret not in str(settings_json_dump)
    assert secret not in settings_json_str
    assert secret not in repr(settings)
    assert secret not in str(settings)

    # GroqClientConfig: Python-mode model_dump, JSON-mode model_dump, model_dump_json, repr/str
    config_py_dump = client.config.model_dump(mode="python")
    config_json_dump = client.config.model_dump(mode="json")
    config_json_str = client.config.model_dump_json()

    assert isinstance(config_py_dump["api_key"], SecretStr)
    assert secret not in repr(config_py_dump)
    assert secret not in str(config_py_dump)
    assert config_json_dump["api_key"] == "**********"
    assert secret not in str(config_json_dump)
    assert secret not in config_json_str
    assert secret not in repr(client.config)
    assert secret not in str(client.config)

    # GroqLLMClient object representation
    assert secret not in repr(client)
    assert secret not in str(client)


def test_secret_api_key_never_leaks_in_error_messages_or_tracebacks() -> None:
    """Exception messages and formatted tracebacks must never expose API keys or raw provider text."""
    secret = "gsk_super_secret_error_leak_check"
    raw_provider_detail = f"sensitive provider payload bearing {secret}"
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")

    provider_cases = [
        (
            groq.AuthenticationError(
                message=raw_provider_detail,
                response=_make_httpx_response(401),
                body=None,
            ),
            LLMAuthenticationError,
        ),
        (
            groq.RateLimitError(
                message=raw_provider_detail,
                response=_make_httpx_response(429),
                body=None,
            ),
            LLMRateLimitError,
        ),
        (
            groq.APIConnectionError(message=raw_provider_detail, request=request),
            LLMConnectionError,
        ),
        (
            groq.InternalServerError(
                message=raw_provider_detail,
                response=_make_httpx_response(500),
                body=None,
            ),
            LLMResponseError,
        ),
        (
            RuntimeError(raw_provider_detail),
            LLMResponseError,
        ),
    ]

    for provider_exc, expected_exc_type in provider_cases:
        client = GroqLLMClient(
            settings=Settings(groq_api_key=secret),
            client=_make_injected_client(side_effect=provider_exc),
        )
        caught_exc = None
        formatted_tb = ""
        try:
            client.generate("System", "User")
        except expected_exc_type as exc:
            caught_exc = exc
            formatted_tb = traceback.format_exc()

        assert caught_exc is not None
        assert caught_exc.__cause__ is None
        assert secret not in str(caught_exc)
        assert "sensitive provider payload" not in str(caught_exc)
        assert secret not in formatted_tb
        assert "sensitive provider payload" not in formatted_tb


# ---------------------------------------------------------------------------
# Reasoning-model token handling & safe diagnostic categorization tests
# ---------------------------------------------------------------------------


def test_groq_reasoning_model_uses_max_completion_tokens_and_falls_back_when_unsupported() -> None:
    """Reasoning models use max_completion_tokens when supported and fall back when SDK lacks it."""
    mock_sdk = _make_injected_client(
        return_value=_make_mock_completion(
            content='{"action":"final_answer","tool_name":null,"arguments":{},"final_answer":"ok","reasoning":"done"}',
            model="openai/gpt-oss-120b",
        )
    )
    client = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key", groq_model="openai/gpt-oss-120b"),
        client=mock_sdk,
    )
    client.generate("Return JSON.", "what is the criteria for emergent 2027")

    kwargs = mock_sdk.chat.completions.create.call_args.kwargs
    assert kwargs["max_completion_tokens"] == 1536
    assert "max_tokens" not in kwargs
    assert kwargs["reasoning_effort"] == "low"

    # Legacy/custom SDK stub without max_completion_tokens or reasoning_effort parameters
    captured: dict = {}

    def _legacy_create(model, messages, temperature, max_tokens):
        captured.update(
            {
                "model": model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        return _make_mock_completion(content="ok", model="openai/gpt-oss-120b")

    legacy_sdk = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_legacy_create))
    )
    legacy_client = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key", groq_model="openai/gpt-oss-120b"),
        client=legacy_sdk,
    )
    assert legacy_client.generate("System", "User").content == "ok"
    assert captured["max_tokens"] == 1536


def test_groq_reasoning_model_retries_once_when_optional_param_rejected_with_400() -> None:
    """If Groq returns HTTP 400 rejecting reasoning_effort, retry once without it and succeed."""
    bad_req = groq.BadRequestError(
        message="Invalid parameter reasoning_effort",
        response=_make_httpx_response(400),
        body={
            "error": {
                "type": "invalid_request_error",
                "code": "invalid_parameter",
                "param": "reasoning_effort",
                "message": "Unsupported parameter reasoning_effort",
            }
        },
    )
    ok_resp = _make_mock_completion(content="recovered", model="openai/gpt-oss-120b")
    mock_sdk = _make_injected_client(side_effect=[bad_req, ok_resp])
    client = GroqLLMClient(
        settings=Settings(groq_api_key="gsk_fake_key", groq_model="openai/gpt-oss-120b"),
        client=mock_sdk,
    )

    resp = client.generate("System", "User")
    assert resp.content == "recovered"
    assert mock_sdk.chat.completions.create.call_count == 2
    first_kwargs = mock_sdk.chat.completions.create.call_args_list[0].kwargs
    second_kwargs = mock_sdk.chat.completions.create.call_args_list[1].kwargs
    assert first_kwargs["reasoning_effort"] == "low"
    assert "reasoning_effort" not in second_kwargs
    assert second_kwargs["max_completion_tokens"] == 1536


def test_groq_error_diagnostics_distinguish_400_413_503_empty_and_never_leak_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """HTTP 400, 413, 503, empty content, missing choices, and malformed usage map distinctly and safely."""
    secret = "gsk_never_expose_in_diagnostics_999"

    # 1. HTTP 400 invalid_request with safe structured provider codes and secret in raw message
    err_400 = groq.BadRequestError(
        message=f"Invalid request secret={secret}",
        response=_make_httpx_response(400),
        body={
            "error": {
                "type": "invalid_request_error",
                "code": "json_validate_failed",
                "param": "response_format",
                "message": f"Sensitive raw prose bearing {secret}",
            }
        },
    )
    client_400 = GroqLLMClient(
        settings=Settings(groq_api_key=secret, groq_model="llama-3.3-70b-versatile"),
        client=_make_injected_client(side_effect=err_400),
    )
    with caplog.at_level(logging.ERROR):
        with pytest.raises(LLMResponseError) as exc_400:
            client_400.generate("System", "User")
    assert exc_400.value.error_category == "invalid_request"
    assert exc_400.value.status_code == 400
    assert exc_400.value.provider_error_type == "invalid_request_error"
    assert exc_400.value.provider_error_code == "json_validate_failed"
    assert exc_400.value.provider_error_param == "response_format"
    assert "json_validate_failed" in caplog.text
    assert secret not in caplog.text
    assert "Sensitive raw prose" not in caplog.text

    # 1b. HTTP 404 NotFoundError (model_not_found) and HTTP 400 model_decommissioned -> model_not_found
    err_404 = groq.NotFoundError(
        message=f"Model not found secret={secret}",
        response=_make_httpx_response(404),
        body={
            "error": {
                "type": "invalid_request_error",
                "code": "model_not_found",
                "param": None,
                "message": f"The model does not exist {secret}",
            }
        },
    )
    client_404 = GroqLLMClient(
        settings=Settings(groq_api_key=secret, groq_model='"llama-3.3-70b-versatile"'),
        client=_make_injected_client(side_effect=err_404),
    )
    assert client_404.config.model == "llama-3.3-70b-versatile"
    with caplog.at_level(logging.ERROR):
        with pytest.raises(LLMResponseError) as exc_404:
            client_404.generate("System", "User")
    assert exc_404.value.error_category == "model_not_found"
    assert exc_404.value.status_code == 404
    assert exc_404.value.provider_error_code == "model_not_found"
    assert "model_not_found" in caplog.text
    assert secret not in caplog.text

    err_decomm = groq.BadRequestError(
        message="Decommissioned",
        response=_make_httpx_response(400),
        body={"error": {"type": "invalid_request_error", "code": "model_decommissioned", "param": "model"}},
    )
    client_decomm = GroqLLMClient(
        settings=Settings(groq_api_key=secret, groq_model="llama-3.3-70b-versatile"),
        client=_make_injected_client(side_effect=err_decomm),
    )
    with pytest.raises(LLMResponseError) as exc_decomm:
        client_decomm.generate("System", "User")
    assert exc_decomm.value.error_category == "model_not_found"
    assert exc_decomm.value.status_code == 400
    assert exc_decomm.value.provider_error_code == "model_decommissioned"

    # 2. HTTP 413 payload_too_large (and empty-content retry must NOT re-send 413)
    err_413 = groq.APIStatusError(
        message="Request too large",
        response=_make_httpx_response(413),
        body={"error": {"type": "tokens", "code": "rate_limit_exceeded"}},
    )
    sdk_empty_then_413 = _make_injected_client(
        side_effect=[_make_mock_completion(content="", model="openai/gpt-oss-120b"), err_413]
    )
    client_413 = GroqLLMClient(
        settings=Settings(groq_api_key=secret, groq_model="openai/gpt-oss-120b"),
        client=sdk_empty_then_413,
    )
    with pytest.raises(LLMResponseError) as exc_413:
        client_413.generate("Return JSON.", "User")
    assert exc_413.value.error_category == "payload_too_large"
    assert exc_413.value.status_code == 413
    assert sdk_empty_then_413.chat.completions.create.call_count == 2  # No 3rd call after 413

    # 3. HTTP 503 provider_outage
    err_503 = groq.APIStatusError(
        message="Unavailable",
        response=_make_httpx_response(503),
        body={"error": {"type": "server_error", "code": "service_unavailable"}},
    )
    client_503 = GroqLLMClient(
        settings=Settings(groq_api_key=secret),
        client=_make_injected_client(side_effect=err_503),
    )
    with pytest.raises(LLMResponseError) as exc_503:
        client_503.generate("System", "User")
    assert exc_503.value.error_category == "provider_outage"
    assert exc_503.value.status_code == 503

    # 4. Empty content -> error_category="empty_content"
    client_empty = GroqLLMClient(
        settings=Settings(groq_api_key=secret),
        client=_make_injected_client(return_value=_make_mock_completion(content="   ")),
    )
    with pytest.raises(LLMResponseError) as exc_empty:
        client_empty.generate("System", "User")
    assert exc_empty.value.error_category == "empty_content"

    # 5. Missing choices -> error_category="missing_choices"
    client_missing = GroqLLMClient(
        settings=Settings(groq_api_key=secret),
        client=_make_injected_client(return_value=SimpleNamespace(choices=[], model="llama-3.3-70b-versatile")),
    )
    with pytest.raises(LLMResponseError) as exc_missing:
        client_missing.generate("System", "User")
    assert exc_missing.value.error_category == "missing_choices"

    # 6. Malformed usage -> error_category="malformed_usage"
    bad_usage = SimpleNamespace(
        model="llama-3.3-70b-versatile",
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="ok"))],
        usage=SimpleNamespace(prompt_tokens="bad", completion_tokens=1, total_tokens=1),
    )
    client_usage = GroqLLMClient(
        settings=Settings(groq_api_key=secret),
        client=_make_injected_client(return_value=bad_usage),
    )
    with pytest.raises(LLMResponseError) as exc_usage:
        client_usage.generate("System", "User")
    assert exc_usage.value.error_category == "malformed_usage"
