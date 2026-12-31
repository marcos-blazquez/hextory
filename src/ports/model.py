"""ModelPort — typed completion boundary (DES-0014-A/B/C).

``LlmPort.complete(prompt) -> str`` remains the compatibility façade (Q-MDL-1).
Adapters live under ``adapters/``; this module never imports them.
"""

from __future__ import annotations

from typing import Any, Literal, Optional, Protocol, Union

from pydantic import BaseModel, Field, field_validator

ModelErrorCode = Literal[
    "timeout",
    "auth",
    "transport",
    "invalid_request",
    "schema",
    "unknown",
]

MODEL_ERROR_CODES: frozenset[str] = frozenset(
    {
        "timeout",
        "auth",
        "transport",
        "invalid_request",
        "schema",
        "unknown",
    }
)

DEFAULT_MODEL_ID = "default"
DEFAULT_MAX_TOKENS = 1024
DEFAULT_TEMPERATURE = 0.0
DEFAULT_TIMEOUT_S = 60.0


class ModelMessage(BaseModel):
    role: str
    content: str


class ModelUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


class ModelRequest(BaseModel):
    """Serializable completion request. ``secret_refs`` are names only."""

    model_id: str = DEFAULT_MODEL_ID
    messages: list[ModelMessage] = Field(default_factory=list)
    prompt: Optional[str] = None
    max_tokens: int = DEFAULT_MAX_TOKENS
    temperature: float = DEFAULT_TEMPERATURE
    timeout_s: float = DEFAULT_TIMEOUT_S
    json_schema: Optional[dict[str, Any]] = None
    secret_refs: list[str] = Field(default_factory=list)

    @field_validator("messages", mode="before")
    @classmethod
    def _coerce_messages(cls, value: Any) -> Any:
        if value is None:
            return []
        return value

    def prompt_text(self) -> str:
        if self.prompt:
            return self.prompt
        if not self.messages:
            return ""
        for message in reversed(self.messages):
            if message.role == "user":
                return message.content
        return self.messages[-1].content


class ModelResponse(BaseModel):
    text: str
    json_body: Optional[Any] = Field(default=None, alias="json")
    usage: ModelUsage = Field(default_factory=ModelUsage)
    latency_ms: int = 0
    model_id: str = DEFAULT_MODEL_ID
    finish_reason: str = "stop"

    model_config = {"populate_by_name": True}


class ModelError(Exception):
    """Adapter / transport failure. ``message`` must never contain secrets."""

    def __init__(
        self,
        code: ModelErrorCode | str,
        message: str = "",
        *,
        retryable: bool = False,
    ) -> None:
        normalized = str(code) if str(code) in MODEL_ERROR_CODES else "unknown"
        self.code = normalized
        self.message = message
        self.retryable = bool(retryable)
        super().__init__(f"{self.code}: {self.message}" if self.message else self.code)


class ModelPort(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse:
        ...


class NullModel:
    """No-op model; returns empty text. Safe default when no adapter is wired."""

    def complete(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(
            text="",
            usage=ModelUsage(),
            latency_ms=0,
            model_id=request.model_id,
            finish_reason="stop",
        )


def request_from_prompt(
    prompt: str,
    *,
    model_id: str = DEFAULT_MODEL_ID,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    temperature: float = DEFAULT_TEMPERATURE,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    json_schema: Optional[dict[str, Any]] = None,
    secret_refs: Optional[list[str]] = None,
) -> ModelRequest:
    return ModelRequest(
        model_id=model_id,
        messages=[ModelMessage(role="user", content=prompt)],
        prompt=prompt,
        max_tokens=max_tokens,
        temperature=temperature,
        timeout_s=timeout_s,
        json_schema=json_schema,
        secret_refs=list(secret_refs or []),
    )


MessageLike = Union[ModelMessage, dict[str, Any]]
