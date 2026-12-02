"""Run an offline register audit using private local configuration."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from addon.src.register_audit_runtime import run_audit as run
from addon.src.register_audit_runtime import tariff_calendar as tariff_calendar


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument(
        "--details", action="store_true", help="Print private period data locally"
    )
    args = parser.parse_args(argv)
    try:
        report = run(args.config)
        summary = {
            "status": report["status"],
            "snapshot_count": report["snapshot_count"],
            "period_status_counts": dict(
                Counter(row["status"] for row in report["periods"])
            ),
        }
        print(json.dumps(report if args.details else summary, indent=2))
        return 0 if report["status"] == "OK" else 2
    except Exception as exc:
        # Do not expose configuration, paths, meter data, or exception messages.
        print(json.dumps({"status": "ERROR", "type": type(exc).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
