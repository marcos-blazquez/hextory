"""API Gateway HTTP API response helpers + traveler JSON (DES-0005 parity)."""

from __future__ import annotations

import json
from typing import Any, Optional

from adapters.traveler_summary import traveler_summary
from src.gateway.request_gateway import RunResult


def result_body(result: RunResult) -> dict[str, Any]:
    return traveler_summary(result.traveler, denied=result.denied, reason=result.reason)


def api_response(
    status_code: int,
    body: Any,
    *,
    headers: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """API Gateway HTTP API (payload format 2.0) response shape."""
    hdrs = {"content-type": "application/json"}
    if headers:
        hdrs.update(headers)
    if isinstance(body, (dict, list)):
        payload = json.dumps(body)
    else:
        payload = str(body)
    return {
        "statusCode": status_code,
        "headers": hdrs,
        "body": payload,
    }
