"""Kernel-enforced secret redaction (DES-0011-D).

Every string that leaves the ExternalJobPort boundary — log lines, error
messages, status detail, routing notes — passes through :class:`Redactor`.
Adapters never decide masking. Secret *values* are registered with the
redactor; ``JobSpec`` carries names only.
"""

from __future__ import annotations

import base64
import re
from typing import Iterable, Optional
from urllib.parse import quote

REDACTED = "***"

_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-+/=]+")
_KV_RE = re.compile(
    r"(?i)\b(password|passwd|token|secret|api[_-]?key)\s*[=:]\s*([^\s,;]+)"
)
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)


def _secret_forms(value: str) -> list[str]:
    """Exact, URL-encoded, and base64 forms of one secret value."""
    if not value:
        return []
    forms = {value, quote(value, safe=""), quote(value)}
    try:
        encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
        forms.add(encoded)
        forms.add(encoded.rstrip("="))
    except (UnicodeError, ValueError):
        pass
    forms.discard("")
    return sorted(forms, key=lambda item: (-len(item), item))


class Redactor:
    """Mask registered secret values and built-in credential patterns."""

    def __init__(self, secrets: Optional[Iterable[str]] = None) -> None:
        self._forms: list[str] = []
        if secrets:
            self.register(secrets)

    def register(self, secrets: Iterable[str]) -> None:
        seen = set(self._forms)
        for secret in secrets:
            for form in _secret_forms(str(secret)):
                if form not in seen:
                    self._forms.append(form)
                    seen.add(form)
        self._forms.sort(key=lambda item: (-len(item), item))

    def redact(self, text: Optional[str]) -> str:
        if text is None:
            return ""
        out = str(text)
        for form in self._forms:
            if form:
                out = out.replace(form, REDACTED)
        out = _PRIVATE_KEY_RE.sub(REDACTED, out)
        out = _BEARER_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", out)
        out = _KV_RE.sub(lambda m: f"{m.group(1)}={REDACTED}", out)
        return out

    def redact_lines(self, lines: Iterable[str]) -> list[str]:
        return [self.redact(line) for line in lines]

    def contains_secret(self, text: str) -> bool:
        """True when any registered secret form is still present (test helper)."""
        blob = str(text)
        return any(form and form in blob for form in self._forms)
