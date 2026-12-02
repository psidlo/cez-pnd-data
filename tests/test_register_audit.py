"""Synthetic tests; no network, credentials or installation data."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from addon.src.register_audit import (
    QUARTER,
    Snapshot,
    audit_periods,
    discover_assemblies,
    quarter_start,
    snapshots,
)


def test_discovery():
    result = discover_assemblies(
        [
            {"assembly_id": -1, "columns": [], "has_data": False},
            {
                "assembly_id": -1,
                "columns": ["Datum", "+E", "+E_NT", "+E_VT"],
                "has_data": True,
            },
        ]
    )
    assert result == {-1: {"register_columns": True, "has_data": True}}


def test_reconciliation():
    start = datetime(2000, 1, 1, tzinfo=timezone.utc)
    end = start + QUARTER
    left = Snapshot(start, Decimal(0), Decimal(0), Decimal(0))
    right = Snapshot(end, Decimal(1), Decimal(0), Decimal(1))
    readings = {start: Decimal(1)}
    assert audit_periods([left, right], readings, lambda _: "NT")[0]["status"] == "OK"
    assert (
        audit_periods([left, right], readings, lambda _: "VT")[0]["status"]
        == "MISMATCH"
    )
    assert (
        audit_periods([left, right], {}, lambda _: "NT")[0]["status"]
        == "INCOMPLETE_PROFILE"
    )


def test_occurrence():
    zone = ZoneInfo("Europe/Prague")
    first = quarter_start("2000-10-29T02:15:00", 1, zone)
    second = quarter_start("2000-10-29T02:15:00", 2, zone)
    assert second - first == timedelta(hours=1)
    with pytest.raises(ValueError):
        quarter_start("2000-10-30T02:15:00", 2, zone)


def test_register_boundaries():
    meter = "SYNTHETIC"
    payload = {
        "hasData": True,
        "columns": [
            {"name": name, "id": str(i)}
            for i, name in enumerate(
                ["Datum", f"+E_NT/{meter}", f"+E_VT/{meter}", f"+E/{meter}"]
            )
        ],
        "values": [
            {
                "0": {"v": "31.01.2000 23:59"},
                "1": {"v": "2", "s": 32},
                "2": {"v": "3", "s": 32},
                "3": {"v": "5", "s": 32},
            }
        ],
    }
    result = snapshots([payload], meter, ZoneInfo("UTC"))
    assert result == [
        Snapshot(
            datetime(2000, 2, 1, tzinfo=timezone.utc),
            Decimal(2),
            Decimal(3),
            Decimal(5),
        )
    ]
    assert snapshots([payload], "OTHER", ZoneInfo("UTC")) == []
    payload["values"][0]["1"]["s"] = 8
    assert snapshots([payload], meter, ZoneInfo("UTC")) == []
