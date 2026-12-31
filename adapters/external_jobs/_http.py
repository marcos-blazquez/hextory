"""Shared stdlib HTTP helpers for DES-0013 ExternalJobPort providers.

Transport defaults to ``urllib.request``. Tests inject a recorded fake.
Secrets never appear in raised ``JobError`` messages.
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Protocol
from urllib.parse import urljoin

from src.domain.traveler import ArtifactRef
from src.policies.redaction import Redactor
from src.ports.external_job import JobError, clamp_tail_lines

SecretLookup = Callable[[str], Optional[str]]

USER_AGENT = "hextory-external-jobs"


@dataclass
class HttpResponse:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    url: str = ""


class HttpTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        body: Optional[bytes] = None,
        timeout: float = 30.0,
        follow_redirects: bool = True,
    ) -> HttpResponse:
        ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


class UrllibTransport:
    """stdlib urllib transport. Redirects are optional so logs 302 can drop auth."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        body: Optional[bytes] = None,
        timeout: float = 30.0,
        follow_redirects: bool = True,
    ) -> HttpResponse:
        req = urllib.request.Request(
            url,
            data=body,
            method=method.upper(),
            headers=dict(headers or {}),
        )
        handlers: list[urllib.request.BaseHandler] = []
        if not follow_redirects:
            handlers.append(_NoRedirect())
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw_headers = {k: v for k, v in resp.headers.items()}
                return HttpResponse(
                    status=int(getattr(resp, "status", 200) or 200),
                    body=resp.read() or b"",
                    headers=raw_headers,
                    url=str(resp.geturl() or url),
                )
        except urllib.error.HTTPError as err:
            raw_headers = {k: v for k, v in (err.headers.items() if err.headers else [])}
            payload = b""
            try:
                payload = err.read() or b""
            except Exception:  # noqa: BLE001
                payload = b""
            return HttpResponse(
                status=int(err.code),
                body=payload,
                headers=raw_headers,
                url=url,
            )
        except urllib.error.URLError as err:
            raise JobError("transport", "http transport failed", retryable=True) from err
        except TimeoutError as err:
            raise JobError("transport", "http timeout", retryable=True) from err


def header_get(headers: Mapping[str, str], name: str) -> str:
    target = name.lower()
    for key, value in headers.items():
        if str(key).lower() == target:
            return str(value)
    return ""


def classify_http_error(
    status: int,
    headers: Mapping[str, str],
    *,
    operation: str,
    redactor: Optional[Redactor] = None,
) -> JobError:
    """DES-0013-I shared HTTP classification."""
    retry_after = header_get(headers, "Retry-After")
    remaining = header_get(headers, "x-ratelimit-remaining")
    if status == 429 or status >= 500:
        err = JobError("transport", f"http {status}", retryable=True)
    elif status == 403 and (remaining == "0" or bool(retry_after)):
        err = JobError("transport", f"http {status} rate limited", retryable=True)
    elif status in {401, 403}:
        err = JobError("auth", f"http {status}", retryable=False)
    elif status == 404:
        err = JobError("not_found", f"http {status}", retryable=False)
    elif 400 <= status < 500:
        code = "start_failed" if operation == "start" else "poll_failed"
        err = JobError(code, f"http {status}", retryable=False)
    else:
        err = JobError("unknown", f"http {status}", retryable=False)
    if redactor is not None:
        err.message = redactor.redact(err.message)
    return err


def raise_for_status(
    response: HttpResponse,
    *,
    operation: str,
    ok: Optional[set[int]] = None,
    redactor: Optional[Redactor] = None,
) -> HttpResponse:
    allowed = ok or {200, 201, 202, 204}
    if response.status in allowed:
        return response
    raise classify_http_error(
        response.status, response.headers, operation=operation, redactor=redactor
    )


def resolve_secret(
    lookup: SecretLookup,
    *,
    spec_refs: list[str],
    explicit_ref: Optional[str] = None,
    default_refs: Optional[list[str]] = None,
) -> tuple[str, str]:
    ref = (explicit_ref or "").strip()
    if not ref:
        refs = list(spec_refs or []) or list(default_refs or [])
        if not refs:
            raise JobError("auth", "missing secret ref", retryable=False)
        ref = refs[0]
    try:
        value = lookup(ref)
    except JobError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise JobError("auth", "secret lookup failed", retryable=False) from exc
    if not value:
        raise JobError("auth", "missing secret", retryable=False)
    return ref, str(value)


def json_path_lite(payload: Any, path: str) -> Any:
    """Dotted keys + decimal indexes only (Q-HJP-1)."""
    if path is None or str(path).strip() == "":
        return payload
    current = payload
    for segment in str(path).split("."):
        if current is None:
            raise KeyError(path)
        if isinstance(current, list):
            if not segment.isdigit():
                raise KeyError(path)
            idx = int(segment)
            if idx < 0 or idx >= len(current):
                raise KeyError(path)
            current = current[idx]
            continue
        if isinstance(current, dict):
            if segment not in current:
                raise KeyError(path)
            current = current[segment]
            continue
        raise KeyError(path)
    return current


def parse_json_body(body: bytes) -> Any:
    if not body:
        return None
    return json.loads(body.decode("utf-8"))


def decode_text(body: bytes) -> str:
    return body.decode("utf-8", errors="replace")


def split_lines(text: str) -> list[str]:
    if text == "":
        return []
    lines = text.splitlines()
    return lines


def tail_lines(lines: list[str], n: int) -> tuple[list[str], bool]:
    requested = int(n)
    cap = clamp_tail_lines(requested)
    truncated = requested > cap or len(lines) > cap
    kept = lines[-cap:] if cap else []
    return kept, truncated


def write_log_artifact(
    artifact_dir: Path | str,
    *,
    adapter: str,
    job_id: str,
    payload: bytes,
) -> ArtifactRef:
    root = Path(artifact_dir)
    try:
        root.mkdir(parents=True, exist_ok=True)
        path = root / f"{adapter}-{job_id}.logs"
        path.write_bytes(payload)
    except OSError as exc:
        raise JobError("unknown", "artifact write failed", retryable=False) from exc
    digest = hashlib.sha256(payload).hexdigest()
    return ArtifactRef(
        kind="external_job_logs",
        uri=path.resolve().as_uri(),
        digest=f"sha256:{digest}",
    )


def join_url(base: str, path: str) -> str:
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return urljoin(base.rstrip("/") + "/", path.lstrip("/"))


def strip_auth_headers(headers: Mapping[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in headers.items():
        if str(key).lower() == "authorization":
            continue
        out[str(key)] = str(value)
    return out


def follow_redirect_without_auth(
    transport: HttpTransport,
    response: HttpResponse,
    *,
    timeout: float = 30.0,
) -> HttpResponse:
    location = header_get(response.headers, "Location")
    if not location:
        raise JobError("poll_failed", "redirect missing location", retryable=False)
    target = join_url(response.url or "", location)
    return transport.request(
        "GET",
        target,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        timeout=timeout,
        follow_redirects=True,
    )
