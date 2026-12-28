"""Correlation-id policy (DES-0010-C / DES-0010-D).

Valid inbound ids match ``[A-Za-z0-9._:-]{1,128}``. Invalid or absent inbound
ids fall back to ``traveler_id``. Invalid inbound is never echoed raw.
"""

from __future__ import annotations

import re
from typing import Optional

CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def is_valid_correlation_id(value: Optional[str]) -> bool:
    if value is None:
        return False
    if not isinstance(value, str):
        return False
    return CORRELATION_ID_RE.fullmatch(value) is not None


def resolve_correlation_id(
    inbound: Optional[str],
    traveler_id: str,
) -> tuple[str, bool]:
    """Return ``(effective_id, rejected)``.

    - Valid inbound wins.
    - Absent / empty inbound → ``traveler_id``, rejected=False.
    - Invalid inbound → ``traveler_id``, rejected=True.
    """
    if inbound is None:
        return traveler_id, False
    text = inbound.strip() if isinstance(inbound, str) else ""
    if text == "":
        return traveler_id, False
    if is_valid_correlation_id(text):
        return text, False
    return traveler_id, True
