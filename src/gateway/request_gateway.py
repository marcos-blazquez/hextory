"""RequestGateway — accept run/resume; interceptor chain; create traveler; invoke graph."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from src.domain.journey import station_durations
from src.domain.statuses import QualityResult, RoutingDecision, TravelerStatus
from src.domain.traveler import DEFAULT_MAX_REWORK, DigitalTraveler
from src.graphs.registry import GraphRegistry, WorkflowDefinition
from src.graphs.runtime import PureGraphRunner
from src.policies.correlation import resolve_correlation_id
from src.policies.run_inputs import RUN_INPUT_ERROR_KEY, RunInputError, bind_run_inputs
from src.policies.interceptors import (
    IdempotencyInterceptor,
    Interceptor,
    RequestContext,
    default_interceptor_chain,
    run_chain,
)
from src.ports.checkpointer import Checkpointer
from src.ports.clock import Clock, SystemClock
from src.ports.gatekeeper import Gatekeeper
from src.ports.graph_runner import GraphRunner
from src.ports.id_generator import IdGenerator, UuidGenerator
from src.ports.idempotency import IdempotencyStore, InMemoryIdempotencyStore
from src.ports.journey import (
    CORRELATION_PAYLOAD_KEY,
    CORRELATION_REJECTED_NOTE,
    InflightTracker,
    JourneyEvent,
    JourneyPort,
    NoOpJourney,
    SafeJourney,
)
from src.ports.variable_resolver import (
    ERROR_ENV_PROFILE_NOT_FOUND,
    RESOLVE_ERROR_PAYLOAD_KEY,
    VARS_METADATA_KEY,
    VARS_PAYLOAD_KEY,
    EnvironmentSource,
    ResolveError,
    VariableResolverPort,
    snapshot_vars,
    station_input_fields,
)
from src.ports.metrics import (
    METRIC_GATE_DENIALS,
    METRIC_OLDEST_INFLIGHT_AGE,
    METRIC_QUALITY_FAIL,
    METRIC_REWORK,
    METRIC_RUN_DURATION,
    METRIC_RUN_ERRORS,
    METRIC_RUNS_ACCEPTED,
    METRIC_RUNS_TERMINAL,
    METRIC_STATION_DURATION,
    METRIC_TRAVELERS_INFLIGHT,
    MetricsPort,
    NoOpMetrics,
    SafeMetrics,
)

_TERMINAL_STATUSES = {
    TravelerStatus.SHIPPED,
    TravelerStatus.ESCALATED,
    TravelerStatus.DENIED,
}


@dataclass
class RunResult:
    traveler: DigitalTraveler
    denied: bool
    reason: str = ""
    correlation_id: str = ""
    correlation_id_rejected: bool = False


class RequestGateway:
    def __init__(
        self,
        *,
        gatekeeper: Gatekeeper,
        registry: GraphRegistry,
        id_generator: Optional[IdGenerator] = None,
        clock: Optional[Clock] = None,
        checkpointer: Optional[Checkpointer] = None,
        interceptors: Optional[list[Interceptor]] = None,
        traveler_store: Optional[dict[str, DigitalTraveler]] = None,
        runner: Optional[GraphRunner] = None,
        idempotency_store: Optional[IdempotencyStore] = None,
        metrics: Optional[MetricsPort] = None,
        variable_resolver: Optional[VariableResolverPort] = None,
        environment_source: Optional[EnvironmentSource] = None,
        journey: Optional[JourneyPort] = None,
        inflight: Optional[InflightTracker] = None,
    ) -> None:
        self._gatekeeper = gatekeeper
        self._registry = registry
        self._ids = id_generator or UuidGenerator()
        self._clock = clock or SystemClock()
        self._checkpointer = checkpointer
        self._idempotency: IdempotencyStore = (
            idempotency_store or InMemoryIdempotencyStore()
        )
        if interceptors is not None:
            self._interceptors = interceptors
        else:
            self._interceptors = default_interceptor_chain(
                gatekeeper,
                idempotency_store=self._idempotency,
            )
        # Keep gateway store and interceptor store aligned when chain is custom.
        for it in self._interceptors:
            if isinstance(it, IdempotencyInterceptor):
                self._idempotency = it.store
                break
        # In-process store for status lookups (local slice / tests).
        self._store: dict[str, DigitalTraveler] = (
            traveler_store if traveler_store is not None else {}
        )
        # Default remains pure registry walker for stability (DES-0002-B optional LangGraph).
        self._runner: GraphRunner = runner if runner is not None else PureGraphRunner()
        # DES-0006: best-effort metrics (never fail the business run).
        self._metrics: MetricsPort = SafeMetrics(metrics or NoOpMetrics())
        # DES-0010: best-effort journey events + in-process in-flight tracker.
        self._journey: JourneyPort = SafeJourney(journey or NoOpJourney())
        self._inflight: InflightTracker = inflight or InflightTracker()
        # DES-0008: optional `{{var}}` resolve of station inputs at run accept.
        self._resolver = variable_resolver
        self._env_source = environment_source

    def _resolve_vars(
        self, ctx: RequestContext, env_profile: Optional[str]
    ) -> Optional[ResolveError]:
        """Merge scopes + resolve station inputs into ``ctx.payload`` (DES-0008-E).

        Runs after the interceptor chain (so idempotent replay and Gatekeeper are
        unchanged) and before any node. DES-0009-G / Q-RUN-1: consumer
        ``payload["vars"]`` is treated as in-flow and merged with adapter
        Environment using DES-0008-G (in-flow > Environment > defaults); client
        keys are never wiped. On failure ``ctx.payload`` keeps the unresolved
        templates plus a redacted ``vars`` snapshot when available.
        """
        if self._resolver is None:
            if env_profile is not None:
                # A named profile we cannot load must not be silently ignored.
                return ResolveError(ERROR_ENV_PROFILE_NOT_FOUND, env_profile=env_profile)
            return None
        try:
            if self._env_source is not None:
                env = self._env_source.load(env_profile)
            elif env_profile is not None:
                raise ResolveError(ERROR_ENV_PROFILE_NOT_FOUND, env_profile=env_profile)
            else:
                env = {}
            raw_flow = ctx.payload.get(VARS_PAYLOAD_KEY) or {}
            flow = raw_flow if isinstance(raw_flow, dict) else {}
            effective = self._resolver.effective_vars(env=env, flow=flow)
        except ResolveError as err:
            return err
        snapshot = snapshot_vars(effective)
        ctx.metadata[VARS_METADATA_KEY] = snapshot
        fields = station_input_fields(ctx.payload)
        try:
            resolved = self._resolver.resolve_fields(fields, effective)
        except ResolveError as err:
            ctx.payload = {**ctx.payload, VARS_PAYLOAD_KEY: snapshot}
            return err
        ctx.payload = {**ctx.payload, **resolved, VARS_PAYLOAD_KEY: snapshot}
        return None

    def _remember_idempotency(self, key: Optional[str], traveler_id: str) -> None:
        if key:
            self._idempotency.put(key, traveler_id)

    def _persist(self, traveler: DigitalTraveler) -> None:
        self._store[traveler.traveler_id] = traveler
        if self._checkpointer is not None:
            traveler.checkpoint_ref = self._checkpointer.save(
                traveler.traveler_id, traveler
            )

    def _load_traveler(self, traveler_id: str) -> Optional[DigitalTraveler]:
        if traveler_id in self._store:
            return self._store[traveler_id]
        if self._checkpointer is not None:
            return self._checkpointer.load(traveler_id)
        return None

    def _resolve_max_rework(
        self,
        requested: Optional[int],
        definition: Optional[WorkflowDefinition] = None,
    ) -> int:
        """Honor explicit max_rework including 0; else workflow policy; else default.

        ``max_rework or DEFAULT`` treated 0 as missing (DES-0007 A-1). Use ``is None``.
        """
        if requested is not None:
            return requested
        if definition is not None and definition.max_rework is not None:
            return definition.max_rework
        return DEFAULT_MAX_REWORK

    def _deny_reason_from(self, traveler: DigitalTraveler) -> str:
        for ev in reversed(traveler.routing_history):
            if ev.decision == RoutingDecision.DENY:
                return ev.notes
        return ""


    def _inc(self, name: str, *, labels: Optional[dict[str, str]] = None) -> None:
        self._metrics.increment(name, labels=labels)

    def _observe(
        self, name: str, value: float, *, labels: Optional[dict[str, str]] = None
    ) -> None:
        self._metrics.observe(name, value, labels=labels)

    def _set_gauge(
        self, name: str, value: float, *, labels: Optional[dict[str, str]] = None
    ) -> None:
        self._metrics.set_gauge(name, value, labels=labels)

    def _correlation_of(self, traveler: DigitalTraveler) -> str:
        raw = traveler.payload.get(CORRELATION_PAYLOAD_KEY)
        if isinstance(raw, str) and raw:
            return raw
        return traveler.traveler_id

    def _apply_correlation(
        self,
        traveler: DigitalTraveler,
        inbound: Optional[str],
        *,
        already_rejected: bool = False,
    ) -> tuple[str, bool]:
        effective, rejected = resolve_correlation_id(inbound, traveler.traveler_id)
        if already_rejected:
            rejected = True
            effective = traveler.traveler_id
        traveler.payload = {**traveler.payload, CORRELATION_PAYLOAD_KEY: effective}
        return effective, rejected

    def _record_journey(
        self,
        traveler: DigitalTraveler,
        *,
        kind: str,
        station: str,
        decision: str,
        seq: int,
        note: Optional[str] = None,
    ) -> None:
        event = JourneyEvent(
            correlation_id=self._correlation_of(traveler),
            traveler_id=traveler.traveler_id,
            workflow_id=traveler.workflow_id,
            seq=seq,
            at=self._clock.now(),
            station=station,
            decision=decision,
            kind=kind,  # type: ignore[arg-type]
            note=note,
        )
        self._journey.record(event)

    def _refresh_inflight_gauges(self, workflow_id: str) -> None:
        now = self._clock.now()
        self._set_gauge(
            METRIC_TRAVELERS_INFLIGHT,
            float(self._inflight.count(workflow_id)),
            labels={"workflow_id": workflow_id},
        )
        self._set_gauge(
            METRIC_OLDEST_INFLIGHT_AGE,
            float(self._inflight.oldest_age_seconds(now, workflow_id)),
            labels={"workflow_id": workflow_id},
        )

    def _inflight_start(self, traveler: DigitalTraveler) -> None:
        self._inflight.start(
            traveler.traveler_id, traveler.workflow_id, self._clock.now()
        )
        self._refresh_inflight_gauges(traveler.workflow_id)

    def _inflight_end(self, traveler: DigitalTraveler) -> None:
        self._inflight.end(traveler.traveler_id)
        self._refresh_inflight_gauges(traveler.workflow_id)

    def _emit_station_durations(self, traveler: DigitalTraveler) -> None:
        wf = traveler.workflow_id
        for station, seconds in station_durations(traveler):
            self._observe(
                METRIC_STATION_DURATION,
                seconds,
                labels={"workflow_id": wf, "station": station},
            )

    def _emit_run_duration(self, started_at, ended_at, workflow_id: str) -> None:
        seconds = (ended_at - started_at).total_seconds()
        if seconds < 0:
            seconds = 0.0
        self._observe(
            METRIC_RUN_DURATION,
            float(seconds),
            labels={"workflow_id": workflow_id},
        )

    def _emit_station_journey_events(
        self,
        traveler: DigitalTraveler,
        *,
        from_seq: int = 0,
        rejected_note: Optional[str] = None,
    ) -> None:
        for event in traveler.routing_history:
            if event.seq <= from_seq:
                continue
            if event.node_id == "gateway":
                continue
            self._record_journey(
                traveler,
                kind="station",
                station=event.node_id,
                decision=event.decision.value,
                seq=event.seq,
                note=rejected_note,
            )

    def _result(
        self,
        traveler: DigitalTraveler,
        *,
        denied: bool,
        reason: str = "",
        rejected: bool = False,
    ) -> RunResult:
        return RunResult(
            traveler=traveler,
            denied=denied,
            reason=reason,
            correlation_id=self._correlation_of(traveler),
            correlation_id_rejected=rejected,
        )

    def _emit_gate_denial(self, workflow_id: str) -> None:
        self._inc(METRIC_GATE_DENIALS, labels={"workflow_id": workflow_id})
        self._inc(
            METRIC_RUNS_TERMINAL,
            labels={"workflow_id": workflow_id, "status": TravelerStatus.DENIED.value},
        )

    def _emit_accepted(self, workflow_id: str) -> None:
        self._inc(METRIC_RUNS_ACCEPTED, labels={"workflow_id": workflow_id})

    def _emit_run_outcomes(self, traveler: DigitalTraveler) -> None:
        """Emit quality/rework/terminal facts from a completed traveler."""
        wf = traveler.workflow_id
        fail_n = sum(
            1 for r in traveler.quality_reports if r.result == QualityResult.FAIL
        )
        for _ in range(fail_n):
            self._inc(METRIC_QUALITY_FAIL, labels={"workflow_id": wf})
        rework_n = sum(
            1 for e in traveler.routing_history if e.decision == RoutingDecision.REWORK
        )
        for _ in range(rework_n):
            self._inc(METRIC_REWORK, labels={"workflow_id": wf})
        if traveler.status in _TERMINAL_STATUSES:
            self._inc(
                METRIC_RUNS_TERMINAL,
                labels={"workflow_id": wf, "status": traveler.status.value},
            )

    def run(
        self,
        *,
        workflow_id: str,
        sdd_id: Optional[str],
        payload: Optional[dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        max_rework: Optional[int] = None,
        env_profile: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> RunResult:
        ctx = RequestContext(
            workflow_id=workflow_id,
            sdd_id=sdd_id,
            payload=payload or {},
            idempotency_key=idempotency_key,
            max_rework=max_rework,
            inbound_correlation_id=correlation_id,
        )
        ctx = run_chain(ctx, self._interceptors)
        inbound = ctx.inbound_correlation_id
        already_rejected = bool(ctx.metadata.get("correlation_id_rejected"))

        # Idempotent replay: return the same traveler / prior result (incl. denial).
        if ctx.replay_traveler_id:
            prior = self._load_traveler(ctx.replay_traveler_id)
            if prior is not None:
                denied = prior.status == TravelerStatus.DENIED
                reason = self._deny_reason_from(prior) if denied else ""
                return self._result(prior, denied=denied, reason=reason)
            # Orphaned key (store hit, traveler missing): reclaim key and continue.
            if idempotency_key:
                self._idempotency.delete(idempotency_key)
            ctx.replay_traveler_id = None
            ctx.metadata.pop("idempotent_replay", None)

        now = self._clock.now()
        traveler_id = self._ids.new_id("trv_")

        if ctx.denied:
            traveler = DigitalTraveler(
                traveler_id=traveler_id,
                workflow_id=workflow_id,
                sdd_id=sdd_id or "",
                status=TravelerStatus.DENIED,
                payload=ctx.payload,
                idempotency_key=idempotency_key,
                max_rework=self._resolve_max_rework(max_rework),
                created_at=now,
                updated_at=now,
            )
            _, rejected = self._apply_correlation(
                traveler, inbound, already_rejected=already_rejected
            )
            traveler.append_routing(
                node_id="gateway",
                decision=RoutingDecision.DENY,
                notes=ctx.denial_reason,
                at=now,
            )
            self._persist(traveler)
            self._remember_idempotency(idempotency_key, traveler.traveler_id)
            if ctx.metadata.get("gate_denied"):
                self._emit_gate_denial(workflow_id)
            else:
                # Quota / other interceptor denials: terminal only, not gate_denials.
                self._inc(
                    METRIC_RUNS_TERMINAL,
                    labels={
                        "workflow_id": workflow_id,
                        "status": TravelerStatus.DENIED.value,
                    },
                )
            note = CORRELATION_REJECTED_NOTE if rejected else None
            self._record_journey(
                traveler,
                kind="denied",
                station="gateway",
                decision=RoutingDecision.DENY.value,
                seq=1,
                note=note,
            )
            return self._result(
                traveler, denied=True, reason=ctx.denial_reason, rejected=rejected
            )

        if not self._registry.has(workflow_id):
            traveler = DigitalTraveler(
                traveler_id=traveler_id,
                workflow_id=workflow_id,
                sdd_id=sdd_id or "",
                status=TravelerStatus.DENIED,
                payload=ctx.payload,
                idempotency_key=idempotency_key,
                max_rework=self._resolve_max_rework(max_rework),
                created_at=now,
                updated_at=now,
            )
            _, rejected = self._apply_correlation(
                traveler, inbound, already_rejected=already_rejected
            )
            reason = f"unknown workflow_id={workflow_id}"
            traveler.append_routing(
                node_id="gateway",
                decision=RoutingDecision.DENY,
                notes=reason,
                at=now,
            )
            self._persist(traveler)
            self._remember_idempotency(idempotency_key, traveler.traveler_id)
            self._inc(
                METRIC_RUNS_TERMINAL,
                labels={
                    "workflow_id": workflow_id,
                    "status": TravelerStatus.DENIED.value,
                },
            )
            note = CORRELATION_REJECTED_NOTE if rejected else None
            self._record_journey(
                traveler,
                kind="denied",
                station="gateway",
                decision=RoutingDecision.DENY.value,
                seq=1,
                note=note,
            )
            return self._result(traveler, denied=True, reason=reason, rejected=rejected)

        definition = self._registry.get(workflow_id)
        assert definition is not None

        # DES-0014-J: bind declared run inputs into flow vars before DES-0008 merge.
        if definition.run_inputs:
            try:
                ctx.payload = bind_run_inputs(ctx.payload, definition.run_inputs)
            except RunInputError as run_input_error:
                reason = f"run input bind failed: {run_input_error}"
                traveler = DigitalTraveler(
                    traveler_id=traveler_id,
                    workflow_id=workflow_id,
                    sdd_id=sdd_id or "",
                    status=TravelerStatus.DENIED,
                    payload={
                        **ctx.payload,
                        RUN_INPUT_ERROR_KEY: run_input_error.to_dict(),
                    },
                    idempotency_key=idempotency_key,
                    max_rework=self._resolve_max_rework(max_rework),
                    created_at=now,
                    updated_at=now,
                )
                _, rejected = self._apply_correlation(
                    traveler, inbound, already_rejected=already_rejected
                )
                traveler.append_routing(
                    node_id="gateway",
                    decision=RoutingDecision.DENY,
                    notes=reason,
                    at=now,
                )
                self._persist(traveler)
                self._remember_idempotency(idempotency_key, traveler.traveler_id)
                self._inc(
                    METRIC_RUNS_TERMINAL,
                    labels={
                        "workflow_id": workflow_id,
                        "status": TravelerStatus.DENIED.value,
                    },
                )
                note = CORRELATION_REJECTED_NOTE if rejected else None
                self._record_journey(
                    traveler,
                    kind="denied",
                    station="gateway",
                    decision=RoutingDecision.DENY.value,
                    seq=1,
                    note=note,
                )
                return self._result(
                    traveler, denied=True, reason=reason, rejected=rejected
                )

        # DES-0008: resolve `{{var}}` station inputs; undefined → fail closed
        # before any node runs. Not a gate denial (no gate_denials metric).
        resolve_error = self._resolve_vars(ctx, env_profile)
        if resolve_error is not None:
            reason = f"variable resolve failed: {resolve_error}"
            traveler = DigitalTraveler(
                traveler_id=traveler_id,
                workflow_id=workflow_id,
                sdd_id=sdd_id or "",
                status=TravelerStatus.DENIED,
                payload={
                    **ctx.payload,
                    RESOLVE_ERROR_PAYLOAD_KEY: resolve_error.to_dict(),
                },
                idempotency_key=idempotency_key,
                max_rework=self._resolve_max_rework(max_rework),
                created_at=now,
                updated_at=now,
            )
            _, rejected = self._apply_correlation(
                traveler, inbound, already_rejected=already_rejected
            )
            traveler.append_routing(
                node_id="gateway",
                decision=RoutingDecision.DENY,
                notes=reason,
                at=now,
            )
            self._persist(traveler)
            self._remember_idempotency(idempotency_key, traveler.traveler_id)
            self._inc(
                METRIC_RUNS_TERMINAL,
                labels={
                    "workflow_id": workflow_id,
                    "status": TravelerStatus.DENIED.value,
                },
            )
            note = CORRELATION_REJECTED_NOTE if rejected else None
            self._record_journey(
                traveler,
                kind="denied",
                station="gateway",
                decision=RoutingDecision.DENY.value,
                seq=1,
                note=note,
            )
            return self._result(traveler, denied=True, reason=reason, rejected=rejected)

        traveler = DigitalTraveler(
            traveler_id=traveler_id,
            workflow_id=workflow_id,
            sdd_id=sdd_id or "",
            status=TravelerStatus.ACCEPTED,
            payload=ctx.payload,
            idempotency_key=idempotency_key,
            max_rework=self._resolve_max_rework(max_rework, definition),
            created_at=now,
            updated_at=now,
        )
        _, rejected = self._apply_correlation(
            traveler, inbound, already_rejected=already_rejected
        )
        # Carry interceptor timeout deadline into traveler metadata via payload note.
        if "deadline" in ctx.metadata:
            traveler.payload = {
                **traveler.payload,
                "_deadline": ctx.metadata["deadline"],
                "_timeout_seconds": ctx.metadata.get("timeout_seconds"),
            }
        traveler.append_routing(
            node_id="gateway",
            decision=RoutingDecision.ACCEPT,
            notes="run accepted",
            at=now,
        )
        self._emit_accepted(workflow_id)
        note = CORRELATION_REJECTED_NOTE if rejected else None
        self._record_journey(
            traveler,
            kind="accepted",
            station="gateway",
            decision=RoutingDecision.ACCEPT.value,
            seq=1,
            note=note,
        )
        self._inflight_start(traveler)
        started_at = now
        accepted_seq = len(traveler.routing_history)

        try:
            traveler = self._runner.run(
                definition,
                traveler,
                checkpointer=self._checkpointer,
            )
        except Exception:
            # Exceptions escaping GraphRunner are kind=runner (TEST-OOB-03).
            self._inc(
                METRIC_RUN_ERRORS,
                labels={"workflow_id": workflow_id, "kind": "runner"},
            )
            self._inflight_end(traveler)
            raise

        try:
            self._persist(traveler)
        except Exception:
            self._inc(
                METRIC_RUN_ERRORS,
                labels={"workflow_id": workflow_id, "kind": "checkpointer"},
            )
            self._inflight_end(traveler)
            raise

        self._remember_idempotency(idempotency_key, traveler.traveler_id)
        self._emit_run_outcomes(traveler)
        self._emit_station_durations(traveler)
        self._emit_run_duration(started_at, self._clock.now(), workflow_id)
        self._emit_station_journey_events(
            traveler, from_seq=accepted_seq, rejected_note=note
        )
        if traveler.status in _TERMINAL_STATUSES:
            self._record_journey(
                traveler,
                kind="terminal",
                station=traveler.routing_history[-1].node_id
                if traveler.routing_history
                else "gateway",
                decision=traveler.status.value,
                seq=len(traveler.routing_history),
            )
            self._inflight_end(traveler)
        return self._result(traveler, denied=False, rejected=rejected)

    def status(self, traveler_id: str) -> Optional[DigitalTraveler]:
        return self._load_traveler(traveler_id)

    def resume(self, traveler_id: str) -> Optional[RunResult]:
        """Resume a prior run from checkpointer / in-process store.

        First-slice semantics (DES-0002 / DES-0004 / DES-0009-H):
        - Missing traveler → None (adapter maps to HTTP 404).
        - Terminal travelers (shipped / escalated / denied) → return as-is
          (idempotent resume after process restart).
        - Non-terminal → re-invoke GraphRunner with the loaded traveler and
          persist the result.
        - Does **not** re-run VariableResolverPort; uses the checkpointed
          traveler payload (Q-RUN-2).
        """
        traveler = self._load_traveler(traveler_id)
        if traveler is None:
            return None

        if traveler.status in _TERMINAL_STATUSES:
            denied = traveler.status == TravelerStatus.DENIED
            reason = self._deny_reason_from(traveler) if denied else ""
            return self._result(traveler, denied=denied, reason=reason)

        if not self._registry.has(traveler.workflow_id):
            reason = f"unknown workflow_id={traveler.workflow_id}"
            now = self._clock.now()
            traveler.append_routing(
                node_id="gateway",
                decision=RoutingDecision.DENY,
                notes=reason,
                at=now,
            )
            traveler.status = TravelerStatus.DENIED
            traveler.updated_at = now
            self._persist(traveler)
            self._inflight_end(traveler)
            self._record_journey(
                traveler,
                kind="denied",
                station="gateway",
                decision=RoutingDecision.DENY.value,
                seq=len(traveler.routing_history),
            )
            return self._result(traveler, denied=True, reason=reason)

        definition = self._registry.get(traveler.workflow_id)
        assert definition is not None
        prior_seq = len(traveler.routing_history)
        self._record_journey(
            traveler,
            kind="resumed",
            station="gateway",
            decision="resume",
            seq=prior_seq,
        )
        self._inflight_start(traveler)
        started_at = self._clock.now()
        try:
            traveler = self._runner.run(
                definition,
                traveler,
                checkpointer=self._checkpointer,
            )
        except Exception:
            self._inc(
                METRIC_RUN_ERRORS,
                labels={"workflow_id": traveler.workflow_id, "kind": "runner"},
            )
            self._inflight_end(traveler)
            raise
        try:
            self._persist(traveler)
        except Exception:
            self._inc(
                METRIC_RUN_ERRORS,
                labels={"workflow_id": traveler.workflow_id, "kind": "checkpointer"},
            )
            self._inflight_end(traveler)
            raise
        self._emit_run_outcomes(traveler)
        self._emit_station_durations(traveler)
        self._emit_run_duration(started_at, self._clock.now(), traveler.workflow_id)
        self._emit_station_journey_events(traveler, from_seq=prior_seq)
        if traveler.status in _TERMINAL_STATUSES:
            self._record_journey(
                traveler,
                kind="terminal",
                station=traveler.routing_history[-1].node_id
                if traveler.routing_history
                else "gateway",
                decision=traveler.status.value,
                seq=len(traveler.routing_history),
            )
            self._inflight_end(traveler)
        denied = traveler.status == TravelerStatus.DENIED
        reason = self._deny_reason_from(traveler) if denied else ""
        return self._result(traveler, denied=denied, reason=reason)
