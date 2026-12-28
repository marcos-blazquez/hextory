"""CloudWatch Embedded Metric Format MetricsPort (DES-0010-I).

Emits one EMF JSON object per fact on stdout. No boto3 / network call.
Namespace is ``Hextory``. Labels are sanitized; traveler / correlation ids
never become dimensions.
"""

from __future__ import annotations

import json
import sys
import time
from typing import IO, Mapping, Optional

from src.ports.metrics import sanitize_labels

EMF_NAMESPACE = "Hextory"


class EmfMetrics:
    """MetricsPort that prints EMF documents to a text stream (stdout default)."""

    def __init__(
        self,
        *,
        stream: Optional[IO[str]] = None,
        namespace: str = EMF_NAMESPACE,
    ) -> None:
        self._stream = stream or sys.stdout
        self._namespace = namespace
        # Histogram samples keyed by (name, labels) so a flush can emit arrays.
        self._histogram_values: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = {}

    def increment(
        self,
        name: str,
        *,
        value: float = 1.0,
        labels: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._emit(name, float(value), labels=labels, unit="Count")

    def observe(
        self,
        name: str,
        value: float,
        *,
        labels: Optional[Mapping[str, str]] = None,
    ) -> None:
        clean = sanitize_labels(labels)
        key = (name, tuple(sorted(clean.items())))
        bucket = self._histogram_values.setdefault(key, [])
        bucket.append(float(value))
        self._emit(name, list(bucket), labels=labels, unit="Seconds")

    def set_gauge(
        self,
        name: str,
        value: float,
        *,
        labels: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._emit(name, float(value), labels=labels, unit="None")

    def _emit(
        self,
        name: str,
        value: float | list[float],
        *,
        labels: Optional[Mapping[str, str]],
        unit: str,
    ) -> None:
        clean = sanitize_labels(labels)
        dimensions = [sorted(clean.keys())] if clean else [[]]
        doc: dict = {
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": self._namespace,
                        "Dimensions": dimensions,
                        "Metrics": [{"Name": name, "Unit": unit}],
                    }
                ],
            },
            name: value,
        }
        doc.update(clean)
        self._stream.write(json.dumps(doc, sort_keys=True) + "\n")
        self._stream.flush()
