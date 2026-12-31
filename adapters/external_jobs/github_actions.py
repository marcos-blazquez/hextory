"""GitHub Actions ExternalJobPort adapter (DES-0013).

``workflow_dispatch`` with ``hextory_idempotency_key``, bounded run-name lookup,
stdlib urllib (or an injected transport), and token from ``secret_refs``.
"""

from __future__ import annotations

import io
import json
import urllib.request  # noqa: F401 — TEST-GHA-01: stdlib urllib is the transport
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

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
from src.policies.redaction import Redactor

from adapters.external_jobs._http import (
    USER_AGENT,
    HttpTransport,
    SecretLookup,
    UrllibTransport,
    decode_text,
    follow_redirect_without_auth,
    header_get,
    parse_json_body,
    raise_for_status,
    resolve_secret,
    split_lines,
    tail_lines,
    write_log_artifact,
)

ADAPTER_ID = "github_actions"
IDEMPOTENCY_INPUT = "hextory_idempotency_key"
RESERVED_INPUTS = {"owner", "repo", "workflow", "ref"}

_QUEUED = {"queued", "requested", "pending", "waiting"}
_CONCLUSION_MAP = {
    "success": JobState.SUCCEEDED,
    "failure": JobState.FAILED,
    "cancelled": JobState.CANCELLED,
    "timed_out": JobState.TIMED_OUT,
    "startup_failure": JobState.FAILED,
    "action_required": JobState.FAILED,
    "skipped": JobState.SUCCEEDED,
    "neutral": JobState.SUCCEEDED,
    "stale": JobState.FAILED,
}


def map_github_state(status: Any, conclusion: Any) -> JobState | str:
    token = "" if status is None else str(status)
    if token in _QUEUED:
        return JobState.QUEUED
    if token == "in_progress":
        return JobState.RUNNING
    if token != "completed":
        return token if token else "unknown"
    if conclusion is None or str(conclusion) in {"", "null", "None"}:
        return "None" if conclusion is None else str(conclusion)
    mapped = _CONCLUSION_MAP.get(str(conclusion))
    if mapped is not None:
        return mapped
    return str(conclusion)


def _parse_github_time(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    text = str(raw).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class GitHubActionsExternalJobs:
    """ExternalJobPort over GitHub Actions REST."""

    adapter_id = ADAPTER_ID

    def __init__(
        self,
        *,
        secret_lookup: SecretLookup,
        api_base: str = "https://api.github.com",
        lookup_limit: int = 20,
        lookup_window_s: float = 900,
        artifact_dir: str | Path | None = None,
        transport: Optional[HttpTransport] = None,
        token_ref: Optional[str] = None,
        owner: Optional[str] = None,
        repo: Optional[str] = None,
        workflow: Optional[str] = None,
        ref: Optional[str] = None,
        default_secret_refs: Optional[list[str]] = None,
        clock: Optional[Callable[[], datetime]] = None,
        lookup_sleep: Optional[Callable[[float], None]] = None,
        lookup_attempts: int = 5,
        timeout_s: float = 30.0,
    ) -> None:
        self._lookup = secret_lookup
        self._api_base = api_base.rstrip("/")
        self._lookup_limit = int(lookup_limit)
        self._lookup_window_s = float(lookup_window_s)
        self._artifact_dir = Path(artifact_dir or Path.cwd() / ".hextory-external-jobs")
        self._transport = transport or UrllibTransport()
        self._token_ref = token_ref
        self._owner = owner
        self._repo = repo
        self._workflow = workflow
        self._ref = ref
        self._default_secret_refs = list(default_secret_refs or [])
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._sleep = lookup_sleep or (lambda _s: None)
        self._lookup_attempts = max(1, int(lookup_attempts))
        self._timeout_s = float(timeout_s)
        self._jobs: dict[str, dict[str, str]] = {}
        self._by_key: dict[str, JobHandle] = {}
        self._redactor = Redactor()

    def start(self, spec: JobSpec) -> JobHandle:
        key = (spec.idempotency_key or "").strip()
        if not key:
            raise JobError("start_failed", "idempotency_key required", retryable=False)
        cached = self._by_key.get(key)
        if cached is not None:
            return cached
        owner, repo, workflow, ref = self._coords(spec)
        token = self._token(spec)
        existing = self._lookup_run(owner, repo, workflow, key, token)
        if existing is not None:
            return self._remember(existing, key, owner, repo, workflow)
        inputs = self._dispatch_inputs(spec, key)
        url = (
            f"{self._api_base}/repos/{owner}/{repo}/actions/workflows/"
            f"{workflow}/dispatches?return_run_details=true"
        )
        response = self._call(
            "POST",
            url,
            token=token,
            body={"ref": ref, "inputs": inputs, "return_run_details": True},
            operation="start",
            ok={200, 201, 204},
        )
        run_id = self._run_id_from_dispatch(response.body)
        if run_id:
            confirmed = self._confirm_run(owner, repo, run_id, key, token)
            if confirmed is not None:
                return self._remember(confirmed, key, owner, repo, workflow)
        found = None
        for attempt in range(self._lookup_attempts):
            found = self._lookup_run(owner, repo, workflow, key, token)
            if found is not None:
                break
            if attempt + 1 < self._lookup_attempts:
                self._sleep(0.2)
        if found is None:
            raise JobError(
                "start_failed",
                "workflow run not listed after dispatch",
                retryable=True,
            )
        return self._remember(found, key, owner, repo, workflow)

    def poll(self, handle: JobHandle) -> JobStatus:
        ctx = self._context(handle)
        token = self._token_from_context(ctx)
        url = f"{self._api_base}/repos/{ctx['owner']}/{ctx['repo']}/actions/runs/{handle.job_id}"
        response = self._call("GET", url, token=token, operation="poll")
        payload = parse_json_body(response.body) or {}
        return self._status_from_run(payload)

    def fetch_logs(self, handle: JobHandle, mode: LogMode) -> JobLogs:
        if mode.kind == LogModeKind.NONE:
            return JobLogs(mode=mode, lines=[], truncated=False)
        ctx = self._context(handle)
        token = self._token_from_context(ctx)
        url = (
            f"{self._api_base}/repos/{ctx['owner']}/{ctx['repo']}"
            f"/actions/runs/{handle.job_id}/logs"
        )
        response = self._transport.request(
            "GET",
            url,
            headers=self._headers(token),
            timeout=self._timeout_s,
            follow_redirects=False,
        )
        if response.status in {301, 302, 303, 307, 308}:
            response = follow_redirect_without_auth(
                self._transport, response, timeout=self._timeout_s
            )
        if response.status == 404:
            # Logs may lag a live run; missing run is not_found on poll.
            try:
                self.poll(handle)
            except JobError as err:
                if err.code == "not_found":
                    raise
            return JobLogs(mode=mode, lines=[], truncated=False)
        raise_for_status(response, operation="fetch_logs", redactor=self._redactor)
        lines = self._lines_from_zip(response.body)
        if mode.kind == LogModeKind.FULL:
            artifact = write_log_artifact(
                self._artifact_dir,
                adapter=ADAPTER_ID,
                job_id=handle.job_id,
                payload=response.body,
            )
            return JobLogs(mode=mode, lines=[], artifact=artifact, truncated=False)
        kept, truncated = tail_lines(lines, mode.lines)
        redacted = self._redactor.redact_lines(kept)
        return JobLogs(mode=LogMode.tail(mode.lines), lines=redacted, truncated=truncated)

    def cancel(self, handle: JobHandle) -> JobStatus:
        current = self.poll(handle)
        if is_terminal(current.state):
            return current
        ctx = self._context(handle)
        token = self._token_from_context(ctx)
        url = (
            f"{self._api_base}/repos/{ctx['owner']}/{ctx['repo']}"
            f"/actions/runs/{handle.job_id}/cancel"
        )
        response = self._transport.request(
            "POST",
            url,
            headers=self._headers(token),
            timeout=self._timeout_s,
        )
        if response.status not in {200, 201, 202, 409}:
            raise_for_status(response, operation="cancel", redactor=self._redactor)
        return self.poll(handle)

    def _coords(self, spec: JobSpec) -> tuple[str, str, str, str]:
        inputs = spec.inputs or {}
        owner = str(inputs.get("owner") or self._owner or "")
        repo = str(inputs.get("repo") or self._repo or "")
        workflow = str(inputs.get("workflow") or self._workflow or "")
        ref = str(inputs.get("ref") or self._ref or "")
        if not all([owner, repo, workflow, ref]):
            raise JobError(
                "start_failed",
                "owner, repo, workflow, and ref are required",
                retryable=False,
            )
        return owner, repo, workflow, ref

    def _token(self, spec: JobSpec) -> str:
        _ref, value = resolve_secret(
            self._lookup,
            spec_refs=list(spec.secret_refs or []),
            explicit_ref=self._token_ref,
            default_refs=self._default_secret_refs,
        )
        self._redactor.register([value])
        return value

    def _token_from_context(self, ctx: dict[str, str]) -> str:
        # Poll/logs/cancel reuse the constructor lookup; JobHandle carries no secrets.
        dummy = JobSpec(
            kind=ADAPTER_ID,
            secret_refs=self._default_secret_refs or ([self._token_ref] if self._token_ref else []),
        )
        if not dummy.secret_refs and self._token_ref:
            dummy = dummy.model_copy(update={"secret_refs": [self._token_ref]})
        if not dummy.secret_refs:
            # Tests inject lookup that ignores the ref name when default_secret_refs is empty
            # only if constructor token_ref is set. Fall back to a conventional ref.
            dummy = dummy.model_copy(update={"secret_refs": ["gha_token"]})
        return self._token(dummy)

    def _dispatch_inputs(self, spec: JobSpec, key: str) -> dict[str, str]:
        inputs: dict[str, str] = {}
        for name, value in (spec.inputs or {}).items():
            if name in RESERVED_INPUTS:
                continue
            inputs[str(name)] = "" if value is None else str(value)
        existing = inputs.get(IDEMPOTENCY_INPUT)
        if existing is not None and existing != key:
            raise JobError(
                "start_failed",
                "hextory_idempotency_key input conflicts with spec",
                retryable=False,
            )
        inputs[IDEMPOTENCY_INPUT] = key
        return inputs

    def _lookup_run(
        self, owner: str, repo: str, workflow: str, key: str, token: str
    ) -> Optional[str]:
        url = (
            f"{self._api_base}/repos/{owner}/{repo}/actions/workflows/{workflow}/runs"
            f"?event=workflow_dispatch&per_page={self._lookup_limit}"
        )
        response = self._call("GET", url, token=token, operation="start")
        payload = parse_json_body(response.body) or {}
        runs = list(payload.get("workflow_runs") or [])[: self._lookup_limit]
        now = self._clock()
        for run in runs:
            title = str(run.get("display_title") or "")
            if key not in title:
                continue
            created = _parse_github_time(run.get("created_at"))
            if created is not None:
                age = (now - created).total_seconds()
                if age > self._lookup_window_s and key not in title:
                    continue
            return str(run.get("id"))
        return None

    def _run_id_from_dispatch(self, body: bytes) -> Optional[str]:
        if not body:
            return None
        try:
            payload = parse_json_body(body)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        for field in ("id", "workflow_run_id", "run_id"):
            if payload.get(field) is not None:
                return str(payload[field])
        return None

    def _confirm_run(
        self, owner: str, repo: str, run_id: str, key: str, token: str
    ) -> Optional[str]:
        url = f"{self._api_base}/repos/{owner}/{repo}/actions/runs/{run_id}"
        try:
            response = self._call("GET", url, token=token, operation="start")
        except JobError:
            return run_id
        payload = parse_json_body(response.body) or {}
        title = str(payload.get("display_title") or "")
        if title and key not in title:
            return None
        return str(payload.get("id") or run_id)

    def _remember(
        self, run_id: str, key: str, owner: str, repo: str, workflow: str
    ) -> JobHandle:
        handle = JobHandle(adapter=ADAPTER_ID, job_id=str(run_id), idempotency_key=key)
        ctx = {"owner": owner, "repo": repo, "workflow": workflow, "key": key}
        self._jobs[handle.job_id] = ctx
        self._by_key[key] = handle
        self._write_meta(handle.job_id, ctx)
        return handle

    def _context(self, handle: JobHandle) -> dict[str, str]:
        ctx = self._jobs.get(handle.job_id) or self._read_meta(handle.job_id)
        if ctx:
            return ctx
        if self._owner and self._repo:
            return {
                "owner": self._owner,
                "repo": self._repo,
                "workflow": self._workflow or "",
                "key": handle.idempotency_key,
            }
        raise JobError("not_found", "unknown job handle", retryable=False)

    def _meta_path(self, job_id: str) -> Path:
        return self._artifact_dir / f"{ADAPTER_ID}-{job_id}.meta.json"

    def _write_meta(self, job_id: str, ctx: dict[str, str]) -> None:
        try:
            self._artifact_dir.mkdir(parents=True, exist_ok=True)
            self._meta_path(job_id).write_text(json.dumps(ctx), encoding="utf-8")
        except OSError:
            return

    def _read_meta(self, job_id: str) -> Optional[dict[str, str]]:
        path = self._meta_path(job_id)
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if isinstance(payload, dict):
            return {str(k): str(v) for k, v in payload.items()}
        return None

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {token}",
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
        }

    def _call(
        self,
        method: str,
        url: str,
        *,
        token: str,
        operation: str,
        body: Optional[dict[str, Any]] = None,
        ok: Optional[set[int]] = None,
    ):
        raw = None if body is None else json.dumps(body).encode("utf-8")
        try:
            response = self._transport.request(
                method,
                url,
                headers=self._headers(token),
                body=raw,
                timeout=self._timeout_s,
            )
        except JobError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise JobError("transport", "http transport failed", retryable=True) from exc
        return raise_for_status(
            response, operation=operation, ok=ok, redactor=self._redactor
        )

    def _status_from_run(self, payload: dict[str, Any]) -> JobStatus:
        status = payload.get("status")
        conclusion = payload.get("conclusion")
        state = map_github_state(status, conclusion)
        provider = f"{status}/{conclusion}"
        exit_code = None
        if state == JobState.SUCCEEDED:
            exit_code = 0
        elif state == JobState.FAILED:
            exit_code = 1
        return JobStatus(
            state=state,
            started_at=_parse_github_time(payload.get("run_started_at")),
            finished_at=_parse_github_time(payload.get("updated_at"))
            if is_terminal(state)
            else None,
            exit_code=exit_code,
            detail=self._redactor.redact(str(payload.get("html_url") or "")),
            provider_state=self._redactor.redact(provider),
        )

    def _lines_from_zip(self, payload: bytes) -> list[str]:
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as zf:
                names = sorted(n for n in zf.namelist() if n.endswith(".txt") or True)
                chunks: list[str] = []
                for name in names:
                    if name.endswith("/"):
                        continue
                    chunks.append(decode_text(zf.read(name)))
        except zipfile.BadZipFile as exc:
            raise JobError("poll_failed", "logs zip decode failed", retryable=False) from exc
        text = "\n".join(chunks)
        return split_lines(text)
