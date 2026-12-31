"""Optional manual live smoke for DES-0013 providers (Q-PRV-2).

Never imported by CI. Requires explicit env flags:
``HEXTORY_GHA_SMOKE=1`` or ``HEXTORY_HTTP_JOB_SMOKE=1``.
"""

from __future__ import annotations

import os
import sys


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    target = args[0] if args else ""
    if target == "github":
        if os.environ.get("HEXTORY_GHA_SMOKE") != "1":
            print("skip: set HEXTORY_GHA_SMOKE=1 for manual GitHub Actions smoke")
            return 0
        print("manual GitHub Actions smoke is operator-run; no CI wiring")
        return 0
    if target == "http":
        if os.environ.get("HEXTORY_HTTP_JOB_SMOKE") != "1":
            print("skip: set HEXTORY_HTTP_JOB_SMOKE=1 for manual HTTP job smoke")
            return 0
        print("manual HTTP job smoke is operator-run; no CI wiring")
        return 0
    print("usage: python -m adapters.external_jobs.live_smoke [github|http]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
