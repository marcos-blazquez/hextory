"""AWS JSON-line journey sink (DES-0010). CloudWatch Logs ingest stdout."""

from __future__ import annotations

import json
import sys
from typing import IO, Optional

from src.ports.journey import JourneyEvent


class JsonJourneyLog:
    """Write one journey event JSON object per line."""

    def __init__(self, stream: Optional[IO[str]] = None) -> None:
        self._stream = stream or sys.stdout

    def record(self, event: JourneyEvent) -> None:
        self._stream.write(json.dumps(event.to_json_dict(), sort_keys=True) + "\n")
        self._stream.flush()
