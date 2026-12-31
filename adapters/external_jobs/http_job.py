"""Generic HTTP ExternalJobPort adapter (DES-0013).

Configurable start/poll/logs/cancel URL templates, Bearer auth from
``secret_ref``, and JSON-path-lite state mapping.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional

from src.policies.redaction import Redactor
from src.ports.external_job import (
    JobError,
    JobHandle,
    JobLogs,
    JobSpec,
    JobState,
    JobStatus,
    LogMode,
    LogModeKind,
    is_terminal,
)

from adapters.external_jobs._http import (
    USER_AGENT,
    HttpTransport,
    SecretLookup,
    UrllibTransport,
    decode_text,
    json_path_lite,
    parse_json_body,
    raise_for_status,
    resolve_secret,
    split_lines,
    tail_lines,
    write_log_artifact,
)

ADAPTER_ID = "http_job"

_DEFAULT_STATE_MAP = {
    "queued": JobState.QUEUED,
    "running": JobState.RUNNING,
    "succeeded": JobState.SUCCEEDED,
    "failed": JobState.FAILED,
    "cancelled": JobState.CANCELLED,
    "timed_out": JobState.TIMED_OUT,
}


class HttpJobExternalJobs:
    """ExternalJobPort over a templated HTTP job API."""

    adapter_id = ADAPTER_ID

    def __init__(
        self,
        *,
        secret_lookup: SecretLookup,
        start_url: str,
        poll_url: str,
        logs_url: str,
        cancel_url: str,
        start_method: str = "POST",
        poll_method: str = "GET",
        logs_method: str = "GET",
        cancel_method: str = "POST",
        auth_header: str = "Authorization",
        auth_scheme: str = "Bearer",
        secret_ref: Optional[str] = None,
        job_id_path: str = "id",
        state_path: str = "state",
        state_map: Optional[Mapping[str, JobState | str]] = None,
        logs_path: Optional[str] = None,
        idempotency_header: str = "Idempotency-Key",
        api_base: str = "",
        artifact_dir: str | Path | None = None,
        transport: Optional[HttpTransport] = None,
        default_secret_refs: Optional[list[str]] = None,
        timeout_s: float = 30.0,
    ) -> None:
        self._lookup = secret_lookup
        self._start_url = start_url
        self._poll_url = poll_url
        self._logs_url = logs_url
        self._cancel_url = cancel_url
        self._start_method = start_method
        self._poll_method = poll_method
        self._logs_method = logs_method
        self._cancel_method = cancel_method
        self._auth_header = auth_header
        self._auth_scheme = auth_scheme
        self._secret_ref = secret_ref
        self._job_id_path = job_id_path
        self._state_path = state_path
        self._state_map = dict(state_map or _DEFAULT_STATE_MAP)
        self._logs_path = logs_path
        self._idempotency_header = idempotency_header
        self._api_base = api_base.rstrip("/")
        self._artifact_dir = Path(artifact_dir or Path.cwd() / ".hextory-external-jobs")
        self._transport = transport or UrllibTransport()
        self._default_secret_refs = list(default_secret_refs or [])
        self._timeout_s = float(timeout_s)
        self._by_key: dict[str, JobHandle] = {}
        self._redactor = Redactor()

    def start(self, spec: JobSpec) -> JobHandle:
        key = (spec.idempotency_key or "").strip()
        if not key:
            raise JobError("start_failed", "idempotency_key required", retryable=False)
        cached = self._by_key.get(key)
        if cached is not None:
            return cached
        token = self._token(spec)
        url = self._render(self._start_url, job_id="", idempotency_key=key)
        body = {
            "kind": spec.kind,
            "inputs": spec.inputs,
            "idempotency_key": key,
            "labels": spec.labels,
        }
        response = self._call(
            self._start_method,
            url,
            token=token,
            operation="start",
            body=body,
            extra_headers={self._idempotency_header: key},
        )
        try:
            payload = parse_json_body(response.body)
            job_id = json_path_lite(payload, self._job_id_path)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise JobError("start_failed", "job id missing from start response", retryable=False) from exc
        if job_id is None or str(job_id) == "":
            raise JobError("start_failed", "job id missing from start response", retryable=False)
        handle = JobHandle(adapter=ADAPTER_ID, job_id=str(job_id), idempotency_key=key)
        self._by_key[key] = handle
        return handle

    def poll(self, handle: JobHandle) -> JobStatus:
        token = self._token_for_handle()
        url = self._render(
            self._poll_url, job_id=handle.job_id, idempotency_key=handle.idempotency_key
        )
        response = self._call(self._poll_method, url, token=token, operation="poll")
        try:
            payload = parse_json_body(response.body)
            raw_state = json_path_lite(payload, self._state_path)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise JobError("poll_failed", "state path missing", retryable=False) from exc
        if raw_state is None or str(raw_state) == "":
            raise JobError("poll_failed", "state path missing", retryable=False)
        state = self._map_state(raw_state)
        exit_code = None
        if state == JobState.SUCCEEDED:
            exit_code = 0
        elif state == JobState.FAILED:
            exit_code = 1
        return JobStatus(
            state=state,
            exit_code=exit_code,
            provider_state=self._redactor.redact(str(raw_state)),
            detail="",
        )

    def fetch_logs(self, handle: JobHandle, mode: LogMode) -> JobLogs:
        if mode.kind == LogModeKind.NONE:
            return JobLogs(mode=mode, lines=[], truncated=False)
        token = self._token_for_handle()
        url = self._render(
            self._logs_url, job_id=handle.job_id, idempotency_key=handle.idempotency_key
        )
        response = self._call(self._logs_method, url, token=token, operation="fetch_logs")
        lines = self._logs_from_body(response.body)
        if mode.kind == LogModeKind.FULL:
            artifact = write_log_artifact(
                self._artifact_dir,
                adapter=ADAPTER_ID,
                job_id=handle.job_id,
                payload=response.body,
            )
            return JobLogs(mode=mode, lines=[], artifact=artifact, truncated=False)
        kept, truncated = tail_lines(lines, mode.lines)
        return JobLogs(
            mode=LogMode.tail(mode.lines),
            lines=self._redactor.redact_lines(kept),
            truncated=truncated,
        )

    def cancel(self, handle: JobHandle) -> JobStatus:
        current = self.poll(handle)
        if is_terminal(current.state):
            return current
        token = self._token_for_handle()
        url = self._render(
            self._cancel_url, job_id=handle.job_id, idempotency_key=handle.idempotency_key
        )
        self._call(self._cancel_method, url, token=token, operation="cancel")
        return self.poll(handle)

    def _token(self, spec: JobSpec) -> str:
        _ref, value = resolve_secret(
            self._lookup,
            spec_refs=list(spec.secret_refs or []),
            explicit_ref=self._secret_ref,
            default_refs=self._default_secret_refs,
        )
        self._redactor.register([value])
        return value

    def _token_for_handle(self) -> str:
        dummy = JobSpec(
            kind=ADAPTER_ID,
            secret_refs=self._default_secret_refs
            or ([self._secret_ref] if self._secret_ref else ["http_token"]),
        )
        return self._token(dummy)

    def _map_state(self, raw: Any) -> JobState | str:
        token = str(raw)
        if token in self._state_map:
            mapped = self._state_map[token]
            if isinstance(mapped, JobState):
                return mapped
            try:
                return JobState(str(mapped))
            except ValueError:
                return str(mapped)
        try:
            return JobState(token)
        except ValueError:
            return token

    def _render(self, template: str, *, job_id: str, idempotency_key: str) -> str:
        rendered = template.format(job_id=job_id, idempotency_key=idempotency_key)
        if self._api_base and not rendered.startswith("http"):
            return f"{self._api_base}/{rendered.lstrip('/')}"
        return rendered

    def _headers(self, token: str, extra: Optional[Mapping[str, str]] = None) -> dict[str, str]:
        value = f"{self._auth_scheme} {token}".strip() if self._auth_scheme else token
        headers = {
            self._auth_header: value,
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
        }
        if extra:
            headers.update({str(k): str(v) for k, v in extra.items()})
        return headers

    def _call(
        self,
        method: str,
        url: str,
        *,
        token: str,
        operation: str,
        body: Optional[dict[str, Any]] = None,
        extra_headers: Optional[Mapping[str, str]] = None,
    ):
        raw = None if body is None else json.dumps(body).encode("utf-8")
        try:
            response = self._transport.request(
                method,
                url,
                headers=self._headers(token, extra_headers),
                body=raw,
                timeout=self._timeout_s,
            )
        except JobError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise JobError("transport", "http transport failed", retryable=True) from exc
        return raise_for_status(response, operation=operation, redactor=self._redactor)

    def _logs_from_body(self, body: bytes) -> list[str]:
        if self._logs_path:
            try:
                payload = parse_json_body(body)
                extracted = json_path_lite(payload, self._logs_path)
            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                raise JobError("poll_failed", "logs path missing", retryable=False) from exc
            if isinstance(extracted, list):
                return [str(item) for item in extracted]
            return split_lines(str(extracted))
        return split_lines(decode_text(body))
