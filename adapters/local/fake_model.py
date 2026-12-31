"""Local fake ModelPort for tests and offline runs (DES-0014-N).

Scripted exact / prefix prompt match (same idea as ``ScriptedLlm``), scripted
usage + latency, injectable ``ModelError``, optional JSON body. Deterministic.
No network and no provider keys.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Optional

from src.ports.model import (
    ModelError,
    ModelRequest,
    ModelResponse,
    ModelUsage,
)


class FakeModel:
    """Deterministic in-process ModelPort."""

    def __init__(
        self,
        scripts: Optional[Mapping[str, str]] = None,
        *,
        default: str = "",
        prefix_scripts: Optional[Mapping[str, str]] = None,
        usage: Optional[Mapping[str, int]] = None,
        latency_ms: int = 1,
        error: Optional[ModelError] = None,
        json_body: Any = None,
        secrets: Optional[Mapping[str, str]] = None,
        finish_reason: str = "stop",
    ) -> None:
        self._scripts = dict(scripts or {})
        self._prefix = dict(prefix_scripts or {})
        self._default = default
        self._usage = ModelUsage(
            input_tokens=int((usage or {}).get("input_tokens", 0)),
            output_tokens=int((usage or {}).get("output_tokens", 0)),
            total_tokens=int((usage or {}).get("total_tokens", 0)),
        )
        if self._usage.total_tokens == 0:
            self._usage.total_tokens = (
                self._usage.input_tokens + self._usage.output_tokens
            )
        self._latency_ms = int(latency_ms)
        self._error = error
        self._json_body = json_body
        self._secrets = dict(secrets or {})
        self._finish_reason = finish_reason
        self.calls: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls.append(request)
        for ref in request.secret_refs:
            if ref not in self._secrets or self._secrets[ref] == "":
                raise ModelError("auth", f"missing secret ref {ref}")
        if self._error is not None:
            raise self._error
        prompt = request.prompt_text()
        text = self._lookup(prompt)
        parsed = self._json_body
        if parsed is None and text:
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError, json.JSONDecodeError):
                parsed = None
        return ModelResponse(
            text=text,
            json=parsed,
            usage=self._usage.model_copy(),
            latency_ms=self._latency_ms,
            model_id=request.model_id,
            finish_reason=self._finish_reason,
        )

    def _lookup(self, prompt: str) -> str:
        if prompt in self._scripts:
            return self._scripts[prompt]
        for prefix, response in self._prefix.items():
            if prompt.startswith(prefix):
                return response
        return self._default
