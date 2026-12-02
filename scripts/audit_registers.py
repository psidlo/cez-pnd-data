"""Run an offline register audit using private local configuration."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from addon.src.register_audit import audit_archive


def quarter_index(clock: str) -> int:
    if len(clock) != 5 or clock[2] != ":" or not clock.replace(":", "").isdigit():
        raise ValueError("Invalid clock")
    hour, minute = map(int, clock.split(":"))
    if hour == 24 and minute == 0:
        return 96
    if not 0 <= hour < 24 or minute not in (0, 15, 30, 45):
        raise ValueError("Clock must align with a quarter hour")
    return hour * 4 + minute // 15


def tariff_calendar(versions: list, timezone_name: str):
    """Compile an explicit UTC-effective calendar with local daily NT windows."""
    zone = ZoneInfo(timezone_name)
    compiled = []
    for version in versions:
        effective = datetime.fromisoformat(version["effective_from"])
        if effective.tzinfo is None or effective.utcoffset() is None:
            raise ValueError("Calendar requires an explicit UTC offset")
        effective = effective.astimezone(timezone.utc)
        if effective.minute % 15 or effective.second or effective.microsecond:
            raise ValueError("Calendar boundary must align with a quarter hour")
        slots = set()
        for start, end in version["nt"]:
            first, last = quarter_index(start), quarter_index(end)
            if first == 96 or first == last:
                raise ValueError("Ambiguous tariff window")
            window = (
                set(range(first, last))
                if first < last
                else set(range(first, 96)) | set(range(last))
            )
            if slots & window:
                raise ValueError("Overlapping tariff windows")
            slots.update(window)
        compiled.append((effective, slots))
    compiled.sort(key=lambda version: version[0])
    if not compiled or len({item[0] for item in compiled}) != len(compiled):
        raise ValueError("Missing or duplicate calendar version")

    def tariff_at(instant: datetime) -> str:
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("Naive interval start")
        local = instant.astimezone(zone)
        slot = local.hour * 4 + local.minute // 15
        for effective, slots in reversed(compiled):
            if instant >= effective:
                return "NT" if slot in slots else "VT"
        raise ValueError("Calendar does not cover interval")

    return tariff_at


def read_json(path: Path):
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def run(config_path: Path):
    config = read_json(config_path)
    zone = config["timezone"]
    tariff = tariff_calendar(config["calendar"], zone)
    period = config.get("required_period")
    if period is not None:
        period = (
            datetime.fromisoformat(period["start"]),
            datetime.fromisoformat(period["end"]),
        )
    payloads = [
        read_json(config_path.parent / name)
        for name in config.get("register_files", [])
    ]
    return audit_archive(
        config_path.parent / config["db"],
        config["meter"],
        tariff,
        zone,
        extra_payloads=payloads,
        tolerance=config.get("tolerance_kwh", "0.02"),
        required_period=period,
    )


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
