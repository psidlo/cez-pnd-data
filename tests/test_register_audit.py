"""Synthetic tests; no network, credentials or installation data."""

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from addon.src.register_audit import (
    QUARTER,
    Snapshot,
    audit_archive,
    audit_periods,
    discover_assemblies,
    quarter_start,
    request_registers,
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


def test_bounded_request():
    calls = []

    async def fetch(**kwargs):
        calls.append(kwargs)
        return {"hasData": False}

    catalog = {-1: {"register_columns": True}, -2: {"register_columns": False}}
    result = asyncio.run(
        request_registers(fetch, catalog, -1, "2000-01-01", "2000-02-01")
    )
    assert result == {"hasData": False}
    assert calls == [
        {
            "assembly_id": -1,
            "date_from": "01.01.2000 00:00",
            "date_to": "01.02.2000 23:59",
        }
    ]
    for assembly, first, last in [
        (-3, "2000-01-01", "2000-02-01"),
        (-2, "2000-01-01", "2000-02-01"),
        (-1, "2000-01-01", "2000-12-01"),
        (-1, "2000-02-01", "2000-01-01"),
    ]:
        with pytest.raises(ValueError):
            asyncio.run(request_registers(fetch, catalog, assembly, first, last))
    assert len(calls) == 1


def test_archive_read_only(tmp_path):
    db = tmp_path / "synthetic.sqlite"
    meter = "SYNTHETIC"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE assembly_responses
            (meter_id TEXT, has_data INTEGER, response_json TEXT);
        CREATE TABLE pnd_combined_15m
            (meter_id TEXT, end_local_iso TEXT, occurrence INTEGER,
             quality TEXT, measured_count INTEGER, import_kw REAL);
        """
    )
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
                "0": {"v": stamp},
                "1": {"v": str(total), "s": 32},
                "2": {"v": "0", "s": 32},
                "3": {"v": str(total), "s": 32},
            }
            for stamp, total in [("01.01.2000 00:00", 0), ("02.01.2000 00:00", 24)]
        ],
    }
    con.execute(
        "INSERT INTO assembly_responses VALUES (?,1,?)",
        (meter, json.dumps(payload)),
    )
    start = datetime(2000, 1, 1)
    con.executemany(
        "INSERT INTO pnd_combined_15m VALUES (?,?,1,'OK',1,1)",
        [
            (meter, (start + (i + 1) * QUARTER).isoformat())
            for i in range(96)
        ],
    )
    con.commit()
    con.close()
    original = db.read_bytes()
    report = audit_archive(db, meter, lambda _: "NT", "UTC")
    assert report["status"] == "OK"
    assert db.read_bytes() == original
    assert audit_archive(db, "OTHER", lambda _: "NT", "UTC")["status"] == (
        "INSUFFICIENT_REGISTERS"
    )
