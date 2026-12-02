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
    discover_archive,
    discover_assemblies,
    observe_response,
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


@pytest.fixture
def audit_database(tmp_path):
    db = tmp_path / "synthetic.sqlite"
    meter = "SYNTHETIC"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE assembly_responses
            (meter_id TEXT, has_data INTEGER, response_json TEXT);
        CREATE TABLE pnd_combined_15m
            (meter_id TEXT, end_local_iso TEXT, occurrence INTEGER,
             quality TEXT, measured_count INTEGER, import_kw REAL);
        """)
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
        [(meter, (start + (i + 1) * QUARTER).isoformat()) for i in range(96)],
    )
    con.commit()
    con.close()
    return db, meter


def test_archive_read_only(audit_database):
    db, meter = audit_database
    original = db.read_bytes()
    report = audit_archive(db, meter, lambda _: "NT", "UTC")
    assert report["status"] == "OK"
    assert db.read_bytes() == original
    assert audit_archive(db, "OTHER", lambda _: "NT", "UTC")["status"] == (
        "INSUFFICIENT_REGISTERS"
    )


@pytest.mark.parametrize(
    ("start", "end", "expected", "count"),
    [
        ("2000-01-01T01:00+01:00", "2000-01-02T03:00+03:00", "OK", 2),
        (
            "2000-01-01T00:00+00:00",
            "2000-01-03T00:00+00:00",
            "INSUFFICIENT_REGISTERS",
            2,
        ),
        (
            "1999-12-31T00:00+00:00",
            "2000-01-02T00:00+00:00",
            "INSUFFICIENT_REGISTERS",
            2,
        ),
        (
            "2000-01-03T00:00+00:00",
            "2000-01-04T00:00+00:00",
            "INSUFFICIENT_REGISTERS",
            0,
        ),
    ],
)
def test_required_period_exact_boundaries(audit_database, start, end, expected, count):
    db, meter = audit_database
    report = audit_archive(
        db,
        meter,
        lambda _: "NT",
        "UTC",
        required_period=(datetime.fromisoformat(start), datetime.fromisoformat(end)),
    )
    assert report["status"] == expected
    assert report["snapshot_count"] == count
    assert [row["status"] for row in report["periods"]] == (
        ["OK"] if expected == "OK" else []
    )


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2000-01-01T00:00", "2000-01-02T00:00+00:00"),
        ("2000-01-01T00:00+00:00", "2000-01-01T00:00+00:00"),
        ("2000-01-02T00:00+00:00", "2000-01-01T00:00+00:00"),
        ("2000-01-01T00:01+00:00", "2000-01-02T00:00+00:00"),
    ],
)
def test_invalid_required_period_precedes_archive_access(tmp_path, start, end):
    with pytest.raises(ValueError, match="boundaries|period"):
        audit_archive(
            tmp_path / "absent.sqlite",
            "SYNTHETIC",
            lambda _: "NT",
            "UTC",
            required_period=(
                datetime.fromisoformat(start),
                datetime.fromisoformat(end),
            ),
        )


def test_required_period_ignores_outside_conflict(audit_database):
    db, meter = audit_database
    with sqlite3.connect(db) as con:
        payload = json.loads(
            con.execute("SELECT response_json FROM assembly_responses").fetchone()[0]
        )
    earlier = dict(payload["values"][0])
    earlier["0"] = {"v": "31.12.1999 00:00"}
    conflicting = dict(earlier, **{"1": {"v": "7", "s": 32}})
    outside = dict(payload, values=[earlier, conflicting])
    assert (
        audit_archive(
            db,
            meter,
            lambda _: "NT",
            "UTC",
            extra_payloads=[outside],
            required_period=(
                datetime(2000, 1, 1, tzinfo=timezone.utc),
                datetime(2000, 1, 2, tzinfo=timezone.utc),
            ),
        )["status"]
        == "OK"
    )


def test_incomplete_profile_is_insufficient_data(audit_database):
    db, meter = audit_database
    with sqlite3.connect(db) as con:
        con.execute(
            "DELETE FROM pnd_combined_15m WHERE end_local_iso = ?",
            ("2000-01-01T00:15:00",),
        )
    report = audit_archive(db, meter, lambda _: "NT", "UTC")
    assert report["status"] == "INSUFFICIENT_PROFILE"
    assert report["periods"][0]["missing"] == 1


def test_observation_excludes_private_data_and_other_meter():
    meter = "SYNTHETIC"
    payload = {
        "hasData": True,
        "columns": [
            {"name": name, "id": str(i)}
            for i, name in enumerate(
                [
                    "Datum",
                    f"+E/{meter}",
                    f"+E_NT/{meter}",
                    f"+E_VT/{meter}",
                    "+E_NT/OTHER",
                    "PRIVATE_LABEL",
                ]
            )
        ],
        "values": [{"0": {"v": "PRIVATE_VALUE"}}],
    }
    observed = observe_response(-1, payload, meter)
    assert observed == {
        "assembly_id": -1,
        "columns": ["+E", "+E_NT", "+E_VT", "Datum"],
        "has_data": True,
    }
    assert meter not in json.dumps(observed)
    assert "PRIVATE" not in json.dumps(observed)
    assert not discover_assemblies([observe_response(-1, payload, "OTHER")])[-1][
        "register_columns"
    ]


def test_discovery_does_not_combine_incomplete_evidence():
    observations = [
        {"assembly_id": -1, "columns": [], "has_data": True},
        {
            "assembly_id": -1,
            "columns": ["Datum", "+E", "+E_NT", "+E_VT"],
            "has_data": False,
        },
    ]
    assert discover_assemblies(observations) == {
        -1: {"register_columns": False, "has_data": True}
    }


def test_discover_archive_is_read_only_and_meter_specific(tmp_path):
    db = tmp_path / "synthetic.sqlite"
    with sqlite3.connect(db) as con:
        con.execute(
            "CREATE TABLE assembly_responses "
            "(meter_id TEXT, assembly_id INTEGER, response_json TEXT)"
        )
        for meter, has_data in [("SYNTHETIC_A", True), ("SYNTHETIC_B", False)]:
            payload = {
                "hasData": has_data,
                "columns": [
                    {"name": name}
                    for name in [
                        "Datum",
                        f"+E/{meter}",
                        f"+E_NT/{meter}",
                        f"+E_VT/{meter}",
                    ]
                ],
            }
            con.execute(
                "INSERT INTO assembly_responses VALUES (?, ?, ?)",
                (meter, -1, json.dumps(payload)),
            )
    original = db.read_bytes()
    assert discover_archive(db, "SYNTHETIC_A") == {
        -1: {"register_columns": True, "has_data": True}
    }
    assert discover_archive(db, "SYNTHETIC_B") == {
        -1: {"register_columns": False, "has_data": False}
    }
    assert discover_archive(db, "UNKNOWN") == {}
    assert db.read_bytes() == original
