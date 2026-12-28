"""Local fake ExternalJobPort for tests and offline runs (DES-0011-I).

Scriptable state timelines, log bodies, injectable ``JobError``s, cancel, and
an in-memory idempotency map. Deterministic: each ``poll`` advances the
timeline by one step. No network, no provider SDK.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Mapping, Optional, Sequence

from src.domain.traveler import ArtifactRef
from src.ports.external_job import (
    JobError,
    JobHandle,
    JobLogs,
    JobSpec,
    JobState,
    JobStatus,
    LogMode,
    LogModeKind,
    clamp_tail_lines,
)

ADAPTER_ID = "fake"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_state(raw: str | JobState) -> JobState | str:
    if isinstance(raw, JobState):
        return raw
    try:
        return JobState(str(raw))
    except ValueError:
        return str(raw)


@dataclass
class FakeJobScript:
    """Per-kind timeline. A non-terminal last state sticks (for timeout tests)."""

    timeline: list[str | JobState] = field(
        default_factory=lambda: [JobState.QUEUED, JobState.RUNNING, JobState.SUCCEEDED]
    )
    logs: list[str] = field(default_factory=list)
    detail: str = ""
    provider_state: str = ""
    ignore_cancel: bool = False


@dataclass
class _JobRecord:
    handle: JobHandle
    kind: str
    timeline: list[str | JobState]
    index: int = 0
    logs: list[str] = field(default_factory=list)
    detail: str = ""
    provider_state: str = ""
    ignore_cancel: bool = False
    cancelled: bool = False
    started_at: datetime = field(default_factory=_utcnow)
    finished_at: Optional[datetime] = None

    def current_raw(self) -> str | JobState:
        if self.cancelled:
            return JobState.CANCELLED
        if not self.timeline:
            return JobState.SUCCEEDED
        idx = min(self.index, len(self.timeline) - 1)
        return self.timeline[idx]

    def current_status(self) -> JobStatus:
        raw = self.current_raw()
        parsed = _parse_state(raw)
        if isinstance(parsed, JobState):
            state: JobState | str = parsed
            provider = self.provider_state or parsed.value
        else:
            # Surface an unmapped provider token; kernel maps unknown → error.
            state = str(parsed)
            provider = str(parsed)
        terminal = isinstance(parsed, JobState) and parsed in {
            JobState.SUCCEEDED,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.TIMED_OUT,
        }
        if terminal and self.finished_at is None:
            self.finished_at = _utcnow()
        exit_code = None
        if parsed == JobState.SUCCEEDED:
            exit_code = 0
        elif parsed == JobState.FAILED:
            exit_code = 1
        return JobStatus(
            state=state,
            started_at=self.started_at,
            finished_at=self.finished_at,
            exit_code=exit_code,
            detail=self.detail,
            provider_state=provider,
        )


class FakeExternalJobs:
    """In-memory ExternalJobPort. First subject of the shared contract suite."""

    adapter_id = ADAPTER_ID

    def __init__(
        self,
        scripts: Optional[Mapping[str, FakeJobScript | Sequence[str | JobState]]] = None,
        *,
        default_script: Optional[FakeJobScript | Sequence[str | JobState]] = None,
        logs: Optional[Mapping[str, Sequence[str]]] = None,
        secret_values: Optional[Mapping[str, str]] = None,
        start_error: Optional[JobError] = None,
        poll_errors: Optional[Sequence[Optional[JobError]]] = None,
        fetch_error: Optional[JobError] = None,
        cancel_error: Optional[JobError] = None,
    ) -> None:
        self._scripts = dict(scripts or {})
        self._default = default_script or FakeJobScript()
        self._logs = {k: list(v) for k, v in (logs or {}).items()}
        self._secrets = dict(secret_values or {})
        self.start_error = start_error
        self._poll_errors = list(poll_errors or [])
        self.fetch_error = fetch_error
        self.cancel_error = cancel_error

        self._by_key: dict[str, JobHandle] = {}
        self._jobs: dict[str, _JobRecord] = {}
        self._next_id = 1
        self._log_store: dict[str, list[str]] = {}

        self.start_calls = 0
        self.poll_calls = 0
        self.fetch_logs_calls = 0
        self.cancel_calls = 0
        self.started_keys: list[str] = []

    @property
    def underlying_job_count(self) -> int:
        return len(self._jobs)

    def job_state(self, handle: JobHandle) -> str:
        rec = self._require(handle)
        raw = rec.current_raw()
        return raw.value if isinstance(raw, JobState) else str(raw)

    def _script_for(self, kind: str) -> FakeJobScript:
        raw = self._scripts.get(kind, self._default)
        if isinstance(raw, FakeJobScript):
            script = raw
        else:
            script = FakeJobScript(timeline=list(raw))
        if kind in self._logs and not script.logs:
            script = FakeJobScript(
                timeline=list(script.timeline),
                logs=list(self._logs[kind]),
                detail=script.detail,
                provider_state=script.provider_state,
                ignore_cancel=script.ignore_cancel,
            )
        return script

    def _require(self, handle: JobHandle) -> _JobRecord:
        rec = self._jobs.get(handle.job_id)
        if rec is None or rec.handle.idempotency_key != handle.idempotency_key:
            raise JobError("not_found", "unknown job handle", retryable=False)
        return rec

    def start(self, spec: JobSpec) -> JobHandle:
        self.start_calls += 1
        if self.start_error is not None:
            raise self.start_error
        for ref in spec.secret_refs:
            if ref not in self._secrets:
                raise JobError("auth", f"missing secret ref {ref}", retryable=False)
        key = spec.idempotency_key or ""
        if not key:
            raise JobError("start_failed", "idempotency_key required", retryable=False)
        self.started_keys.append(key)
        existing = self._by_key.get(key)
        if existing is not None:
            return existing
        script = self._script_for(spec.kind)
        job_id = f"job-{self._next_id}"
        self._next_id += 1
        handle = JobHandle(adapter=self.adapter_id, job_id=job_id, idempotency_key=key)
        rec = _JobRecord(
            handle=handle,
            kind=spec.kind,
            timeline=list(script.timeline),
            logs=list(script.logs or self._logs.get(spec.kind, [])),
            detail=script.detail,
            provider_state=script.provider_state,
            ignore_cancel=script.ignore_cancel,
        )
        self._jobs[job_id] = rec
        self._by_key[key] = handle
        self._log_store[job_id] = list(rec.logs)
        return handle

    def poll(self, handle: JobHandle) -> JobStatus:
        self.poll_calls += 1
        if self._poll_errors:
            err = self._poll_errors.pop(0)
            if err is not None:
                raise err
        rec = self._require(handle)
        status = rec.current_status()
        raw = rec.current_raw()
        parsed = _parse_state(raw)
        terminal = isinstance(parsed, JobState) and parsed in {
            JobState.SUCCEEDED,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.TIMED_OUT,
        }
        unmapped = not isinstance(parsed, JobState)
        if (
            not rec.cancelled
            and not terminal
            and not unmapped
            and rec.index < len(rec.timeline) - 1
        ):
            rec.index += 1
        return status

    def fetch_logs(self, handle: JobHandle, mode: LogMode) -> JobLogs:
        self.fetch_logs_calls += 1
        if self.fetch_error is not None:
            raise self.fetch_error
        rec = self._require(handle)
        body = list(self._log_store.get(handle.job_id, rec.logs))
        if mode.kind == LogModeKind.NONE:
            return JobLogs(mode=mode, lines=[], truncated=False)
        if mode.kind == LogModeKind.FULL:
            digest = hashlib.sha256("\n".join(body).encode("utf-8")).hexdigest()
            artifact = ArtifactRef(
                kind="external_job_logs",
                uri=f"memory://external-job-logs/{handle.adapter}/{handle.job_id}",
                digest=f"sha256:{digest}",
            )
            return JobLogs(mode=mode, lines=[], artifact=artifact, truncated=False)
        requested = int(mode.lines)
        cap = clamp_tail_lines(requested)
        truncated = requested > cap or len(body) > cap
        tail = body[-cap:] if cap else []
        if requested > cap:
            truncated = True
        return JobLogs(
            mode=LogMode.tail(cap),
            lines=tail,
            truncated=truncated,
        )

    def cancel(self, handle: JobHandle) -> JobStatus:
        self.cancel_calls += 1
        if self.cancel_error is not None:
            raise self.cancel_error
        rec = self._require(handle)
        raw = rec.current_raw()
        parsed = _parse_state(raw)
        terminal = isinstance(parsed, JobState) and parsed in {
            JobState.SUCCEEDED,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.TIMED_OUT,
        }
        if terminal:
            return rec.current_status()
        if rec.ignore_cancel:
            return rec.current_status()
        rec.cancelled = True
        rec.finished_at = _utcnow()
        return rec.current_status()
