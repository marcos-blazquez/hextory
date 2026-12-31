"""LLM port — optional model assist for departments (DES-0002 / Q-LLM-1).

``NullLlm`` remains the default for tests. ``ScriptedLlm`` gives deterministic
prompt→response maps without cloud keys. Concrete adapters (echo / env) live
under ``adapters/local``; ``src/`` never imports them.

DES-0014 / Q-MDL-1: ``LlmPort.complete(prompt) -> str`` stays a façade.
``ModelBackedLlm`` wraps a ``ModelPort`` for callers that still speak strings.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Protocol

from src.ports.model import DEFAULT_MODEL_ID, ModelPort, request_from_prompt


class LlmPort(Protocol):
    def complete(self, prompt: str, **kwargs: Any) -> str:
        ...


class NullLlm:
    """No-op LLM; returns empty string. Safe default for tests."""

    def complete(self, prompt: str, **kwargs: Any) -> str:
        return ""


class ScriptedLlm:
    """Deterministic fake: exact prompt match, optional prefix/default.

    Useful in unit/behavior tests without network or API keys.
    """

    def __init__(
        self,
        scripts: Optional[Mapping[str, str]] = None,
        *,
        default: str = "",
        prefix_scripts: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._scripts = dict(scripts or {})
        self._prefix = dict(prefix_scripts or {})
        self._default = default
        self.calls: list[str] = []

    def complete(self, prompt: str, **kwargs: Any) -> str:
        self.calls.append(prompt)
        if prompt in self._scripts:
            return self._scripts[prompt]
        for prefix, response in self._prefix.items():
            if prompt.startswith(prefix):
                return response
        return self._default


# Alias kept for callers who prefer FakeLlm naming.
FakeLlm = ScriptedLlm


class ModelBackedLlm:
    """``LlmPort`` façade over ``ModelPort`` (DES-0014-A / Q-MDL-1)."""

    def __init__(
        self,
        model: ModelPort,
        *,
        default_model_id: str = DEFAULT_MODEL_ID,
    ) -> None:
        self._model = model
        self._default_model_id = default_model_id

    def complete(self, prompt: str, **kwargs: Any) -> str:
        model_id = str(kwargs.get("model_id") or self._default_model_id)
        request = request_from_prompt(
            prompt,
            model_id=model_id,
            max_tokens=int(kwargs.get("max_tokens") or 1024),
            temperature=float(kwargs.get("temperature") or 0),
            timeout_s=float(kwargs.get("timeout_s") or 60),
        )
        return self._model.complete(request).text
