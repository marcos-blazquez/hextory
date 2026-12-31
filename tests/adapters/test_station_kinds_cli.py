"""TEST-SKC-07 — CLI catalog export."""

from __future__ import annotations

import json
from io import StringIO
from unittest.mock import patch

from adapters.local.cli import main
from src.domain.station_kind import export_station_kind_catalog


def test_skc_07_cli_station_kinds_json_prints_seed_catalog():
    """
    TEST-SKC-07 / AC-SKC-07 / DES-0012-P
    Given the local CLI
    When hextory station-kinds --format json runs
    Then stdout is the seed catalog JSON and exit code is 0
    """
    buf = StringIO()
    with patch("sys.stdout", buf):
        code = main(["station-kinds", "--format", "json"])
    assert code == 0
    printed = json.loads(buf.getvalue())
    assert printed == export_station_kind_catalog()
    assert printed["schema"] == "hextory.station_kind@0.1"
