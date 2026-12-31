"""FastAPI application — on-prem HTTP bind (DES-0004-E / DES-0010).

Routes:
  POST /runs
  GET  /runs/{id}
  GET  /runs/{id}/journey
  POST /runs/{id}/resume
  GET  /health   (optional; no JWT)
  GET  /metrics  (Prometheus scrape; no JWT — DES-0006)
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from adapters.onprem.auth import AuthPrincipal, require_jwt
from adapters.onprem.journey import InflightCollector, JsonLogJourneySink
from adapters.onprem.prometheus_metrics import PrometheusMetrics
from adapters.onprem.wiring import build_gateway
from adapters.traveler_summary import traveler_summary
from src.domain.journey import build_journey_timeline, journey_timeline_json
from src.gateway.request_gateway import RequestGateway, RunResult
from src.ports.clock import Clock
from src.ports.journey import FanoutJourney, JourneyPort
from src.ports.metrics import MetricsPort


class RunRequestBody(BaseModel):
    sdd_id: Optional[str] = None
    workflow_id: str = "starter_factory"
    payload: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: Optional[str] = None
    env_profile: Optional[str] = None


def _result_response(result: RunResult) -> dict[str, Any]:
    body = traveler_summary(result.traveler, denied=result.denied, reason=result.reason)
    return body


def _correlation_headers(result: RunResult) -> dict[str, str]:
    cid = result.correlation_id or result.traveler.payload.get("_correlation_id")
    if isinstance(cid, str) and cid:
        return {"X-Correlation-Id": cid}
    return {"X-Correlation-Id": result.traveler.traveler_id}


def get_gateway(request: Request) -> RequestGateway:
    gateway = getattr(request.app.state, "gateway", None)
    if gateway is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="gateway not configured",
        )
    return gateway


def create_app(
    *,
    gateway: Optional[RequestGateway] = None,
    use_memory: bool = False,
    metrics: Optional[MetricsPort] = None,
    journey: Optional[JourneyPort] = None,
    clock: Optional[Clock] = None,
) -> FastAPI:
    """Application factory.

    Pass an explicit ``gateway`` for tests. Otherwise wire from env
    (Postgres when ``HEXTORY_DATABASE_URL`` is set; memory otherwise).
    When ``metrics`` is omitted, a process-local PrometheusMetrics is created
    and injected into the gateway (unless a gateway is passed without metrics).
    """
    app = FastAPI(title="Hextory on-prem", version="0.1.0")
    prom: Optional[PrometheusMetrics] = None
    if metrics is None:
        prom = PrometheusMetrics()
        metrics = prom
    elif isinstance(metrics, PrometheusMetrics):
        prom = metrics

    collector = InflightCollector(clock=clock)
    if prom is not None:
        prom.registry.register(collector)

    if journey is None:
        journey = FanoutJourney(collector, JsonLogJourneySink())
    elif collector not in getattr(journey, "_sinks", ()):
        journey = FanoutJourney(journey, collector, JsonLogJourneySink())

    if gateway is None:
        gateway, _ = build_gateway(
            use_memory=use_memory,
            metrics=metrics,
            journey=journey,
            inflight=collector.tracker,
        )
    app.state.gateway = gateway
    app.state.metrics = metrics
    app.state.prometheus_metrics = prom
    app.state.inflight_collector = collector
    app.state.journey = journey

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics_endpoint() -> Response:
        """Prometheus text exposition (DES-0006 AC-05). No JWT."""
        exporter = getattr(app.state, "prometheus_metrics", None)
        if exporter is None:
            # Fallback: empty registry body if a non-Prometheus sink was injected.
            return Response(
                content=b"# no prometheus registry configured\n",
                media_type="text/plain; version=0.0.4; charset=utf-8",
            )
        body, content_type = exporter.exposition()
        return Response(content=body, media_type=content_type)

    @app.post("/runs")
    def create_run(
        body: RunRequestBody,
        request: Request,
        gateway: RequestGateway = Depends(get_gateway),
        _principal: AuthPrincipal = Depends(require_jwt),
    ) -> Response:
        inbound = request.headers.get("X-Correlation-Id")
        result = gateway.run(
            workflow_id=body.workflow_id,
            sdd_id=body.sdd_id,
            payload=body.payload,
            idempotency_key=body.idempotency_key,
            correlation_id=inbound,
            env_profile=body.env_profile,
        )
        # Gatekeeper denials are structured 403 (not 401 — that is JWT only).
        response = _result_response(result)
        headers = _correlation_headers(result)
        if result.denied:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content=response,
                headers=headers,
            )
        return JSONResponse(status_code=status.HTTP_200_OK, content=response, headers=headers)

    @app.get("/runs/{traveler_id}/journey")
    def get_journey(
        traveler_id: str,
        gateway: RequestGateway = Depends(get_gateway),
        _principal: AuthPrincipal = Depends(require_jwt),
    ) -> dict[str, Any]:
        traveler = gateway.status(traveler_id)
        if traveler is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"traveler not found: {traveler_id}",
            )
        timeline = build_journey_timeline(traveler)
        return journey_timeline_json(timeline)

    @app.get("/runs/{traveler_id}")
    def get_run(
        traveler_id: str,
        gateway: RequestGateway = Depends(get_gateway),
        _principal: AuthPrincipal = Depends(require_jwt),
    ) -> dict[str, Any]:
        traveler = gateway.status(traveler_id)
        if traveler is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"traveler not found: {traveler_id}",
            )
        denied = traveler.status.value == "denied"
        return traveler_summary(traveler, denied=denied)

    @app.post("/runs/{traveler_id}/resume")
    def resume_run(
        traveler_id: str,
        gateway: RequestGateway = Depends(get_gateway),
        _principal: AuthPrincipal = Depends(require_jwt),
    ) -> Response:
        result = gateway.resume(traveler_id)
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"traveler not found: {traveler_id}",
            )
        response = _result_response(result)
        headers = _correlation_headers(result)
        if result.denied:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content=response,
                headers=headers,
            )
        return JSONResponse(status_code=status.HTTP_200_OK, content=response, headers=headers)

    return app


# Uvicorn / ``python -m adapters.onprem`` target.
# Without HEXTORY_DATABASE_URL this uses MemoryCheckpointer (tests / local smoke).
app = create_app()
