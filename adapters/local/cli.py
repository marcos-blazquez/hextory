"""Local CLI: hextory run / status / trajectory (DES-0002-J).

Default persistence is FileCheckpointer under ``.hextory/`` (travelers + FAIL
artifacts + idempotency map). Pass ``checkpointer=MemoryCheckpointer()`` or
``--memory`` for process-local / unit-test use. Optional ``--store-dir``
overrides the store root.

Runtime: ``--runtime pure`` (default, stable) or ``--runtime langgraph``
(optional extra: ``pip install -e ".[dev,langgraph]"``).

LLM: ``HEXTORY_LLM_MODE=null|echo|openai`` (default null; no cloud keys required).
Pass ``--llm-assist`` to set ``payload["llm_assist"]=True`` when a non-null LLM
is wired.

Metrics (DES-0006 / Q-OBS-3): after ``run``, dump counters to stdout (``--metrics-dump``)
or a file (``--metrics-file PATH``). No HTTP ``/metrics`` on local first slice.

Eval: ``--eval`` wires the default deterministic scorers into quality and prints
``eval_scores`` from ``ArtifactRef(kind="eval_score")``. Omitted → default path.

Trajectory: ``hextory trajectory <traveler_id>`` is a read-only export of the
persisted traveler timeline (routing, quality, artifacts, eval scores, audit).

Eval export: ``hextory eval-export`` writes offline JSONL dataset records from
persisted travelers (generic / LangSmith / Langfuse import shapes).

OTLP export: ``hextory otlp-export <traveler_id>`` encodes a redacted run
trajectory as OTLP/HTTP JSON or protobuf. ``--dry-run`` prints the payload
without a network call. ``hextory run --otlp-export`` is an opt-in post-run
hook; export failures never change the run exit code (SafeMetrics posture).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional

from adapters.local.echo_llm import llm_from_env
from adapters.local.file_checkpointer import DEFAULT_STORE_DIRNAME, FileCheckpointer
from adapters.local.file_idempotency import FileIdempotencyStore
from adapters.local.memory_checkpointer import MemoryCheckpointer
from adapters.local.journey_dump import dump_journey
from adapters.local.metrics_dump import dump_metrics
from adapters.local.sdd_status_reader import LocalSddStatusReader
from adapters.local.variable_source import default_variable_wiring
from adapters.observability.otlp_exporter import (
    OtlpExportError,
    encode_otlp_json,
    export_traveler,
    public_headers,
    resolve_export_config,
    safe_export_traveler,
)
from src.domain.eval_export import export_eval_jsonl
from src.domain.station_kind import export_station_kind_catalog
from src.domain.journey import build_journey_timeline, format_journey_text, journey_timeline_json
from src.domain.trajectory import build_trajectory, format_trajectory_text, trajectory_json
from src.gateway.request_gateway import RequestGateway
from src.graphs.registry import GraphRegistry
from src.graphs.runtime import PureGraphRunner
from src.graphs.linear_quality_gate import register_linear_quality_gate
from src.graphs.starter import register_starter
from src.policies.eval_scorers import DeterministicEval, default_scorers
from src.policies.gate import PolicyGatekeeper
from src.ports.checkpointer import Checkpointer
from src.ports.eval import EvalPort, decode_eval_digest
from src.ports.graph_runner import GraphRunner
from src.ports.idempotency import IdempotencyStore, InMemoryIdempotencyStore
from src.ports.llm import LlmPort, NullLlm
from src.ports.journey import InflightTracker, InMemoryJourney, JourneyPort
from src.ports.metrics import InMemoryMetrics, MetricsPort
from src.ports.variable_resolver import EnvironmentSource, VariableResolverPort


def _repo_root() -> Path:
    # adapters/local/cli.py → hextory/
    return Path(__file__).resolve().parents[2]


def default_store_dir(root: Optional[Path] = None) -> Path:
    return (root or _repo_root()) / DEFAULT_STORE_DIRNAME


def resolve_runner(runtime: str = "pure") -> GraphRunner:
    """Select GraphRunner. Default ``pure`` for stability; ``langgraph`` needs optional extra."""
    key = (runtime or "pure").strip().lower()
    if key == "pure":
        return PureGraphRunner()
    if key == "langgraph":
        try:
            from adapters.local.langgraph_runtime import LangGraphRunner
        except ImportError as exc:  # pragma: no cover - exercised when extra missing
            raise SystemExit(
                "langgraph runtime requested but langgraph is not installed. "
                'Install with: pip install -e ".[dev,langgraph]"'
            ) from exc
        return LangGraphRunner()
    raise SystemExit(f"unknown --runtime {runtime!r}; choose pure|langgraph")


def build_gateway(
    *,
    root: Optional[Path] = None,
    store_dir: Optional[Path] = None,
    checkpointer: Optional[Checkpointer] = None,
    use_memory: bool = False,
    runtime: str = "pure",
    runner: Optional[GraphRunner] = None,
    llm: Optional[LlmPort] = None,
    idempotency_store: Optional[IdempotencyStore] = None,
    metrics: Optional[MetricsPort] = None,
    eval_port: Optional[EvalPort] = None,
    journey: Optional[JourneyPort] = None,
    inflight: Optional[InflightTracker] = None,
    variable_resolver: Optional[VariableResolverPort] = None,
    environment_source: Optional[EnvironmentSource] = None,
    env_profiles_file: Optional[str] = None,
) -> tuple[RequestGateway, Checkpointer]:
    """Wire Gatekeeper + starter registry + checkpointer + optional GraphRunner/LLM.

    Default checkpointer is FileCheckpointer under ``root/.hextory``.
    MemoryCheckpointer is used when ``use_memory=True`` or when an explicit
    MemoryCheckpointer is passed (unit tests).
    Default runtime is pure registry walker; pass ``runtime="langgraph"`` or an
    explicit ``runner`` for the LangGraph adapter.
    Idempotency: FileIdempotencyStore under the same store root (or in-memory
    when ``use_memory``).
    """
    root = root or _repo_root()
    manifest = root / "config" / "sdd_status.json"
    docs_design = root / "docs" / "design"
    reader = LocalSddStatusReader(
        manifest_path=manifest if manifest.is_file() else None,
        docs_design_dir=docs_design if docs_design.is_dir() else None,
    )
    gatekeeper = PolicyGatekeeper(reader)
    selected_llm: LlmPort = llm if llm is not None else NullLlm()
    registry = GraphRegistry()
    register_starter(registry, sdd_id="DES-0002", llm=selected_llm, eval_port=eval_port)
    register_linear_quality_gate(
        registry, sdd_id="DES-0007", llm=selected_llm, eval_port=eval_port
    )

    resolved_store = store_dir or default_store_dir(root)
    if checkpointer is not None:
        cp: Checkpointer = checkpointer
    elif use_memory:
        cp = MemoryCheckpointer()
    else:
        cp = FileCheckpointer(resolved_store)

    if idempotency_store is not None:
        idem: IdempotencyStore = idempotency_store
    elif use_memory or isinstance(cp, MemoryCheckpointer):
        idem = InMemoryIdempotencyStore()
    else:
        idem = FileIdempotencyStore(resolved_store)

    selected = runner if runner is not None else resolve_runner(runtime)
    resolver, env_source = default_variable_wiring(
        variable_resolver=variable_resolver,
        environment_source=environment_source,
        profiles_file=env_profiles_file,
    )
    gateway = RequestGateway(
        gatekeeper=gatekeeper,
        registry=registry,
        checkpointer=cp,
        runner=selected,
        idempotency_store=idem,
        metrics=metrics,
        journey=journey,
        inflight=inflight,
        variable_resolver=resolver,
        environment_source=env_source,
    )
    return gateway, cp


def _print_traveler_summary(traveler: Any, *, denied: bool = False, reason: str = "") -> None:
    print(f"traveler_id={traveler.traveler_id}")
    print(f"status={traveler.status.value}")
    print(f"sdd_id={traveler.sdd_id}")
    print(f"workflow_id={traveler.workflow_id}")
    print(f"rework_count={traveler.rework_count}/{traveler.max_rework}")
    if traveler.checkpoint_ref:
        print(f"checkpoint_ref={traveler.checkpoint_ref}")
    if denied or traveler.status.value == "denied":
        print(f"denied=True reason={reason or _deny_reason(traveler)}")
    if traveler.payload.get("llm_note"):
        print(f"llm_note={traveler.payload['llm_note']}")
    if traveler.payload.get("quality_llm_note"):
        print(f"quality_llm_note={traveler.payload['quality_llm_note']}")
    fail_arts = [a for a in traveler.artifact_refs if a.kind in ("quality_fail", "defect")]
    if fail_arts:
        print(f"quality_fail_artifacts={len(fail_arts)}")
        for a in fail_arts[-3:]:
            print(f"  {a.kind}: {a.uri}")
    eval_arts = [a for a in traveler.artifact_refs if a.kind == "eval_score"]
    if eval_arts:
        print("eval_scores:")
        for a in eval_arts:
            doc = decode_eval_digest(a.digest) or {}
            scorer = doc.get("scorer", a.uri.rsplit("/", 1)[-1])
            score = doc.get("score")
            threshold = doc.get("threshold")
            passed = doc.get("passed")
            passed_txt = "true" if passed is True else "false" if passed is False else "?"
            print(
                f"  {scorer} score={score} threshold={threshold} passed={passed_txt}"
            )
    history = traveler.routing_history
    tail = history[-5:] if len(history) > 5 else history
    print("routing_history (tail):")
    for ev in tail:
        print(f"  [{ev.seq}] {ev.node_id}/{ev.decision.value} — {ev.notes}")


def _deny_reason(traveler: Any) -> str:
    for ev in reversed(traveler.routing_history):
        if ev.decision.value == "deny":
            return ev.notes
    return ""


def _parse_cli_vars(pairs: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in pairs:
        if "=" not in item:
            raise SystemExit(f"invalid --var {item!r}; expected NAME=VALUE")
        name, value = item.split("=", 1)
        name = name.strip()
        if not name:
            raise SystemExit(f"invalid --var {item!r}; expected NAME=VALUE")
        parsed[name] = value
    return parsed


def _store_dir_from_args(args: argparse.Namespace, root: Path) -> Path:
    if getattr(args, "store_dir", None):
        return Path(args.store_dir)
    if getattr(args, "state_dir", None):
        return Path(args.state_dir)
    return default_store_dir(root)


def cmd_run(args: argparse.Namespace) -> int:
    root = _repo_root()
    runtime = getattr(args, "runtime", "pure") or "pure"
    try:
        llm = llm_from_env()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    metrics: Optional[MetricsPort] = None
    journey: Optional[InMemoryJourney] = None
    dump_obs = bool(
        getattr(args, "metrics_dump", False)
        or getattr(args, "metrics_file", None)
        or getattr(args, "journey_file", None)
    )
    if dump_obs:
        metrics = InMemoryMetrics()
        journey = InMemoryJourney()
    eval_port: Optional[EvalPort] = None
    if getattr(args, "eval", False):
        eval_port = DeterministicEval(default_scorers())
    env_profiles_file = getattr(args, "env_profiles_file", None)
    if args.memory:
        gateway, _ = build_gateway(
            root=root,
            use_memory=True,
            runtime=runtime,
            llm=llm,
            metrics=metrics,
            eval_port=eval_port,
            journey=journey,
            env_profiles_file=env_profiles_file,
        )
    else:
        gateway, _ = build_gateway(
            root=root,
            store_dir=_store_dir_from_args(args, root),
            runtime=runtime,
            llm=llm,
            metrics=metrics,
            eval_port=eval_port,
            journey=journey,
            env_profiles_file=env_profiles_file,
        )
    payload: dict[str, Any] = {}
    if args.payload:
        payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
    if args.force_quality:
        payload["force_quality"] = args.force_quality
    if args.fail_until_rework is not None:
        payload["fail_until_rework"] = args.fail_until_rework
    if getattr(args, "llm_assist", False):
        payload["llm_assist"] = True
    if getattr(args, "timeout_seconds", None) is not None:
        payload["timeout_seconds"] = args.timeout_seconds
    inline_vars = _parse_cli_vars(getattr(args, "var", None) or [])
    if inline_vars:
        existing = payload.get("vars") if isinstance(payload.get("vars"), dict) else {}
        payload["vars"] = {**existing, **inline_vars}

    result = gateway.run(
        workflow_id=args.workflow,
        sdd_id=args.sdd,
        payload=payload,
        idempotency_key=args.idempotency_key,
        correlation_id=getattr(args, "correlation_id", None),
        env_profile=getattr(args, "env_profile", None),
    )
    _print_traveler_summary(result.traveler, denied=result.denied, reason=result.reason)
    if result.correlation_id:
        print(f"correlation_id={result.correlation_id}")
    if metrics is not None:
        dump_metrics(metrics, dest=getattr(args, "metrics_file", None) or None)
    if journey is not None:
        journey_dest = getattr(args, "journey_file", None)
        if not journey_dest and getattr(args, "metrics_file", None):
            journey_dest = str(Path(args.metrics_file).with_suffix(".journey.jsonl"))
        dump_journey(
            journey,
            dest=journey_dest,
            stream=sys.stdout if getattr(args, "metrics_dump", False) and not journey_dest else None,
        )
    if getattr(args, "otlp_export", False):
        _post_run_otlp_export(result.traveler, args)
    return 1 if result.denied else 0


def _post_run_otlp_export(traveler: Any, args: argparse.Namespace) -> None:
    """Opt-in post-run OTLP hook. Failures are logged and never fail the run."""
    preset = (getattr(args, "otlp_preset", None) or "generic").strip().lower()
    fmt = getattr(args, "otlp_format", None)
    endpoint = getattr(args, "otlp_endpoint", None)
    result = safe_export_traveler(
        traveler,
        preset=preset,
        format=fmt,
        endpoint=endpoint,
        dry_run=False,
    )
    if result is None:
        print("otlp-export warning: post-run export failed (run unaffected)", file=sys.stderr)
        return
    print(
        f"otlp-export ok preset={result.preset} format={result.format} "
        f"status={result.status_code}",
        file=sys.stderr,
    )


def _checkpointer_from_args(args: argparse.Namespace, root: Path) -> Checkpointer:
    if getattr(args, "memory", False):
        return MemoryCheckpointer()
    return FileCheckpointer(_store_dir_from_args(args, root))


def cmd_trajectory(args: argparse.Namespace) -> int:
    """Read-only trajectory export over the local checkpointer."""
    root = _repo_root()
    traveler_id = args.traveler_id
    checkpointer = _checkpointer_from_args(args, root)
    traveler = checkpointer.load(traveler_id)
    if traveler is None:
        print(f"traveler not found: {traveler_id}", file=sys.stderr)
        store = _store_dir_from_args(args, root)
        print(
            f"hint: expected file under {store / 'travelers'}",
            file=sys.stderr,
        )
        return 1

    trajectory = build_trajectory(traveler, audit_events=traveler.audit)
    fmt = (getattr(args, "format", None) or "text").strip().lower()
    if fmt == "json":
        rendered = trajectory_json(trajectory)
    else:
        rendered = format_trajectory_text(trajectory)

    output = getattr(args, "output", None)
    if output:
        Path(output).write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


def _list_traveler_ids(checkpointer: Checkpointer) -> list[str]:
    lister = getattr(checkpointer, "list_ids", None)
    if callable(lister):
        return [str(item) for item in lister()]
    return []


def cmd_eval_export(args: argparse.Namespace) -> int:
    """Read-only JSONL eval-dataset export over the local checkpointer."""
    root = _repo_root()
    traveler_ids = list(getattr(args, "traveler_ids", None) or [])
    export_all = bool(getattr(args, "all", False))
    if export_all and traveler_ids:
        print("eval-export: pass traveler ids or --all, not both", file=sys.stderr)
        return 2
    if not export_all and not traveler_ids:
        print(
            "eval-export: specify one or more traveler ids, or --all",
            file=sys.stderr,
        )
        return 2

    checkpointer = _checkpointer_from_args(args, root)
    if export_all:
        traveler_ids = _list_traveler_ids(checkpointer)

    travelers = []
    missing: list[str] = []
    for traveler_id in traveler_ids:
        traveler = checkpointer.load(traveler_id)
        if traveler is None:
            missing.append(traveler_id)
            continue
        travelers.append(traveler)
    if missing:
        store = _store_dir_from_args(args, root)
        for traveler_id in missing:
            print(f"traveler not found: {traveler_id}", file=sys.stderr)
        print(
            f"hint: expected file under {store / 'travelers'}",
            file=sys.stderr,
        )
        return 1

    preset = (getattr(args, "preset", None) or "generic").strip().lower()
    rendered = export_eval_jsonl(travelers, preset=preset)
    output = getattr(args, "output", None)
    if output:
        Path(output).write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


def cmd_journey(args: argparse.Namespace) -> int:
    """Read-only journey timeline over the local checkpointer."""
    root = _repo_root()
    traveler_id = args.traveler_id
    checkpointer = _checkpointer_from_args(args, root)
    traveler = checkpointer.load(traveler_id)
    if traveler is None:
        print(f"traveler not found: {traveler_id}", file=sys.stderr)
        store = _store_dir_from_args(args, root)
        print(
            f"hint: expected file under {store / 'travelers'}",
            file=sys.stderr,
        )
        return 1

    timeline = build_journey_timeline(traveler)
    if getattr(args, "json", False):
        rendered = json.dumps(journey_timeline_json(timeline), indent=2, sort_keys=True) + "\n"
    else:
        rendered = format_journey_text(timeline)

    output = getattr(args, "output", None)
    if output:
        Path(output).write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    root = _repo_root()
    # Optional override: load a snapshot JSON (still supported for ad-hoc dumps).
    if args.from_json:
        from src.domain.traveler import DigitalTraveler

        data = json.loads(Path(args.from_json).read_text(encoding="utf-8"))
        traveler = DigitalTraveler.model_validate(data)
        _print_traveler_summary(traveler)
        return 0

    runtime = getattr(args, "runtime", "pure") or "pure"
    if args.memory:
        gateway, _ = build_gateway(root=root, use_memory=True, runtime=runtime)
    else:
        gateway, _ = build_gateway(
            root=root,
            store_dir=_store_dir_from_args(args, root),
            runtime=runtime,
        )

    traveler = gateway.status(args.traveler)
    if traveler is None:
        print(f"traveler not found: {args.traveler}", file=sys.stderr)
        store = _store_dir_from_args(args, root)
        print(
            f"hint: expected file under {store / 'travelers'} "
            f"(or pass --from-json <snapshot>)",
            file=sys.stderr,
        )
        return 1
    _print_traveler_summary(traveler)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hextory", description="Hextory local factory CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Start a workflow run")
    run_p.add_argument("--sdd", required=True, help="SDD id e.g. DES-0002")
    run_p.add_argument("--workflow", default="starter_factory")
    run_p.add_argument("--payload", help="Path to JSON payload")
    run_p.add_argument(
        "--env-profile",
        default=None,
        help="Environment profile id for DES-0008/DES-0009 variable resolve",
    )
    run_p.add_argument(
        "--env-profiles-file",
        default=None,
        help="JSON file of Environment profiles (overrides HEXTORY_ENV_PROFILES_FILE)",
    )
    run_p.add_argument(
        "--var",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="In-flow variable (repeatable); merged into payload.vars",
    )
    run_p.add_argument("--force-quality", choices=["PASS", "FAIL"])
    run_p.add_argument("--fail-until-rework", type=int, default=None)
    run_p.add_argument("--idempotency-key", default=None)
    run_p.add_argument(
        "--timeout-seconds",
        type=float,
        default=None,
        help="Optional request timeout recorded as deadline metadata",
    )
    run_p.add_argument(
        "--llm-assist",
        action="store_true",
        help="Ask assembly/quality to call the wired LlmPort (HEXTORY_LLM_MODE)",
    )
    run_p.add_argument(
        "--store-dir",
        default=None,
        help=f"FileCheckpointer root (default: <repo>/{DEFAULT_STORE_DIRNAME})",
    )
    run_p.add_argument(
        "--memory",
        action="store_true",
        help="Use process-local MemoryCheckpointer instead of file store",
    )
    run_p.add_argument(
        "--runtime",
        choices=["pure", "langgraph"],
        default="pure",
        help="Graph runner: pure (default, stable) or langgraph (optional extra)",
    )
    run_p.add_argument(
        "--metrics-dump",
        action="store_true",
        help="After run, dump DES-0006 metric counters to stdout (Q-OBS-3)",
    )
    run_p.add_argument(
        "--metrics-file",
        default=None,
        help="After run, write metric dump to this file path (Q-OBS-3)",
    )
    run_p.add_argument(
        "--eval",
        action="store_true",
        help="Enable default deterministic eval scorers and print eval_score results",
    )
    run_p.add_argument(
        "--otlp-export",
        action="store_true",
        help="After the run, export an OTLP/HTTP trace (failures never fail the run)",
    )
    run_p.add_argument(
        "--otlp-preset",
        choices=["generic", "langsmith", "langfuse"],
        default="generic",
        help="OTLP vendor preset used with --otlp-export",
    )
    run_p.add_argument(
        "--otlp-format",
        choices=["json", "protobuf"],
        default=None,
        help="OTLP wire format used with --otlp-export",
    )
    run_p.add_argument(
        "--otlp-endpoint",
        default=None,
        help="OTLP traces URL used with --otlp-export",
    )
    run_p.add_argument(
        "--correlation-id",
        default=None,
        help="Optional inbound correlation id (defaults to traveler_id)",
    )
    run_p.add_argument(
        "--journey-file",
        default=None,
        help="After run, write journey event JSONL to this file path",
    )
    run_p.set_defaults(func=cmd_run)

    st_p = sub.add_parser("status", help="Show traveler status / routing tail")
    st_p.add_argument("--traveler", required=True)
    st_p.add_argument("--from-json", help="Load traveler snapshot JSON (optional override)")
    st_p.add_argument(
        "--store-dir",
        default=None,
        help=f"FileCheckpointer root (default: <repo>/{DEFAULT_STORE_DIRNAME})",
    )
    st_p.add_argument(
        "--memory",
        action="store_true",
        help="Use MemoryCheckpointer (empty unless same process)",
    )
    st_p.add_argument(
        "--runtime",
        choices=["pure", "langgraph"],
        default="pure",
        help="Graph runner used when building gateway (status loads via checkpointer)",
    )
    st_p.set_defaults(func=cmd_status)

    tr_p = sub.add_parser(
        "trajectory",
        help="Export a read-only run trajectory (json or text)",
    )
    tr_p.add_argument("traveler_id", help="Traveler id to inspect")
    tr_p.add_argument(
        "--format",
        choices=["json", "text"],
        default="text",
        help="Output format (default: text)",
    )
    tr_p.add_argument(
        "--output",
        default=None,
        help="Write the trajectory to this path instead of stdout",
    )
    tr_p.add_argument(
        "--store-dir",
        default=None,
        help=f"FileCheckpointer root (default: <repo>/{DEFAULT_STORE_DIRNAME})",
    )
    tr_p.add_argument(
        "--state-dir",
        default=None,
        help="Alias for --store-dir (local checkpointer root)",
    )
    tr_p.add_argument(
        "--memory",
        action="store_true",
        help="Use MemoryCheckpointer (empty unless same process)",
    )
    tr_p.set_defaults(func=cmd_trajectory)

    jn_p = sub.add_parser(
        "journey",
        help="Show a traveler journey timeline (table or --json)",
    )
    jn_p.add_argument("traveler_id", help="Traveler id to inspect")
    jn_p.add_argument(
        "--json",
        action="store_true",
        help="Print JourneyTimeline JSON instead of a table",
    )
    jn_p.add_argument(
        "--output",
        default=None,
        help="Write the journey to this path instead of stdout",
    )
    jn_p.add_argument(
        "--store-dir",
        default=None,
        help=f"FileCheckpointer root (default: <repo>/{DEFAULT_STORE_DIRNAME})",
    )
    jn_p.add_argument(
        "--state-dir",
        default=None,
        help="Alias for --store-dir (local checkpointer root)",
    )
    jn_p.add_argument(
        "--memory",
        action="store_true",
        help="Use MemoryCheckpointer (empty unless same process)",
    )
    jn_p.set_defaults(func=cmd_journey)

    ex_p = sub.add_parser(
        "eval-export",
        help="Export persisted runs as offline JSONL eval datasets",
    )
    ex_p.add_argument(
        "traveler_ids",
        nargs="*",
        help="Traveler ids to export (omit when using --all)",
    )
    ex_p.add_argument(
        "--all",
        action="store_true",
        help="Export every persisted traveler in the local store",
    )
    ex_p.add_argument(
        "--preset",
        choices=["generic", "langsmith", "langfuse"],
        default="generic",
        help="Dataset shape: generic (default), langsmith, or langfuse",
    )
    ex_p.add_argument(
        "--output",
        default=None,
        help="Write JSONL to this path instead of stdout",
    )
    ex_p.add_argument(
        "--store-dir",
        default=None,
        help=f"FileCheckpointer root (default: <repo>/{DEFAULT_STORE_DIRNAME})",
    )
    ex_p.add_argument(
        "--state-dir",
        default=None,
        help="Alias for --store-dir (local checkpointer root)",
    )
    ex_p.add_argument(
        "--memory",
        action="store_true",
        help="Use MemoryCheckpointer (empty unless same process)",
    )
    ex_p.set_defaults(func=cmd_eval_export)

    sk_p = sub.add_parser(
        "station-kinds",
        help="Export the station-kind catalog (DES-0012)",
    )
    sk_p.add_argument(
        "--format",
        choices=["json"],
        default="json",
        help="Output format (default: json)",
    )
    sk_p.set_defaults(func=cmd_station_kinds)

    otlp_p = sub.add_parser(
        "otlp-export",
        help="Export a persisted run as an OTLP/HTTP trace (JSON or protobuf)",
    )
    otlp_p.add_argument("traveler_id", help="Traveler id to export")
    otlp_p.add_argument(
        "--preset",
        choices=["generic", "langsmith", "langfuse"],
        default="generic",
        help="Vendor preset: generic (default), langsmith, or langfuse",
    )
    otlp_p.add_argument(
        "--format",
        choices=["json", "protobuf"],
        default=None,
        help="Wire format (default: protobuf for langsmith, json otherwise)",
    )
    otlp_p.add_argument(
        "--endpoint",
        default=None,
        help="OTLP traces URL (overrides OTEL_EXPORTER_OTLP_TRACES_ENDPOINT)",
    )
    otlp_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print and validate the payload without sending it",
    )
    otlp_p.add_argument(
        "--store-dir",
        default=None,
        help=f"FileCheckpointer root (default: <repo>/{DEFAULT_STORE_DIRNAME})",
    )
    otlp_p.add_argument(
        "--state-dir",
        default=None,
        help="Alias for --store-dir (local checkpointer root)",
    )
    otlp_p.add_argument(
        "--memory",
        action="store_true",
        help="Use MemoryCheckpointer (empty unless same process)",
    )
    otlp_p.set_defaults(func=cmd_otlp_export)

    return parser


def cmd_otlp_export(args: argparse.Namespace) -> int:
    """Read-only OTLP/HTTP export over the local checkpointer."""
    root = _repo_root()
    traveler_id = args.traveler_id
    checkpointer = _checkpointer_from_args(args, root)
    traveler = checkpointer.load(traveler_id)
    if traveler is None:
        print(f"traveler not found: {traveler_id}", file=sys.stderr)
        store = _store_dir_from_args(args, root)
        print(
            f"hint: expected file under {store / 'travelers'}",
            file=sys.stderr,
        )
        return 1

    preset = (getattr(args, "preset", None) or "generic").strip().lower()
    fmt = getattr(args, "format", None)
    endpoint = getattr(args, "endpoint", None)
    dry_run = bool(getattr(args, "dry_run", False))
    try:
        result = export_traveler(
            traveler,
            preset=preset,
            format=fmt,
            endpoint=endpoint,
            dry_run=dry_run,
        )
    except OtlpExportError as exc:
        print(f"otlp-export failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 — CLI reports unexpected encode/send errors
        print(f"otlp-export failed: {exc}", file=sys.stderr)
        return 1

    if dry_run:
        config = resolve_export_config(
            preset=preset,
            format=fmt,
            endpoint=endpoint,
            require_endpoint=False,
        )
        header = {
            "dry_run": True,
            "preset": result.preset,
            "format": result.format,
            "endpoint": result.endpoint,
            "content_type": result.content_type,
            "payload_bytes": len(result.payload),
            "headers": public_headers(config.headers),
        }
        sys.stdout.write(json.dumps(header, sort_keys=True) + "\n")
        sys.stdout.write(encode_otlp_json(result.request).decode("utf-8") + "\n")
        return 0

    print(
        f"otlp-export ok traveler_id={traveler_id} preset={result.preset} "
        f"format={result.format} status={result.status_code}"
    )
    return 0


def cmd_station_kinds(args: argparse.Namespace) -> int:
    """Print the pure station-kind catalog (DES-0012-P / Q-SKC-10)."""
    fmt = (getattr(args, "format", None) or "json").strip().lower()
    if fmt != "json":
        print(f"station-kinds: unsupported --format {fmt!r}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(export_station_kind_catalog(), indent=2, sort_keys=False) + "\n")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
