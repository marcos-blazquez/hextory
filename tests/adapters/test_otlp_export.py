"""CLI + local HTTP stub acceptance tests for OTLP/HTTP trace export."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from adapters.local.cli import main
from adapters.observability.otlp_exporter import (
    encode_otlp_protobuf,
    export_traveler,
    trajectory_to_otlp_request,
)
from src.domain.trajectory import REDACTED, build_trajectory
from tests.unit.test_otlp_exporter import decode_otlp_protobuf

REPO = Path(__file__).resolve().parents[2]


class _StubState:
    def __init__(self) -> None:
        self.status = 200
        self.requests: list[dict[str, Any]] = []


def _make_handler(state: _StubState):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            headers = {k.lower(): v for k, v in self.headers.items()}
            state.requests.append(
                {
                    "path": self.path,
                    "headers": headers,
                    "body": body,
                    "content_type": headers.get("content-type"),
                }
            )
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

    return Handler


class StubCollector:
    def __init__(self, status: int = 200) -> None:
        self.state = _StubState()
        self.state.status = status
        self.server = HTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def endpoint(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/v1/traces"

    def start(self) -> "StubCollector":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _traveler_id_from_out(out: str) -> str:
    for line in out.splitlines():
        if line.startswith("traveler_id="):
            return line.split("=", 1)[1].strip()
    raise AssertionError(f"traveler_id missing from output:\n{out}")


def _run(store: Path, capsys, monkeypatch, extra: list[str] | None = None) -> str:
    monkeypatch.chdir(REPO)
    args = [
        "run",
        "--sdd",
        "DES-0002",
        "--workflow",
        "starter_factory",
        "--force-quality",
        "PASS",
        "--eval",
        "--store-dir",
        str(store),
    ]
    if extra:
        args.extend(extra)
    code = main(args)
    captured = capsys.readouterr()
    assert code == 0, captured.out + captured.err
    return _traveler_id_from_out(captured.out)


def _load_traveler(store: Path, traveler_id: str):
    from adapters.local.file_checkpointer import FileCheckpointer

    traveler = FileCheckpointer(store).load(traveler_id)
    assert traveler is not None
    return traveler


def test_stub_accepts_json_and_protobuf_payloads(capsys, monkeypatch, tmp_path):
    store = tmp_path / ".hextory-otlp"
    traveler_id = _run(store, capsys, monkeypatch)
    traveler = _load_traveler(store, traveler_id)
    collector = StubCollector().start()
    try:
        json_result = export_traveler(
            traveler,
            preset="generic",
            format="json",
            endpoint=collector.endpoint,
            environ={},
        )
        proto_result = export_traveler(
            traveler,
            preset="generic",
            format="protobuf",
            endpoint=collector.endpoint,
            environ={},
        )
    finally:
        collector.stop()

    assert json_result.status_code == 200
    assert proto_result.status_code == 200
    assert len(collector.state.requests) == 2
    json_req, proto_req = collector.state.requests
    assert json_req["content_type"].startswith("application/json")
    parsed = json.loads(json_req["body"].decode("utf-8"))
    spans = parsed["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[0]["name"] == "hextory.run"
    assert any(span["name"].startswith("hextory.station.") for span in spans[1:])
    assert proto_req["content_type"].startswith("application/x-protobuf")
    decoded = decode_otlp_protobuf(proto_req["body"])
    assert decoded[0]["name"] == "hextory.run"
    expected = encode_otlp_protobuf(
        trajectory_to_otlp_request(build_trajectory(traveler), traveler=traveler)
    )
    assert proto_req["body"] == expected


def test_langsmith_and_langfuse_presets_send_vendor_headers(
    capsys, monkeypatch, tmp_path
):
    store = tmp_path / ".hextory-vendors"
    traveler_id = _run(store, capsys, monkeypatch)
    traveler = _load_traveler(store, traveler_id)
    collector = StubCollector().start()
    try:
        export_traveler(
            traveler,
            preset="langsmith",
            endpoint=collector.endpoint,
            environ={
                "LANGSMITH_API_KEY": "ls-stub-key",
                "LANGSMITH_PROJECT": "hextory-ci",
            },
        )
        export_traveler(
            traveler,
            preset="langfuse",
            endpoint=collector.endpoint,
            environ={
                "LANGFUSE_PUBLIC_KEY": "pk-stub",
                "LANGFUSE_SECRET_KEY": "sk-stub",
            },
        )
    finally:
        collector.stop()

    ls_headers = collector.state.requests[0]["headers"]
    assert collector.state.requests[0]["content_type"].startswith("application/x-protobuf")
    assert ls_headers.get("x-api-key") == "ls-stub-key"
    assert ls_headers.get("langsmith-project") == "hextory-ci"
    lf_headers = collector.state.requests[1]["headers"]
    assert collector.state.requests[1]["content_type"].startswith("application/json")
    assert lf_headers.get("authorization", "").startswith("Basic ")
    assert "pk-stub" not in collector.state.requests[1]["body"].decode("latin1")
    assert "sk-stub" not in collector.state.requests[1]["body"].decode("latin1")


def test_cli_dry_run_prints_redacted_payload_without_network(
    capsys, monkeypatch, tmp_path
):
    store = tmp_path / ".hextory-dry"
    traveler_id = _run(store, capsys, monkeypatch)
    traveler = _load_traveler(store, traveler_id)
    traveler.payload["api_key"] = "should-not-leak-otlp"
    traveler.payload["email"] = "hidden@example.com"
    from adapters.local.file_checkpointer import FileCheckpointer

    FileCheckpointer(store).save(traveler.traveler_id, traveler)

    code = main(
        [
            "otlp-export",
            traveler_id,
            "--preset",
            "generic",
            "--format",
            "json",
            "--dry-run",
            "--store-dir",
            str(store),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.err
    lines = [line for line in captured.out.splitlines() if line.strip()]
    header = json.loads(lines[0])
    payload = json.loads(lines[1])
    assert header["dry_run"] is True
    assert header["format"] == "json"
    blob = captured.out
    assert "should-not-leak-otlp" not in blob
    assert "hidden@example.com" not in blob
    assert REDACTED in blob
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[0]["name"] == "hextory.run"


def test_cli_live_export_json_against_stub(capsys, monkeypatch, tmp_path):
    store = tmp_path / ".hextory-cli-live"
    traveler_id = _run(store, capsys, monkeypatch)
    collector = StubCollector().start()
    try:
        code = main(
            [
                "otlp-export",
                traveler_id,
                "--preset",
                "generic",
                "--format",
                "json",
                "--endpoint",
                collector.endpoint,
                "--store-dir",
                str(store),
            ]
        )
        captured = capsys.readouterr()
    finally:
        collector.stop()
    assert code == 0, captured.err
    assert "otlp-export ok" in captured.out
    assert collector.state.requests
    assert collector.state.requests[0]["content_type"].startswith("application/json")


def test_cli_http_errors_and_unreachable_endpoint_are_nonzero(
    capsys, monkeypatch, tmp_path
):
    store = tmp_path / ".hextory-errors"
    traveler_id = _run(store, capsys, monkeypatch)

    for status in (400, 503):
        collector = StubCollector(status=status).start()
        try:
            code = main(
                [
                    "otlp-export",
                    traveler_id,
                    "--endpoint",
                    collector.endpoint,
                    "--store-dir",
                    str(store),
                ]
            )
            captured = capsys.readouterr()
        finally:
            collector.stop()
        assert code != 0
        assert "otlp-export failed" in captured.err
        assert str(status) in captured.err

    code = main(
        [
            "otlp-export",
            traveler_id,
            "--endpoint",
            "http://127.0.0.1:1/v1/traces",
            "--store-dir",
            str(store),
        ]
    )
    captured = capsys.readouterr()
    assert code != 0
    assert "otlp-export failed" in captured.err


def test_cli_missing_traveler_exits_nonzero(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory-missing-otlp"
    store.mkdir()
    code = main(
        [
            "otlp-export",
            "trv_does_not_exist",
            "--dry-run",
            "--store-dir",
            str(store),
        ]
    )
    captured = capsys.readouterr()
    assert code != 0
    assert "traveler not found" in captured.err


def test_post_run_hook_is_non_fatal_on_export_failure(capsys, monkeypatch, tmp_path):
    store = tmp_path / ".hextory-hook-fail"
    monkeypatch.chdir(REPO)
    code = main(
        [
            "run",
            "--sdd",
            "DES-0002",
            "--force-quality",
            "PASS",
            "--store-dir",
            str(store),
            "--otlp-export",
            "--otlp-preset",
            "generic",
            "--otlp-endpoint",
            "http://127.0.0.1:1/v1/traces",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "traveler_id=" in captured.out
    assert "status=shipped" in captured.out
    assert "otlp-export warning" in captured.err


def test_post_run_hook_exports_to_stub(capsys, monkeypatch, tmp_path):
    store = tmp_path / ".hextory-hook-ok"
    collector = StubCollector().start()
    try:
        traveler_id = _run(
            store,
            capsys,
            monkeypatch,
            extra=[
                "--otlp-export",
                "--otlp-preset",
                "generic",
                "--otlp-format",
                "json",
                "--otlp-endpoint",
                collector.endpoint,
            ],
        )
    finally:
        collector.stop()
    assert traveler_id
    assert collector.state.requests
    body = json.loads(collector.state.requests[0]["body"].decode("utf-8"))
    spans = body["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[0]["name"] == "hextory.run"
