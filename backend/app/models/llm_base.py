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


class LLMConnectionError(LLMError):
    """Raised when connecting to or timing out against the LLM provider fails."""


class LLMResponseError(LLMError):
    """Raised when the LLM provider returns an unexpected, empty, or error response."""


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
