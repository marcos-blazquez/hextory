"""Local CLI journey JSONL dump (DES-0010).

Written next to the metrics dump when ``--metrics-dump`` / ``--metrics-file``
is set, or to an explicit ``--journey-file`` path.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional, TextIO, Union

from src.ports.journey import InMemoryJourney, JourneyPort


def dump_journey(
    journey: JourneyPort,
    *,
    dest: Optional[Union[str, Path]] = None,
    stream: Optional[TextIO] = None,
) -> str:
    if hasattr(journey, "dump_jsonl"):
        text = journey.dump_jsonl()  # type: ignore[attr-defined]
    elif isinstance(journey, InMemoryJourney):
        text = journey.dump_jsonl()
    else:
        text = ""

    if dest is not None:
        path = Path(dest)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    else:
        out = stream or sys.stdout
        if text:
            out.write(text if text.endswith("\n") else text + "\n")
            out.flush()
    return text
