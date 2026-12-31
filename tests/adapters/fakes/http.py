"""Shared recorded HTTP types for DES-0013 fakes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional


@dataclass
class RecordedRequest:
    method: str
    url: str
    headers: dict[str, str]
    body: Optional[bytes]


@dataclass
class FakeResponse:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    url: str = ""


class ScriptedTransport:
    """Return queued responses and record every request. Never opens a socket."""

    def __init__(self, responses: Optional[list[FakeResponse]] = None) -> None:
        self.responses = list(responses or [])
        self.requests: list[RecordedRequest] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        body: Optional[bytes] = None,
        timeout: float = 30.0,
        follow_redirects: bool = True,
    ) -> FakeResponse:
        del timeout, follow_redirects
        self.requests.append(
            RecordedRequest(
                method=method.upper(),
                url=url,
                headers={str(k): str(v) for k, v in dict(headers or {}).items()},
                body=body,
            )
        )
        if not self.responses:
            return FakeResponse(status=500, body=b'{"message":"no scripted response"}', url=url)
        resp = self.responses.pop(0)
        if not resp.url:
            resp.url = url
        return resp
