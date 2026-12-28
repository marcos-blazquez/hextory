"""External job driver, outcome policy, and station application (DES-0011).

Pure module: injected ``ExternalJobPort``, ``Clock``, ``Sleeper``, ``Redactor``,
and ``MetricsPort``. No adapter, HTTP, or provider imports.

Timeouts are kernel-enforced. Outcome mapping is deterministic:
``succeeded`` → success; ``failed`` → failure; ``cancelled`` / ``timed_out`` /
``JobError`` / unknown → error.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Optional

from src.domain.statuses import QualityResult, RoutingDecision, TravelerStatus
from src.domain.traveler import (
    ArtifactRef,
    DefectReport,
    DigitalTraveler,
    QualityReport,
    utc_now,
)
from src.policies.redaction import Redactor
from src.policies.rework import next_status_after_fail
from src.ports.clock import Clock, Sleeper, SystemClock, SystemSleeper
from src.ports.external_job import (
    DEFAULT_DEADLINE_S,
    DEFAULT_LOG_TAIL_LINES,
    DEFAULT_QUEUE_TIMEOUT_S,
    MAX_DEADLINE_S,
    MAX_LOG_TAIL_LINES,
    ExternalJobPort,
    JobError,
    JobHandle,
    JobLogs,
    JobMode,
    JobSpec,
    JobState,
    JobStatus,
    LogMode,
    LogModeKind,
    StationOutcome,
    artifact_ref_for_handle,
    clamp_tail_lines,
    coerce_log_mode,
    handle_from_artifact,
    is_terminal,
    station_from_artifact,
)
from src.ports.id_generator import IdGenerator, UuidGenerator
from src.ports.metrics import MetricsPort, NoOpMetrics, SafeMetrics, sanitize_labels

METRIC_EXTERNAL_JOBS_TOTAL = "hextory_external_jobs_total"
METRIC_EXTERNAL_JOB_DURATION = "hextory_external_job_duration_seconds"

DEFAULT_POLL_INTERVAL_S = 2.0
DEFAULT_BACKOFF = 1.5
DEFAULT_MAX_INTERVAL_S = 30.0

FAILURE_DEFECT_CODE = "EXTERNAL_JOB_FAILED"


@dataclass(frozen=True)
class ResolvedJobConfig:
    """Per-station settings after defaults and clamps (§5.4)."""

    mode: JobMode
    cancel_on_timeout: bool
    deadline_s: float
    queue_timeout_s: float
    run_timeout_s: float
    log_tail_lines: int
    log_mode: LogMode


def default_idempotency_key(traveler_id: str, station: str, attempt: int) -> str:
    """DES-0011-E: ``sha256(traveler_id, station, attempt)``."""
    raw = f"{traveler_id}\0{station}\0{int(attempt)}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def resolve_job_config(spec: JobSpec) -> ResolvedJobConfig:
    """Apply §5.4 defaults. Unset ``deadline_s`` is 1800; hard max 86400."""
    deadline = DEFAULT_DEADLINE_S if spec.deadline_s is None else float(spec.deadline_s)
    if deadline <= 0:
        deadline = DEFAULT_DEADLINE_S
    deadline = min(deadline, MAX_DEADLINE_S)

    queue = (
        DEFAULT_QUEUE_TIMEOUT_S
        if spec.queue_timeout_s is None
        else float(spec.queue_timeout_s)
    )
    queue = min(max(queue, 0.0), deadline)

    run = deadline if spec.run_timeout_s is None else float(spec.run_timeout_s)
    run = min(max(run, 0.0), deadline)

    tail = (
        DEFAULT_LOG_TAIL_LINES
        if spec.log_tail_lines is None
        else int(spec.log_tail_lines)
    )
    tail = clamp_tail_lines(tail)

    mode: JobMode = spec.mode if spec.mode in {"await", "start_only"} else "await"
    log_mode = coerce_log_mode(spec.log_mode, tail_lines=tail)
    if log_mode.kind == LogModeKind.TAIL:
        # One N per station: log_tail_lines wins when set; otherwise LogMode.lines.
        if spec.log_tail_lines is not None:
            n = tail
        elif isinstance(spec.log_mode, LogMode) and spec.log_mode.lines:
            n = clamp_tail_lines(spec.log_mode.lines)
            tail = n
        else:
            n = tail
        log_mode = LogMode.tail(n)

    return ResolvedJobConfig(
        mode=mode,
        cancel_on_timeout=bool(spec.cancel_on_timeout),
        deadline_s=deadline,
        queue_timeout_s=queue,
        run_timeout_s=run,
        log_tail_lines=tail,
        log_mode=log_mode,
    )


def map_job_outcome(
    state: Optional[JobState | str],
    error: Optional[JobError] = None,
) -> str:
    """Pure outcome mapping (DES-0011-F). Adapters never decide routing."""
    if error is not None:
        return "error"
    if state is None:
        return "error"
    try:
        parsed = state if isinstance(state, JobState) else JobState(str(state))
    except ValueError:
        return "error"
    if parsed == JobState.SUCCEEDED:
        return "success"
    if parsed == JobState.FAILED:
        return "failure"
    return "error"


def _elapsed_s(clock: Clock, start: datetime) -> float:
    return max(0.0, (clock.now() - start).total_seconds())


def _redact_status(status: JobStatus, redactor: Redactor) -> JobStatus:
    return status.model_copy(
        update={
            "detail": redactor.redact(status.detail),
            "provider_state": redactor.redact(status.provider_state),
        }
    )


def _truncate_and_redact_logs(
    logs: JobLogs,
    *,
    redactor: Redactor,
    tail_lines: int,
    requested_n: Optional[int] = None,
) -> JobLogs:
    cap = clamp_tail_lines(tail_lines)
    lines = redactor.redact_lines(logs.lines)
    truncated = bool(logs.truncated)
    if logs.mode.kind == LogModeKind.NONE:
        return JobLogs(mode=logs.mode, lines=[], artifact=None, truncated=False)
    if logs.mode.kind == LogModeKind.FULL:
        artifact = logs.artifact
        return JobLogs(mode=logs.mode, lines=[], artifact=artifact, truncated=False)
    asked = cap if requested_n is None else int(requested_n)
    if asked > MAX_LOG_TAIL_LINES:
        truncated = True
        cap = MAX_LOG_TAIL_LINES
    if len(lines) > cap:
        lines = lines[-cap:]
        truncated = True
    return JobLogs(
        mode=LogMode.tail(cap),
        lines=lines,
        artifact=logs.artifact,
        truncated=truncated,
    )


def _safe_metrics(metrics: Optional[MetricsPort]) -> MetricsPort:
    inner = metrics if metrics is not None else NoOpMetrics()
    if isinstance(inner, SafeMetrics):
        return inner
    return SafeMetrics(inner)


def _record_metrics(
    metrics: MetricsPort,
    *,
    workflow_id: str,
    status: str,
    duration_s: float,
) -> None:
    labels = sanitize_labels({"workflow_id": workflow_id, "status": status})
    metrics.increment(METRIC_EXTERNAL_JOBS_TOTAL, labels=labels)
    metrics.observe(METRIC_EXTERNAL_JOB_DURATION, duration_s, labels=labels)


def _routing_note(
    *,
    state: str,
    outcome: str,
    handle: Optional[JobHandle],
    extra: str = "",
) -> str:
    handle_txt = f"{handle.adapter}:{handle.job_id}" if handle is not None else "-"
    note = f"external_job state={state} outcome={outcome} handle={handle_txt}"
    if extra:
        note = f"{note} {extra}"
    return note


def _ensure_key(spec: JobSpec) -> JobSpec:
    if spec.idempotency_key:
        return spec
    traveler_id = spec.traveler_id or ""
    station = spec.station or spec.kind
    key = default_idempotency_key(traveler_id, station, spec.attempt)
    return spec.model_copy(update={"idempotency_key": key})


def _poll_with_retry(
    port: ExternalJobPort,
    handle: JobHandle,
    *,
    clock: Clock,
    sleeper: Sleeper,
    start: datetime,
    deadline_s: float,
    interval_s: float,
    backoff: float,
    max_interval_s: float,
    redactor: Redactor,
) -> tuple[Optional[JobStatus], Optional[JobError], int, float]:
    """Poll until a status is obtained or a non-retryable / deadline error."""
    polls = 0
    wait = interval_s
    last_error: Optional[JobError] = None
    while True:
        try:
            polls += 1
            status = _redact_status(port.poll(handle), redactor)
            return status, None, polls, wait
        except JobError as err:
            last_error = JobError(
                err.code,
                redactor.redact(err.message),
                retryable=err.retryable,
            )
            if not err.retryable:
                return None, last_error, polls, wait
            if _elapsed_s(clock, start) >= deadline_s:
                return None, last_error, polls, wait
            sleeper.sleep(wait)
            wait = min(wait * backoff, max_interval_s)
        except Exception as exc:  # noqa: BLE001 — map unexpected adapter faults
            mapped = JobError("unknown", redactor.redact(str(exc)), retryable=False)
            return None, mapped, polls, wait


def run_external_job(
    port: ExternalJobPort,
    spec: JobSpec,
    *,
    clock: Optional[Clock] = None,
    sleeper: Optional[Sleeper] = None,
    redactor: Optional[Redactor] = None,
    metrics: Optional[MetricsPort] = None,
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    backoff: float = DEFAULT_BACKOFF,
    max_interval_s: float = DEFAULT_MAX_INTERVAL_S,
    resume_handle: Optional[JobHandle] = None,
    secrets: Optional[Mapping[str, str]] = None,
) -> StationOutcome:
    """Start (idempotent) → poll until terminal or deadline → logs → outcome.

    ``start_only`` records the handle and returns success without polling.
    Time is injected; tests advance a fake clock via the sleeper.
    """
    clock = clock or SystemClock()
    sleeper = sleeper or SystemSleeper()
    redactor = redactor or Redactor()
    if secrets:
        redactor.register(secrets.values())
    metrics_port = _safe_metrics(metrics)
    spec = _ensure_key(spec)
    cfg = resolve_job_config(spec)
    started = clock.now()
    workflow_id = spec.workflow_id or (spec.labels.get("workflow_id") or "")
    poll_calls = 0
    fetch_calls = 0
    cancel_called = False
    handle: Optional[JobHandle] = resume_handle

    def _finish(
        *,
        outcome: str,
        state: Optional[JobState],
        reason: str,
        extra: str = "",
        logs: Optional[JobLogs] = None,
    ) -> StationOutcome:
        state_txt = state.value if isinstance(state, JobState) else (state or "unknown")
        note = redactor.redact(
            _routing_note(
                state=str(state_txt),
                outcome=outcome,
                handle=handle,
                extra=extra,
            )
        )
        duration = _elapsed_s(clock, started)
        _record_metrics(
            metrics_port,
            workflow_id=workflow_id,
            status=str(state_txt),
            duration_s=duration,
        )
        return StationOutcome(
            outcome=outcome,  # type: ignore[arg-type]
            reason=redactor.redact(reason),
            handle=handle,
            state=state if isinstance(state, JobState) else None,
            logs=logs,
            routing_note=note,
            cancel_called=cancel_called,
            poll_calls=poll_calls,
            fetch_logs_calls=fetch_calls,
        )

    if handle is None:
        try:
            handle = port.start(spec)
        except JobError as err:
            safe = JobError(err.code, redactor.redact(err.message), retryable=err.retryable)
            return _finish(
                outcome="error",
                state=None,
                reason=f"{safe.code}: {safe.message}".strip(": "),
            )
        except Exception as exc:  # noqa: BLE001
            return _finish(
                outcome="error",
                state=None,
                reason=redactor.redact(str(exc)),
            )

    if cfg.mode == "start_only":
        return _finish(
            outcome="success",
            state=JobState.QUEUED,
            reason="start_only accepted",
        )

    queued_since = started
    running_since: Optional[datetime] = None
    interval = poll_interval_s
    last_status: Optional[JobStatus] = None

    while True:
        status, err, polls, interval = _poll_with_retry(
            port,
            handle,
            clock=clock,
            sleeper=sleeper,
            start=started,
            deadline_s=cfg.deadline_s,
            interval_s=interval,
            backoff=backoff,
            max_interval_s=max_interval_s,
            redactor=redactor,
        )
        poll_calls += polls
        if err is not None:
            return _finish(
                outcome="error",
                state=None,
                reason=f"{err.code}: {err.message}".strip(": "),
            )
        assert status is not None
        last_status = status
        now = clock.now()
        elapsed = _elapsed_s(clock, started)

        raw_state = status.state
        try:
            state = raw_state if isinstance(raw_state, JobState) else JobState(str(raw_state))
        except ValueError:
            logs = _fetch_for_outcome(
                port,
                handle,
                cfg,
                redactor,
            )
            fetch_calls += 1 if cfg.log_mode.kind != LogModeKind.NONE else 0
            return _finish(
                outcome="error",
                state=None,
                reason="unknown job state",
                logs=logs,
            )

        if state == JobState.RUNNING and running_since is None:
            running_since = now
        if state != JobState.QUEUED:
            queued_since = started  # queue timer only applies while queued

        timed_out = False
        timeout_reason = ""
        if elapsed >= cfg.deadline_s and not is_terminal(state):
            timed_out = True
            timeout_reason = "deadline"
        elif state == JobState.QUEUED and (now - queued_since).total_seconds() >= cfg.queue_timeout_s:
            timed_out = True
            timeout_reason = "queue_timeout"
        elif (
            state == JobState.RUNNING
            and running_since is not None
            and (now - running_since).total_seconds() >= cfg.run_timeout_s
        ):
            timed_out = True
            timeout_reason = "run_timeout"

        if timed_out:
            extra = timeout_reason
            if cfg.cancel_on_timeout:
                cancel_called = True
                try:
                    cancel_status = _redact_status(port.cancel(handle), redactor)
                    if not is_terminal(cancel_status.state):
                        extra = f"{extra} cancel_unconfirmed"
                except JobError as cancel_err:
                    extra = f"{extra} cancel_unconfirmed {redactor.redact(cancel_err.message)}"
            else:
                extra = "timed_out; job left running (cancel_on_timeout=false)"
            logs = _fetch_for_outcome(port, handle, cfg, redactor)
            if cfg.log_mode.kind != LogModeKind.NONE:
                fetch_calls += 1
            return _finish(
                outcome="error",
                state=JobState.TIMED_OUT,
                reason=f"timed_out ({timeout_reason})",
                extra=extra,
                logs=logs,
            )

        if is_terminal(state):
            logs = _fetch_for_outcome(port, handle, cfg, redactor)
            if cfg.log_mode.kind != LogModeKind.NONE:
                fetch_calls += 1
            outcome = map_job_outcome(state)
            reason = status.detail or state.value
            return _finish(
                outcome=outcome,
                state=state,
                reason=reason,
                logs=logs,
            )

        sleeper.sleep(interval)
        interval = min(interval * backoff, max_interval_s)

        # Guard against a sleeper that does not advance time and a stuck job:
        # deadline is still evaluated on the next loop via clock.now().
        if last_status is None:
            break

    return _finish(outcome="error", state=None, reason="poll loop exited")


def _fetch_for_outcome(
    port: ExternalJobPort,
    handle: JobHandle,
    cfg: ResolvedJobConfig,
    redactor: Redactor,
) -> Optional[JobLogs]:
    if cfg.log_mode.kind == LogModeKind.NONE:
        return JobLogs(mode=LogMode.none(), lines=[], truncated=False)
    requested_n = cfg.log_mode.lines if cfg.log_mode.kind == LogModeKind.TAIL else None
    mode = cfg.log_mode
    if mode.kind == LogModeKind.TAIL:
        mode = LogMode.tail(cfg.log_tail_lines)
    try:
        raw = port.fetch_logs(handle, mode)
    except JobError:
        return JobLogs(mode=mode, lines=[], truncated=False)
    return _truncate_and_redact_logs(
        raw,
        redactor=redactor,
        tail_lines=cfg.log_tail_lines,
        requested_n=requested_n if requested_n is not None else cfg.log_tail_lines,
    )


def fetch_failure_tail(
    port: ExternalJobPort,
    handle: JobHandle,
    *,
    tail_lines: int,
    redactor: Redactor,
) -> list[str]:
    """Masked tail attached to the traveler on ``failed`` (Q-EXJ-3). Same N as fetch_logs."""
    n = clamp_tail_lines(tail_lines)
    try:
        raw = port.fetch_logs(handle, LogMode.tail(n if n <= MAX_LOG_TAIL_LINES else MAX_LOG_TAIL_LINES))
    except JobError:
        return []
    redacted = _truncate_and_redact_logs(
        raw,
        redactor=redactor,
        tail_lines=n,
        requested_n=tail_lines,
    )
    return list(redacted.lines)


def find_resume_handle(
    traveler: DigitalTraveler,
    *,
    station: str,
) -> Optional[JobHandle]:
    """Return a persisted handle for ``station``, if the traveler already has one."""
    for ref in traveler.artifact_refs:
        if ref.kind != "external_job":
            continue
        stored_station = station_from_artifact(ref)
        if stored_station and stored_station != station:
            continue
        handle = handle_from_artifact(ref)
        if handle is not None:
            return handle
    return None


def _append_handle(traveler: DigitalTraveler, handle: JobHandle, station: str) -> None:
    ref = artifact_ref_for_handle(handle, station=station)
    existing = [
        a
        for a in traveler.artifact_refs
        if a.kind == ref.kind and a.uri == ref.uri
    ]
    if not existing:
        traveler.artifact_refs = [*traveler.artifact_refs, ref]


def run_external_job_station(
    traveler: DigitalTraveler,
    port: ExternalJobPort,
    spec: JobSpec,
    *,
    station: str,
    clock: Optional[Clock] = None,
    sleeper: Optional[Sleeper] = None,
    redactor: Optional[Redactor] = None,
    metrics: Optional[MetricsPort] = None,
    secrets: Optional[Mapping[str, str]] = None,
    id_generator: Optional[IdGenerator] = None,
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    backoff: float = DEFAULT_BACKOFF,
    max_interval_s: float = DEFAULT_MAX_INTERVAL_S,
) -> tuple[DigitalTraveler, StationOutcome]:
    """Run one external job for a station and apply DES-0002 routing.

    Handle is stored as ``ArtifactRef(kind="external_job")``. On ``failed``,
    the masked tail (same ``log_tail_lines`` N) is written to
    ``DefectReport.details``. Timeouts / cancel / adapter errors escalate
    without incrementing ``rework_count``.
    """
    redactor = redactor or Redactor()
    if secrets:
        redactor.register(secrets.values())
    ids = id_generator or UuidGenerator()
    spec = spec.model_copy(
        update={
            "traveler_id": spec.traveler_id or traveler.traveler_id,
            "station": spec.station or station,
            "attempt": spec.attempt if spec.attempt else traveler.rework_count,
            "workflow_id": spec.workflow_id or traveler.workflow_id,
        }
    )
    spec = _ensure_key(spec)
    cfg = resolve_job_config(spec)
    resume = find_resume_handle(traveler, station=station)

    traveler.append_routing(
        node_id=station,
        decision=RoutingDecision.ENTER,
        notes=f"external_job station={station} enter",
    )

    outcome = run_external_job(
        port,
        spec,
        clock=clock,
        sleeper=sleeper,
        redactor=redactor,
        metrics=metrics,
        poll_interval_s=poll_interval_s,
        backoff=backoff,
        max_interval_s=max_interval_s,
        resume_handle=resume,
        secrets=secrets,
    )

    if outcome.handle is not None:
        _append_handle(traveler, outcome.handle, station)

    note = redactor.redact(outcome.routing_note)

    if outcome.outcome == "success":
        traveler.append_routing(
            node_id=station,
            decision=RoutingDecision.PASS,
            notes=note,
        )
        traveler.touch()
        return traveler, outcome

    if outcome.outcome == "failure":
        tail_lines: list[str] = []
        if outcome.handle is not None:
            tail_lines = fetch_failure_tail(
                port,
                outcome.handle,
                tail_lines=cfg.log_tail_lines,
                redactor=redactor,
            )
        details = redactor.redact("\n".join(tail_lines))
        defect = DefectReport(
            code=FAILURE_DEFECT_CODE,
            summary="external job failed",
            details=details,
            suggested_rework_node=station,
        )
        report = QualityReport(
            report_id=ids.new_id("qr_"),
            at=traveler.updated_at or utc_now(),
            result=QualityResult.FAIL,
            defect=defect,
        )
        traveler.quality_reports = [*traveler.quality_reports, report]
        traveler.last_defect = defect
        traveler.rework_count += 1
        traveler.append_routing(
            node_id=station,
            decision=RoutingDecision.FAIL,
            notes=f"{note} rework_count={traveler.rework_count}/{traveler.max_rework}",
        )
        nxt = next_status_after_fail(traveler)
        if nxt == TravelerStatus.ESCALATED:
            traveler.status = TravelerStatus.ESCALATED
            traveler.append_routing(
                node_id=station,
                decision=RoutingDecision.ESCALATE,
                notes=f"max_rework={traveler.max_rework} exceeded",
            )
        else:
            traveler.status = TravelerStatus.REWORK
            traveler.append_routing(
                node_id=station,
                decision=RoutingDecision.REWORK,
                notes=f"route to {station}",
            )
        traveler.touch()
        return traveler, outcome

    # error → escalate; rework_count unchanged
    traveler.status = TravelerStatus.ESCALATED
    traveler.append_routing(
        node_id=station,
        decision=RoutingDecision.ESCALATE,
        notes=note,
    )
    traveler.touch()
    return traveler, outcome
