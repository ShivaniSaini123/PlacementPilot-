"""Provider-agnostic LLM client interface, response models, and exception hierarchy."""

from abc import ABC, abstractmethod
from typing import Optional

from pydantic import BaseModel, Field


class LLMError(Exception):
    """Base exception for all LLM client errors."""


class LLMConfigurationError(LLMError):
    """Raised when LLM client configuration or call arguments are invalid."""


class LLMAuthenticationError(LLMError):
    """Raised when the LLM provider rejects credentials or permissions."""


class LLMRateLimitError(LLMError):
    """Raised when the LLM provider rejects a request due to rate or quota limits."""

    def __init__(
        self,
        message: str,
        *,
        is_daily_quota: bool = False,
        retry_after_seconds: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.is_daily_quota = is_daily_quota
        self.retry_after_seconds = retry_after_seconds


class LLMConnectionError(LLMError):
    """Raised when connecting to or timing out against the LLM provider fails."""

    def __init__(self, message: str, *, is_timeout: bool = False) -> None:
        super().__init__(message)
        self.is_timeout = is_timeout


class LLMResponseError(LLMError):
    """Raised when the LLM provider returns an unexpected, empty, or error response."""

    def __init__(
        self,
        message: str,
        *,
        error_category: str = "response_error",
        status_code: Optional[int] = None,
        provider_error_type: Optional[str] = None,
        provider_error_code: Optional[str] = None,
        provider_error_param: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.error_category = error_category
        self.status_code = status_code
        self.provider_error_type = provider_error_type
        self.provider_error_code = provider_error_code
        self.provider_error_param = provider_error_param


class LLMUsage(BaseModel):
    """Token accounting metadata returned by an LLM completion call."""

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class LLMResponse(BaseModel):
    """Structured response interface returned by all LLM client implementations."""

    content: str = Field(..., min_length=1)
    model: str = Field(..., min_length=1)
    provider: str = Field(..., min_length=1)
    finish_reason: Optional[str] = None
    usage: Optional[LLMUsage] = None


class BaseLLMClient(ABC):
    """Abstract interface for modular LLM providers (e.g., Groq, future Ollama)."""

    provider: str

    @abstractmethod
    def generate(
        self,
        system_prompt: str,
        user_message: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        """Send system and user messages to the model and return a structured LLMResponse."""
