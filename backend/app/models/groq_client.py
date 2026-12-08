"""Groq LLM client implementation built on the official Groq Python SDK."""

from typing import Any, Optional, Union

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

PLACEHOLDER_API_KEYS = frozenset({"your_groq_api_key_here", "changeme", "replace_me"})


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

        try:
            completion = self._client.chat.completions.create(
                model=self.config.model,
                messages=messages,
                temperature=effective_temperature,
                max_tokens=effective_max_tokens,
            )
        except (groq.AuthenticationError, groq.PermissionDeniedError):
            raise LLMAuthenticationError(
                "Groq authentication failed. Verify that GROQ_API_KEY is valid "
                "and has permission to access the configured model."
            ) from None
        except groq.RateLimitError:
            raise LLMRateLimitError(
                "Groq rate limit exceeded. Please retry after a short delay."
            ) from None
        except (groq.APITimeoutError, groq.APIConnectionError):
            raise LLMConnectionError(
                "Failed to connect to Groq API. Check network connectivity and try again."
            ) from None
        except (
            groq.APIResponseValidationError,
            groq.APIStatusError,
            groq.APIError,
            groq.GroqError,
        ):
            raise LLMResponseError(
                "Groq API returned an unexpected error response."
            ) from None
        except Exception:
            raise LLMResponseError(
                "Unexpected error occurred during the Groq completion request."
            ) from None

        return self._parse_completion(completion)

    def _parse_completion(self, completion: Any) -> LLMResponse:
        """Validate and extract a clean LLMResponse from the Groq SDK response object."""
        choices = getattr(completion, "choices", None)
        if not choices or not isinstance(choices, list):
            raise LLMResponseError(
                "Groq returned an unexpected response with no completion choices."
            )

        first_choice = choices[0]
        message = getattr(first_choice, "message", None)
        raw_content = getattr(message, "content", None) if message is not None else None
        if not isinstance(raw_content, str) or not raw_content.strip():
            raise LLMResponseError(
                "Groq returned an empty or non-text completion message."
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
                    "Groq returned malformed token usage metadata."
                ) from None

        return LLMResponse(
            content=raw_content.strip(),
            model=str(response_model),
            provider=self.provider,
            finish_reason=str(finish_reason) if finish_reason is not None else None,
            usage=usage,
        )
