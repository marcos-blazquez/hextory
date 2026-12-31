"""In-memory GitHub Actions REST fake for DES-0013. No network."""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Mapping, Optional
from urllib.parse import parse_qs, urlparse

from tests.adapters.fakes.http import FakeResponse, RecordedRequest


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def logs_zip(lines: list[str], *, name: str = "job/1_build.txt") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, "\n".join(lines) + ("\n" if lines else ""))
    return buf.getvalue()


@dataclass
class FakeRun:
    run_id: int
    owner: str
    repo: str
    workflow: str
    display_title: str
    status: str = "queued"
    conclusion: Optional[str] = None
    created_at: datetime = field(default_factory=_utcnow)
    html_url: str = ""
    logs: list[str] = field(default_factory=lambda: [f"line-{i}" for i in range(20)])
    logs_ready: bool = True
    advance_on_poll: bool = True


class GitHubActionsFake:
    """Stand-in for api.github.com Actions endpoints."""

    def __init__(
        self,
        *,
        token: str = "gha-test-token",
        return_run_details: bool = False,
        logs_redirect: bool = False,
        now: Optional[datetime] = None,
    ) -> None:
        self.token = token
        self.return_run_details = return_run_details
        self.logs_redirect = logs_redirect
        self.now = now or _utcnow()
        self.requests: list[RecordedRequest] = []
        self.runs: dict[int, FakeRun] = {}
        self.dispatch_count = 0
        self.next_id = 1001
        self.force_status: Optional[int] = None
        self.force_headers: dict[str, str] = {}
        self.force_body: bytes = b'{"message":"forced"}'
        self.dispatch_without_listing = False
        self.signed_log_url = "https://objects.example.test/logs.zip"

    def seed_run(self, run: FakeRun) -> FakeRun:
        self.runs[run.run_id] = run
        if run.run_id >= self.next_id:
            self.next_id = run.run_id + 1
        return run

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
        del timeout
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

        parsed = urlparse(url)
        path = parsed.path
        query = parse_qs(parsed.query)

        if url.startswith(self.signed_log_url) or path.endswith("/logs.zip"):
            if follow_redirects:
                pass
            auth = hdrs.get("Authorization") or hdrs.get("authorization")
            if auth:
                return FakeResponse(status=401, body=b"auth forwarded", url=url)
            run = next(iter(self.runs.values()), None)
            payload = logs_zip(run.logs if run else [])
            return FakeResponse(status=200, body=payload, url=url)

        if not self._authorized(hdrs):
            return FakeResponse(status=401, body=b'{"message":"bad credentials"}', url=url)

        parts = [p for p in path.split("/") if p]
        # /repos/{owner}/{repo}/actions/...
        if len(parts) >= 5 and parts[0] == "repos" and parts[3] == "actions":
            owner, repo = parts[1], parts[2]
            rest = parts[4:]
            if (
                method.upper() == "POST"
                and len(rest) >= 3
                and rest[0] == "workflows"
                and rest[2] == "dispatches"
            ):
                return self._dispatch(owner, repo, rest[1], query, body, url)
            if (
                method.upper() == "GET"
                and len(rest) >= 3
                and rest[0] == "workflows"
                and rest[2] == "runs"
            ):
                return self._list_runs(owner, repo, rest[1], query, url)
            if method.upper() == "GET" and len(rest) >= 2 and rest[0] == "runs":
                try:
                    run_id = int(rest[1])
                except ValueError:
                    return FakeResponse(status=404, body=b'{"message":"not found"}', url=url)
                if len(rest) == 2:
                    return self._get_run(run_id, url)
                if len(rest) == 3 and rest[2] == "logs":
                    return self._logs(run_id, url)
            if (
                method.upper() == "POST"
                and len(rest) == 3
                and rest[0] == "runs"
                and rest[2] == "cancel"
            ):
                try:
                    run_id = int(rest[1])
                except ValueError:
                    return FakeResponse(status=404, body=b'{"message":"not found"}', url=url)
                return self._cancel(run_id, url)

        return FakeResponse(status=404, body=b'{"message":"not found"}', url=url)

    def _authorized(self, headers: Mapping[str, str]) -> bool:
        auth = headers.get("Authorization") or headers.get("authorization") or ""
        return auth == f"Bearer {self.token}"

    def _dispatch(
        self,
        owner: str,
        repo: str,
        workflow: str,
        query: dict[str, list[str]],
        body: Optional[bytes],
        url: str,
    ) -> FakeResponse:
        payload = json.loads(body.decode("utf-8") if body else "{}")
        inputs = payload.get("inputs") or {}
        key = str(inputs.get("hextory_idempotency_key") or "")
        self.dispatch_count += 1
        if self.dispatch_without_listing:
            return FakeResponse(status=204, body=b"", url=url)
        run_id = self.next_id
        self.next_id += 1
        run = FakeRun(
            run_id=run_id,
            owner=owner,
            repo=repo,
            workflow=workflow,
            display_title=f"hextory-{key}",
            html_url=f"https://github.com/{owner}/{repo}/actions/runs/{run_id}",
            created_at=self.now,
        )
        self.runs[run_id] = run
        wants_details = self.return_run_details or (
            (query.get("return_run_details") or [""])[0] in {"true", "1"}
        )
        if wants_details:
            blob = json.dumps({"id": run_id, "workflow_run_id": run_id}).encode("utf-8")
            return FakeResponse(status=200, body=blob, url=url)
        return FakeResponse(status=204, body=b"", url=url)

    def _list_runs(
        self,
        owner: str,
        repo: str,
        workflow: str,
        query: dict[str, list[str]],
        url: str,
    ) -> FakeResponse:
        per_page = int((query.get("per_page") or ["20"])[0])
        matched = [
            run
            for run in self.runs.values()
            if run.owner == owner and run.repo == repo and run.workflow == workflow
        ]
        matched.sort(key=lambda r: r.created_at, reverse=True)
        sliced = matched[:per_page]
        blob = {
            "total_count": len(matched),
            "workflow_runs": [self._run_json(run) for run in sliced],
        }
        return FakeResponse(status=200, body=json.dumps(blob).encode("utf-8"), url=url)

    def _get_run(self, run_id: int, url: str) -> FakeResponse:
        run = self.runs.get(run_id)
        if run is None:
            return FakeResponse(status=404, body=b'{"message":"not found"}', url=url)
        if run.advance_on_poll and run.status not in {"completed"}:
            if run.status == "queued":
                run.status = "in_progress"
            elif run.status == "in_progress":
                run.status = "completed"
                run.conclusion = "success"
        return FakeResponse(
            status=200, body=json.dumps(self._run_json(run)).encode("utf-8"), url=url
        )

    def _logs(self, run_id: int, url: str) -> FakeResponse:
        run = self.runs.get(run_id)
        if run is None:
            return FakeResponse(status=404, body=b'{"message":"not found"}', url=url)
        if not run.logs_ready:
            return FakeResponse(status=404, body=b'{"message":"logs missing"}', url=url)
        if self.logs_redirect:
            return FakeResponse(
                status=302,
                body=b"",
                headers={"Location": self.signed_log_url},
                url=url,
            )
        return FakeResponse(status=200, body=logs_zip(run.logs), url=url)

    def _cancel(self, run_id: int, url: str) -> FakeResponse:
        run = self.runs.get(run_id)
        if run is None:
            return FakeResponse(status=404, body=b'{"message":"not found"}', url=url)
        if run.status == "completed":
            return FakeResponse(status=409, body=b'{"message":"already completed"}', url=url)
        run.status = "completed"
        run.conclusion = "cancelled"
        run.advance_on_poll = False
        return FakeResponse(status=202, body=b"", url=url)

    def _run_json(self, run: FakeRun) -> dict:
        created = run.created_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "id": run.run_id,
            "status": run.status,
            "conclusion": run.conclusion,
            "display_title": run.display_title,
            "html_url": run.html_url,
            "created_at": created,
            "run_started_at": created,
            "updated_at": created,
        }


def aged_run(*, run_id: int, key: str, age_s: int, now: datetime) -> FakeRun:
    return FakeRun(
        run_id=run_id,
        owner="acme",
        repo="widgets",
        workflow="build.yml",
        display_title=f"hextory-{key}",
        created_at=now - timedelta(seconds=age_s),
        advance_on_poll=False,
        status="completed",
        conclusion="success",
    )
