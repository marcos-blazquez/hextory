"""In-memory generic HTTP job API fake for DES-0013. No network."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Mapping, Optional
from urllib.parse import urlparse

from tests.adapters.fakes.http import FakeResponse, RecordedRequest


@dataclass
class FakeHttpJob:
    job_id: str
    idempotency_key: str
    state: str = "queued"
    logs: list[str] = field(default_factory=lambda: [f"h-{i}" for i in range(12)])
    advance_on_poll: bool = True
    nested: bool = False


class HttpJobFake:
    """Stand-in for a templated HTTP job API."""

    def __init__(self, *, token: str = "http-test-token", nested: bool = False) -> None:
        self.token = token
        self.nested = nested
        self.requests: list[RecordedRequest] = []
        self.jobs: dict[str, FakeHttpJob] = {}
        self.by_key: dict[str, str] = {}
        self.start_count = 0
        self.next_id = 1
        self.force_status: Optional[int] = None
        self.force_headers: dict[str, str] = {}
        self.force_body: bytes = b'{"error":"forced"}'
        self.omit_state = False
        self.state_token = "ok"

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
        hdrs = {str(k): str(v) for k, v in dict(headers or {}).items()}
        self.requests.append(
            RecordedRequest(method=method.upper(), url=url, headers=hdrs, body=body)
        )
        if self.force_status is not None:
            return FakeResponse(
                status=self.force_status,
                body=self.force_body,
                headers=dict(self.force_headers),
                url=url,
            )
        if not self._authorized(hdrs):
            return FakeResponse(status=401, body=b'{"error":"unauthorized"}', url=url)

        parsed = urlparse(url)
        path = parsed.path.rstrip("/") or "/"
        method_u = method.upper()

        if method_u == "POST" and path.endswith("/jobs"):
            return self._start(hdrs, body, url)
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and parts[-2] == "jobs":
            return self._job_op(method_u, parts[-1], None, url)
        if len(parts) >= 3 and parts[-3] == "jobs":
            return self._job_op(method_u, parts[-2], parts[-1], url)
        return FakeResponse(status=404, body=b'{"error":"not found"}', url=url)

    def _authorized(self, headers: Mapping[str, str]) -> bool:
        auth = headers.get("Authorization") or headers.get("authorization") or ""
        return auth == f"Bearer {self.token}"

    def _start(
        self, headers: Mapping[str, str], body: Optional[bytes], url: str
    ) -> FakeResponse:
        payload = json.loads(body.decode("utf-8") if body else "{}")
        key = (
            headers.get("Idempotency-Key")
            or headers.get("idempotency-key")
            or str(payload.get("idempotency_key") or "")
        )
        existing = self.by_key.get(key)
        if existing:
            job = self.jobs[existing]
            return FakeResponse(status=200, body=self._job_json(job), url=url)
        self.start_count += 1
        job_id = f"j{self.next_id}"
        self.next_id += 1
        job = FakeHttpJob(
            job_id=job_id,
            idempotency_key=key,
            nested=self.nested,
            state="queued" if not self.nested else self.state_token,
        )
        self.jobs[job_id] = job
        self.by_key[key] = job_id
        return FakeResponse(status=200, body=self._job_json(job), url=url)

    def _job_op(
        self, method: str, job_id: str, action: Optional[str], url: str
    ) -> FakeResponse:
        job = self.jobs.get(job_id)
        if job is None:
            return FakeResponse(status=404, body=b'{"error":"not found"}', url=url)
        if action == "logs" and method == "GET":
            text = "\n".join(job.logs) + ("\n" if job.logs else "")
            return FakeResponse(status=200, body=text.encode("utf-8"), url=url)
        if action == "cancel" and method == "POST":
            if job.state not in {"succeeded", "failed", "cancelled", "timed_out", "ok"}:
                job.state = "cancelled"
                job.advance_on_poll = False
            return FakeResponse(status=200, body=self._job_json(job), url=url)
        if action is None and method == "GET":
            if job.advance_on_poll and job.state not in {
                "succeeded",
                "failed",
                "cancelled",
                "timed_out",
                "ok",
            }:
                if job.state == "queued":
                    job.state = "running"
                elif job.state == "running":
                    job.state = "succeeded"
            return FakeResponse(status=200, body=self._job_json(job), url=url)
        return FakeResponse(status=404, body=b'{"error":"not found"}', url=url)

    def _job_json(self, job: FakeHttpJob) -> bytes:
        if job.nested or self.nested:
            payload: dict = {"data": {"id": job.job_id}}
            if not self.omit_state:
                payload["data"]["state"] = job.state if job.state != "queued" else self.state_token
            return json.dumps(payload).encode("utf-8")
        payload = {"id": job.job_id}
        if not self.omit_state:
            payload["state"] = job.state
        return json.dumps(payload).encode("utf-8")
