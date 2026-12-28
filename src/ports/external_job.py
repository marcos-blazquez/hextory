"""ExternalJobPort — start / poll / fetch_logs / cancel (DES-0011).

Provider-agnostic protocol and value types for long-running work outside the
factory process. Concrete providers live under ``adapters/``; this module
never imports them.

Handle persistence uses existing ``ArtifactRef(kind="external_job")`` so the
traveler contract stays ``hextory.digital_traveler@0.1``.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal, Mapping, Optional, Protocol
from urllib.parse import parse_qs, quote, unquote, urlparse

from pydantic import BaseModel, Field, field_validator

from src.domain.traveler import ArtifactRef

EXTERNAL_JOB_ARTIFACT_KIND = "external_job"

DEFAULT_DEADLINE_S = 1800.0
DEFAULT_QUEUE_TIMEOUT_S = 600.0
DEFAULT_LOG_TAIL_LINES = 200
MAX_DEADLINE_S = 86400.0
MAX_LOG_TAIL_LINES = 2000

JobMode = Literal["await", "start_only"]
StationOutcomeKind = Literal["success", "failure", "error"]
JobErrorCode = Literal[
    "start_failed",
    "poll_failed",
    "transport",
    "auth",
    "not_found",
    "unknown",
]

JOB_ERROR_CODES: frozenset[str] = frozenset(
    {
        "start_failed",
        "poll_failed",
        "transport",
        "auth",
        "not_found",
        "unknown",
    }
)


class JobState(str, Enum):
    """Closed status vocabulary (DES-0011-B)."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


TERMINAL_STATES: frozenset[JobState] = frozenset(
    {
        JobState.SUCCEEDED,
        JobState.FAILED,
        JobState.CANCELLED,
        JobState.TIMED_OUT,
    }
)

# §3.2 allowed transitions. Terminal states are absorbing (no outbound edges).
ALLOWED_TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.QUEUED: frozenset(
        {
            JobState.QUEUED,
            JobState.RUNNING,
            JobState.SUCCEEDED,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.TIMED_OUT,
        }
    ),
    JobState.RUNNING: frozenset(
        {
            JobState.RUNNING,
            JobState.SUCCEEDED,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.TIMED_OUT,
        }
    ),
    JobState.SUCCEEDED: frozenset({JobState.SUCCEEDED}),
    JobState.FAILED: frozenset({JobState.FAILED}),
    JobState.CANCELLED: frozenset({JobState.CANCELLED}),
    JobState.TIMED_OUT: frozenset({JobState.TIMED_OUT}),
}


def is_terminal(state: JobState | str) -> bool:
    try:
        parsed = state if isinstance(state, JobState) else JobState(str(state))
    except ValueError:
        return False
    return parsed in TERMINAL_STATES


def transition_allowed(current: JobState, nxt: JobState) -> bool:
    """True when ``current → nxt`` is permitted by §3.2 (including self-loops)."""
    return nxt in ALLOWED_TRANSITIONS.get(current, frozenset())


def apply_transition(current: JobState, nxt: JobState) -> JobState:
    """Return ``nxt`` if allowed; terminal states stay absorbing."""
    if is_terminal(current):
        return current
    if not transition_allowed(current, nxt):
        raise ValueError(f"illegal job transition {current.value} → {nxt.value}")
    return nxt


class LogModeKind(str, Enum):
    NONE = "none"
    TAIL = "tail"
    FULL = "full"


class LogMode(BaseModel):
    """``none`` / ``tail(N)`` / ``full`` (DES-0011-G)."""

    kind: LogModeKind = LogModeKind.TAIL
    lines: int = DEFAULT_LOG_TAIL_LINES

    @classmethod
    def none(cls) -> LogMode:
        return cls(kind=LogModeKind.NONE, lines=0)

    @classmethod
    def tail(cls, n: int = DEFAULT_LOG_TAIL_LINES) -> LogMode:
        return cls(kind=LogModeKind.TAIL, lines=int(n))

    @classmethod
    def full(cls) -> LogMode:
        return cls(kind=LogModeKind.FULL, lines=0)

    @field_validator("lines")
    @classmethod
    def _non_negative(cls, value: int) -> int:
        return max(0, int(value))


def coerce_log_mode(value: LogMode | str | None, *, tail_lines: int) -> LogMode:
    if value is None:
        return LogMode.tail(tail_lines)
    if isinstance(value, LogMode):
        if value.kind == LogModeKind.TAIL and value.lines <= 0:
            return LogMode.tail(tail_lines)
        return value
    token = str(value).strip().lower()
    if token in {"none", ""}:
        return LogMode.none()
    if token == "full":
        return LogMode.full()
    if token == "tail" or token.startswith("tail"):
        return LogMode.tail(tail_lines)
    return LogMode.tail(tail_lines)


def clamp_tail_lines(n: int) -> int:
    """Single N for fetch_logs tail and the masked failure tail; hard cap 2000."""
    return max(0, min(int(n), MAX_LOG_TAIL_LINES))


class JobSpec(BaseModel):
    """Serializable start request. Contains secret *refs* only, never values."""

    kind: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    secret_refs: list[str] = Field(default_factory=list)
    idempotency_key: Optional[str] = None
    queue_timeout_s: Optional[float] = None
    run_timeout_s: Optional[float] = None
    deadline_s: Optional[float] = None
    log_mode: LogMode | str = "tail"
    log_tail_lines: Optional[int] = None
    labels: dict[str, str] = Field(default_factory=dict)
    mode: JobMode = "await"
    cancel_on_timeout: bool = True
    traveler_id: Optional[str] = None
    station: Optional[str] = None
    attempt: int = 0
    workflow_id: Optional[str] = None


class JobHandle(BaseModel):
    """Opaque, serializable reference to one external job. Safe to persist and log."""

    adapter: str
    job_id: str
    idempotency_key: str

    def uri(self, *, station: str = "") -> str:
        query = f"key={quote(self.idempotency_key, safe='')}"
        if station:
            query = f"{query}&station={quote(station, safe='')}"
        return (
            f"external-job://{quote(self.adapter, safe='')}/"
            f"{quote(self.job_id, safe='')}?{query}"
        )


def artifact_ref_for_handle(handle: JobHandle, *, station: str = "") -> ArtifactRef:
    """Persist a handle as ``ArtifactRef(kind="external_job")`` (DES-0011-H)."""
    return ArtifactRef(
        kind=EXTERNAL_JOB_ARTIFACT_KIND,
        uri=handle.uri(station=station),
        digest=handle.idempotency_key,
    )


def handle_from_artifact(ref: ArtifactRef) -> Optional[JobHandle]:
    """Parse a handle previously stored by :func:`artifact_ref_for_handle`."""
    if ref.kind != EXTERNAL_JOB_ARTIFACT_KIND:
        return None
    parsed = urlparse(ref.uri)
    if parsed.scheme != "external-job":
        return None
    adapter = unquote(parsed.netloc)
    job_id = unquote(parsed.path.lstrip("/"))
    query = parse_qs(parsed.query)
    key = (query.get("key") or [ref.digest or ""])[0]
    if not adapter or not job_id or not key:
        return None
    return JobHandle(adapter=adapter, job_id=job_id, idempotency_key=key)


def station_from_artifact(ref: ArtifactRef) -> str:
    if ref.kind != EXTERNAL_JOB_ARTIFACT_KIND:
        return ""
    query = parse_qs(urlparse(ref.uri).query)
    return (query.get("station") or [""])[0]


class JobStatus(BaseModel):
    """Current job snapshot returned by ``poll`` / ``cancel``.

    ``state`` is a closed :class:`JobState` when the adapter mapped the
    provider token. An unmapped token is passed through as ``str`` so the
    kernel can treat it as unknown → error (DES-0011-F).
    """

    state: JobState | str
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    exit_code: Optional[int] = None
    detail: str = ""
    provider_state: str = ""


class JobLogs(BaseModel):
    """Logs leaving the port: redacted tail lines, or an artifact ref for ``full``."""

    mode: LogMode
    lines: list[str] = Field(default_factory=list)
    artifact: Optional[ArtifactRef] = None
    truncated: bool = False


class JobError(Exception):
    """Adapter / transport failure. ``message`` must never contain secrets."""

    def __init__(
        self,
        code: JobErrorCode | str,
        message: str = "",
        *,
        retryable: bool = False,
    ) -> None:
        normalized = str(code) if str(code) in JOB_ERROR_CODES else "unknown"
        self.code = normalized
        self.message = message
        self.retryable = bool(retryable)
        super().__init__(f"{self.code}: {self.message}" if self.message else self.code)


class StationOutcome(BaseModel):
    """Port verdict handed to the calling department (DES-0011-F)."""

    outcome: StationOutcomeKind
    reason: str = ""
    handle: Optional[JobHandle] = None
    state: Optional[JobState] = None
    logs: Optional[JobLogs] = None
    routing_note: str = ""
    cancel_called: bool = False
    poll_calls: int = 0
    fetch_logs_calls: int = 0


class ExternalJobPort(Protocol):
    """Four-operation port (DES-0011-A). Adapters implement this; core never does I/O."""

    def start(self, spec: JobSpec) -> JobHandle:
        ...

    def poll(self, handle: JobHandle) -> JobStatus:
        ...

    def fetch_logs(self, handle: JobHandle, mode: LogMode) -> JobLogs:
        ...

    def cancel(self, handle: JobHandle) -> JobStatus:
        ...


def redact_mapping_values(values: Mapping[str, str] | None) -> dict[str, str]:
    """Return a copy with every value replaced; used only in tests/debug dumps."""
    if not values:
        return {}
    return {k: "***" for k in values}
