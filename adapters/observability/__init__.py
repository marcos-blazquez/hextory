"""Adapter-only observability exporters (stdlib OTLP/HTTP traces).

Core ``src/`` never imports this package. Exporters reuse domain trajectory
redaction and stay off the business-run path unless an operator opts in.
"""

from adapters.observability.otlp_exporter import (
    OtlpExportError,
    export_trajectory,
    safe_export_trajectory,
    trajectory_to_otlp_request,
)

__all__ = [
    "OtlpExportError",
    "export_trajectory",
    "safe_export_trajectory",
    "trajectory_to_otlp_request",
]
