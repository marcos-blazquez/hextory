"""Prometheus MetricsPort exporter for on-prem (DES-0006-C / DES-0010).

``prometheus_client`` is imported only here — never under ``src/``.
"""

from __future__ import annotations

from typing import Mapping, Optional

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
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
    sanitize_labels,
)

_HISTOGRAM_NAMES = frozenset({METRIC_RUN_DURATION, METRIC_STATION_DURATION})
# In-flight gauges are scrape-time values from InflightCollector (clock-aware).
_COLLECTOR_GAUGES = frozenset({METRIC_TRAVELERS_INFLIGHT, METRIC_OLDEST_INFLIGHT_AGE})


class PrometheusMetrics:
    """Adapter MetricsPort backed by a private CollectorRegistry."""

    def __init__(self, registry: Optional[CollectorRegistry] = None) -> None:
        self.registry = registry or CollectorRegistry()
        self._counters: dict[str, Counter] = {}
        self._gauges: dict[str, Gauge] = {}
        self._histograms: dict[str, Histogram] = {}
        self._labelnames: dict[str, tuple[str, ...]] = {}
        # Pre-register frozen series so /metrics exposes them even at zero.
        self._register_counter(
            METRIC_GATE_DENIALS,
            "Gatekeeper denials (not auth 401)",
            ("workflow_id",),
        )
        self._register_counter(
            METRIC_RUNS_ACCEPTED,
            "Runs accepted by gateway after Gatekeeper allow",
            ("workflow_id",),
        )
        self._register_counter(
            METRIC_RUNS_TERMINAL,
            "Runs that reached a terminal status",
            ("workflow_id", "status"),
        )
        self._register_counter(
            METRIC_QUALITY_FAIL,
            "Quality FAIL evaluations",
            ("workflow_id",),
        )
        self._register_counter(
            METRIC_REWORK,
            "Rework routes scheduled after Quality FAIL",
            ("workflow_id",),
        )
        self._register_counter(
            METRIC_RUN_ERRORS,
            "Run-path exceptions by kind",
            ("workflow_id", "kind"),
        )
        self._register_histogram(
            METRIC_RUN_DURATION,
            "Accepted run duration in seconds",
            ("workflow_id",),
        )
        self._register_histogram(
            METRIC_STATION_DURATION,
            "Station duration in seconds",
            ("workflow_id", "station"),
        )
        # In-flight gauges are registered by InflightCollector on the same registry.

    def _register_counter(
        self, name: str, documentation: str, labelnames: tuple[str, ...]
    ) -> Counter:
        if name not in self._counters:
            self._counters[name] = Counter(
                name,
                documentation,
                labelnames=labelnames,
                registry=self.registry,
            )
            self._labelnames[name] = labelnames
        return self._counters[name]

    def _register_gauge(
        self, name: str, documentation: str, labelnames: tuple[str, ...]
    ) -> Gauge:
        if name not in self._gauges:
            self._gauges[name] = Gauge(
                name,
                documentation,
                labelnames=labelnames,
                registry=self.registry,
            )
            self._labelnames[name] = labelnames
        return self._gauges[name]

    def _register_histogram(
        self, name: str, documentation: str, labelnames: tuple[str, ...]
    ) -> Histogram:
        if name not in self._histograms:
            self._histograms[name] = Histogram(
                name,
                documentation,
                labelnames=labelnames,
                registry=self.registry,
            )
            self._labelnames[name] = labelnames
        return self._histograms[name]

    def _label_values(
        self, name: str, clean: Mapping[str, str]
    ) -> Optional[dict[str, str]]:
        labelnames = self._labelnames.get(name, ())
        if not labelnames:
            return None
        return {ln: clean.get(ln, "") for ln in labelnames}

    def increment(
        self,
        name: str,
        *,
        value: float = 1.0,
        labels: Optional[Mapping[str, str]] = None,
    ) -> None:
        clean = sanitize_labels(labels)
        if name in _HISTOGRAM_NAMES:
            self.observe(name, value, labels=labels)
            return
        if name in _COLLECTOR_GAUGES:
            return
        if name not in self._counters:
            labelnames = tuple(sorted(clean.keys()))
            self._register_counter(name, f"Hextory metric {name}", labelnames)
        counter = self._counters[name]
        labeled = self._label_values(name, clean)
        if labeled is not None:
            counter.labels(**labeled).inc(value)
        else:
            counter.inc(value)

    def observe(
        self,
        name: str,
        value: float,
        *,
        labels: Optional[Mapping[str, str]] = None,
    ) -> None:
        clean = sanitize_labels(labels)
        if name not in self._histograms:
            labelnames = tuple(sorted(clean.keys()))
            self._register_histogram(name, f"Hextory histogram {name}", labelnames)
        hist = self._histograms[name]
        labeled = self._label_values(name, clean)
        if labeled is not None:
            hist.labels(**labeled).observe(value)
        else:
            hist.observe(value)

    def set_gauge(
        self,
        name: str,
        value: float,
        *,
        labels: Optional[Mapping[str, str]] = None,
    ) -> None:
        if name in _COLLECTOR_GAUGES:
            return
        clean = sanitize_labels(labels)
        if name not in self._gauges:
            labelnames = tuple(sorted(clean.keys()))
            self._register_gauge(name, f"Hextory gauge {name}", labelnames)
        gauge = self._gauges[name]
        labeled = self._label_values(name, clean)
        if labeled is not None:
            gauge.labels(**labeled).set(value)
        else:
            gauge.set(value)

    def exposition(self) -> tuple[bytes, str]:
        """Return (body, content_type) for GET /metrics."""
        return generate_latest(self.registry), CONTENT_TYPE_LATEST
