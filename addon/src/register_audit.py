"""Opt-in register reconciliation helpers; no live I/O at import time."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from itertools import chain
from pathlib import Path
from zoneinfo import ZoneInfo

QUARTER = timedelta(minutes=15)
UTC = timezone.utc
REQUIRED_COLUMNS = {"Datum", "+E", "+E_NT", "+E_VT"}


def energy(value):
    result = Decimal(str(value).replace(",", "."))
    if not result.is_finite() or result < 0:
        raise ValueError("Invalid energy")
    return result


def discover_assemblies(observations):
    """Classify locally sanitized UI observations for a single meter.

    Each observation contains only assembly_id, normalized column names
    and has_data. This is not a complete server-side catalog.
    """
    result = {}
    for item in observations:
        assembly_id = item["assembly_id"]
        if type(assembly_id) is not int or type(item["has_data"]) is not bool:
            raise ValueError("Invalid observation")
        record = result.setdefault(
            assembly_id, {"register_columns": False, "has_data": False}
        )
        record["register_columns"] |= item["has_data"] and REQUIRED_COLUMNS <= set(
            item["columns"]
        )
        record["has_data"] |= item["has_data"]
    return result


def observe_response(assembly_id, payload, meter):
    """Normalize only known columns for the selected meter.

    The result excludes values, dates, meter identifiers and arbitrary labels.
    It can be consumed by discover_assemblies without retaining the response.
    """
    if type(assembly_id) is not int or type(payload.get("hasData")) is not bool:
        raise ValueError("Invalid response metadata")
    allowed = {"Datum": "Datum"}
    allowed.update({f"{name}/{meter}": name for name in REQUIRED_COLUMNS - {"Datum"}})
    columns = sorted(
        {
            allowed[column["name"]]
            for column in payload.get("columns", [])
            if isinstance(column, dict) and column.get("name") in allowed
        }
    )
    return {
        "assembly_id": assembly_id,
        "columns": columns,
        "has_data": payload["hasData"],
    }


def discover_archive(db_path, meter):
    """Read actual assembly IDs and schemas from one meter's local archive."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        observations = (
            observe_response(assembly_id, json.loads(payload), meter)
            for assembly_id, payload in connection.execute(
                "SELECT assembly_id, response_json FROM assembly_responses "
                "WHERE meter_id=?",
                (meter,),
            )
        )
        return discover_assemblies(observations)


async def request_registers(fetch, catalog, assembly_id, first, last):
    """Delegate a bounded request to an existing, caller-owned PND session.

    The caller must bind fetch and the catalog to the same meter.
    No authentication, session storage or retry policy is implemented here.
    """
    if type(assembly_id) is not int or assembly_id not in catalog:
        raise ValueError("Assembly was not observed")
    if not catalog[assembly_id]["register_columns"]:
        raise ValueError("Assembly has no verified register columns")
    start = date.fromisoformat(first)
    end = date.fromisoformat(last)
    if not 0 <= (end - start).days <= 62:
        raise ValueError("Invalid request range")
    return await fetch(
        assembly_id=assembly_id,
        date_from=start.strftime("%d.%m.%Y 00:00"),
        date_to=end.strftime("%d.%m.%Y 23:59"),
    )


@dataclass(frozen=True)
class Snapshot:
    end: datetime
    nt: Decimal
    vt: Decimal
    total: Decimal


def register_end(value, zone):
    day, clock = value.split()
    if clock in ("23:59", "24:00"):
        stamp = datetime.strptime(day, "%d.%m.%Y") + timedelta(days=1)
    else:
        stamp = datetime.strptime(value, "%d.%m.%Y %H:%M")
        if stamp.hour or stamp.minute:
            raise ValueError("Not a day boundary")
    return stamp.replace(tzinfo=zone).astimezone(UTC)


def snapshots(payloads, meter, zone, period=None):
    """Accept only known cumulative columns and verified quality."""
    result = {}
    for payload in payloads:
        if payload.get("hasData") is not True:
            continue
        columns = {c["name"]: str(c["id"]) for c in payload.get("columns", [])}
        keys = ("Datum", f"+E_NT/{meter}", f"+E_VT/{meter}", f"+E/{meter}")
        if not all(key in columns for key in keys):
            continue
        for row in payload.get("values", []):
            try:
                stamp, nt, vt, total = (row[columns[key]] for key in keys)
                if any(str(c.get("s")) != "32" for c in (nt, vt, total)):
                    continue
                value = Snapshot(
                    register_end(stamp["v"], zone),
                    energy(nt["v"]),
                    energy(vt["v"]),
                    energy(total["v"]),
                )
            except (KeyError, TypeError, ValueError, ArithmeticError):
                continue
            if period is not None and not period[0] <= value.end <= period[1]:
                continue
            if value.end in result and result[value.end] != value:
                raise ValueError("Conflicting register snapshots")
            result[value.end] = value
    return sorted(result.values(), key=lambda value: value.end)


def quarter_start(end_local, occurrence, zone):
    end = datetime.fromisoformat(end_local)
    if end.tzinfo is None:
        if occurrence not in (1, 2):
            raise ValueError("Invalid occurrence")
        naive = end
        end = end.replace(tzinfo=zone, fold=occurrence - 1)
        if end.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != naive:
            raise ValueError("Nonexistent local timestamp")
        if occurrence == 2 and end.utcoffset() == end.replace(fold=0).utcoffset():
            raise ValueError("Unexpected second occurrence")
    start = end.astimezone(UTC) - QUARTER
    if start.minute % 15 or start.second or start.microsecond:
        raise ValueError("Misaligned interval")
    return start


def audit_periods(registers, readings, tariff_at, tolerance=Decimal("0.02")):
    """Compare consecutive cumulative snapshots with complete quarter coverage.

    tariff_at receives an aware UTC quarter start and returns NT or VT.
    Missing/invalid readings must be absent, not zero-filled.
    """
    tolerance = energy(tolerance)
    if any(s.end.tzinfo is None or s.end.utcoffset() is None for s in registers):
        raise ValueError("Register boundaries must be timezone aware")
    report = []
    for left, right in zip(registers, registers[1:]):
        row = {"start": left.end.isoformat(), "end": right.end.isoformat()}
        actual = {
            "NT": right.nt - left.nt,
            "VT": right.vt - left.vt,
            "total": right.total - left.total,
        }
        if right.end <= left.end or any(v < 0 for v in actual.values()):
            report.append(dict(row, status="INVALID_REGISTER_DELTA"))
            continue
        if abs(actual["NT"] + actual["VT"] - actual["total"]) > tolerance:
            report.append(dict(row, status="INCONSISTENT_REGISTERS"))
            continue
        expected = {"NT": Decimal(0), "VT": Decimal(0)}
        missing = 0
        current = left.end
        while current < right.end:
            if current + QUARTER > right.end:
                raise ValueError("Misaligned register boundary")
            if current not in readings:
                missing += 1
            else:
                tariff = tariff_at(current)
                if tariff not in expected:
                    raise ValueError("Unknown tariff")
                expected[tariff] += energy(readings[current])
            current += QUARTER
        if missing:
            report.append(dict(row, status="INCOMPLETE_PROFILE", missing=missing))
            continue
        expected["total"] = expected["NT"] + expected["VT"]
        delta = {key: actual[key] - expected[key] for key in actual}
        status = "MISMATCH" if any(abs(v) > tolerance for v in delta.values()) else "OK"
        report.append(
            dict(
                row,
                status=status,
                register_kwh={k: str(v) for k, v in actual.items()},
                modeled_kwh={k: str(v) for k, v in expected.items()},
                difference_kwh={k: str(v) for k, v in delta.items()},
            )
        )
    return report


def audit_archive(
    db_path,
    meter,
    tariff_at,
    timezone_name,
    extra_payloads=(),
    tolerance="0.02",
    required_period=None,
):
    """Read an existing archive without migrations, writes, or HA integration.

    If required_period is provided, both exact cumulative boundaries must
    exist. Older successful audits must not mask missing requested evidence.
    """
    zone = ZoneInfo(timezone_name)
    if required_period is not None:
        first, last = required_period
        if first.utcoffset() is None or last.utcoffset() is None:
            raise ValueError("Required boundaries must be timezone aware")
        first, last = first.astimezone(UTC), last.astimezone(UTC)
        if first >= last or any(
            value.minute % 15 or value.second or value.microsecond
            for value in (first, last)
        ):
            raise ValueError("Invalid required period")
        required_period = first, last

    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        payloads = (
            json.loads(row[0])
            for row in connection.execute(
                "SELECT response_json FROM assembly_responses "
                "WHERE meter_id=? AND has_data=1",
                (meter,),
            )
        )
        registers = snapshots(
            chain(payloads, extra_payloads), meter, zone, required_period
        )
        if required_period is not None:
            boundaries = {item.end for item in registers}
            if not boundaries.issuperset(required_period):
                return {
                    "status": "INSUFFICIENT_REGISTERS",
                    "snapshot_count": len(registers),
                    "periods": [],
                }
        readings = {}
        invalid = set()
        for end, occurrence, quality, count, kw in connection.execute(
            "SELECT end_local_iso, occurrence, quality, measured_count, import_kw "
            "FROM pnd_combined_15m WHERE meter_id=?",
            (meter,),
        ):
            try:
                start = quarter_start(end, occurrence, zone)
            except (TypeError, ValueError):
                continue
            if required_period is not None and not first <= start < last:
                continue
            if start in readings or start in invalid:
                readings.pop(start, None)
                invalid.add(start)
            elif quality != "OK" or count != 1 or kw is None:
                invalid.add(start)
            else:
                try:
                    readings[start] = energy(kw) / 4
                except (ArithmeticError, ValueError):
                    invalid.add(start)
    periods = audit_periods(registers, readings, tariff_at, energy(tolerance))
    if not periods:
        status = "INSUFFICIENT_REGISTERS"
    elif all(row["status"] == "OK" for row in periods):
        status = "OK"
    elif all(row["status"] in {"OK", "INCOMPLETE_PROFILE"} for row in periods):
        status = "INSUFFICIENT_PROFILE"
    else:
        status = "ATTENTION"
    return {"status": status, "snapshot_count": len(registers), "periods": periods}
