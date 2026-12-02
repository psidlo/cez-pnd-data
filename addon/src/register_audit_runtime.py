"""Configuration and scheduling for read-only register reconciliation."""

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from .register_audit import audit_archive

logger = logging.getLogger(__name__)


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
        slots: set[int] = set()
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


def run_audit(config_path: Path, *, now=None):
    config = read_json(config_path)
    zone = config["timezone"]
    tariff = tariff_calendar(config["calendar"], zone)
    period = config.get("required_period")
    if now is not None:
        period = previous_month(now, ZoneInfo(zone))
    elif period is not None:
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


def previous_month(now: datetime, zone: ZoneInfo):
    """Return midnight boundaries for the previous complete local month."""
    if now.utcoffset() is None:
        raise ValueError("Audit clock must be timezone aware")
    end = now.astimezone(zone).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0, fold=0
    )
    start = (end - timedelta(days=1)).replace(day=1)
    return start, end


class RegisterAuditCycle:
    """Run a local reconciliation at most once per day per process."""

    def __init__(self, config_path, publish):
        self._config_path = Path(config_path)
        self._publish = publish
        self._next_run = None
        self._status = None

    async def tick(self):
        now = monotonic()
        if self._next_run is None or now >= self._next_run:
            try:
                report = await asyncio.to_thread(
                    run_audit, self._config_path, now=datetime.now(timezone.utc)
                )
                self._status = report["status"]
            except Exception:
                logger.warning("Register audit failed (details suppressed)")
                self._status = "ERROR"
            self._next_run = now + timedelta(days=1).total_seconds()
        try:
            self._publish(self._status)
        except Exception:
            logger.warning("Register audit status publication failed")
