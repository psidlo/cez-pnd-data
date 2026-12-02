"""Synthetic offline tests for the local audit entry point."""

import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from addon.src import register_audit_runtime
from addon.src.mqtt_publisher import MqttPublisher
from scripts import audit_registers
from tests.test_register_audit import audit_database as audit_database


def test_calendar_version_and_midnight():
    tariff = audit_registers.tariff_calendar(
        [
            {"effective_from": "2000-01-01T00:00:00+00:00", "nt": [["23:00", "02:00"]]},
            {"effective_from": "2000-01-02T00:15:00+00:00", "nt": []},
        ],
        "UTC",
    )
    assert tariff(datetime(2000, 1, 1, 23, tzinfo=timezone.utc)) == "NT"
    assert tariff(datetime(2000, 1, 2, 0, tzinfo=timezone.utc)) == "NT"
    assert tariff(datetime(2000, 1, 2, 0, 15, tzinfo=timezone.utc)) == "VT"
    with pytest.raises(ValueError):
        tariff(datetime(1999, 12, 31, tzinfo=timezone.utc))


@pytest.mark.parametrize(
    "windows",
    [
        [["01:01", "02:00"]],
        [["00:00", "00:00"]],
        [["24:00", "02:00"]],
        [["23:00", "02:00"], ["01:00", "03:00"]],
    ],
)
def test_invalid_windows(windows):
    with pytest.raises(ValueError):
        audit_registers.tariff_calendar(
            [{"effective_from": "2000-01-01T00:00:00+00:00", "nt": windows}],
            "UTC",
        )


def test_summary_and_error_do_not_leak(monkeypatch, capsys):
    def run(_):
        return {
            "status": "ATTENTION",
            "snapshot_count": 2,
            "periods": [{"status": "MISMATCH", "private": "PRIVATE_VALUE"}],
        }

    monkeypatch.setattr(audit_registers, "run", run)
    assert audit_registers.main(["--config", "PRIVATE_PATH"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result == {
        "status": "ATTENTION",
        "snapshot_count": 2,
        "period_status_counts": {"MISMATCH": 1},
    }

    def fail(_):
        raise ValueError("PRIVATE_VALUE")

    monkeypatch.setattr(audit_registers, "run", fail)
    assert audit_registers.main(["--config", "PRIVATE_PATH"]) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "ERROR",
        "type": "ValueError",
    }


def test_required_period_cli(audit_database, tmp_path, capsys):
    db, meter = audit_database
    path = tmp_path / "config.json"
    config = {
        "db": db.name,
        "meter": meter,
        "timezone": "UTC",
        "calendar": [
            {"effective_from": "1999-01-01T00:00:00+00:00", "nt": [["00:00", "24:00"]]}
        ],
        "required_period": {
            "start": "2000-01-01T01:00:00+01:00",
            "end": "2000-01-02T00:00:00+00:00",
        },
    }
    args = ["--config", str(path)]
    path.write_text(json.dumps(config), encoding="utf-8")
    assert audit_registers.main(args) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "OK"

    config["required_period"]["end"] = "2000-01-03T00:00:00+00:00"
    path.write_text(json.dumps(config), encoding="utf-8")
    assert audit_registers.main(args) == 2
    assert json.loads(capsys.readouterr().out) == {
        "status": "INSUFFICIENT_REGISTERS",
        "snapshot_count": 2,
        "period_status_counts": {},
    }

    config["required_period"]["end"] = "2000-01-03T00:00:00"
    path.write_text(json.dumps(config), encoding="utf-8")
    assert audit_registers.main(args) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "ERROR",
        "type": "ValueError",
    }


def test_previous_month_respects_local_date_and_dst():
    start, end = register_audit_runtime.previous_month(
        datetime(2000, 10, 31, 23, 30, tzinfo=timezone.utc),
        ZoneInfo("Europe/Prague"),
    )
    assert start.isoformat() == "2000-10-01T00:00:00+02:00"
    assert end.isoformat() == "2000-11-01T00:00:00+01:00"


def test_periodic_audit_limits_reads_and_recovers(tmp_path, monkeypatch, caplog):
    path = tmp_path / "private.json"
    elapsed = iter([0, 100, 86400, 172800])
    readings = iter(["INSUFFICIENT_REGISTERS", None, "OK"])
    calls = []
    published = []

    def report(config_file, *, now):
        calls.append((config_file, now))
        status = next(readings)
        if status is None:
            raise OSError("PRIVATE_VALUE")
        return {"status": status, "private": "PRIVATE_VALUE"}

    monkeypatch.setattr(register_audit_runtime, "monotonic", lambda: next(elapsed))
    monkeypatch.setattr(register_audit_runtime, "run_audit", report)
    cycle = register_audit_runtime.RegisterAuditCycle(path, published.append)

    async def ticks():
        for _ in range(4):
            await cycle.tick()

    asyncio.run(ticks())
    assert published == [
        "INSUFFICIENT_REGISTERS",
        "INSUFFICIENT_REGISTERS",
        "ERROR",
        "OK",
    ]
    assert len(calls) == 3
    assert all(
        config_file == path and now.utcoffset() is not None
        for config_file, now in calls
    )
    assert "PRIVATE_VALUE" not in caplog.text


def test_mqtt_audit_reports_only_explicit_status():
    published = []
    client = Mock()
    client.publish.side_effect = lambda *args, **kwargs: published.append(
        (args, kwargs)
    )
    publisher = MqttPublisher(client, electrometer_id="SYNTHETIC")
    publisher.publish_register_audit("INSUFFICIENT_PROFILE")
    with pytest.raises(ValueError):
        publisher.publish_register_audit("PRIVATE_VALUE")
    assert published == [
        (
            ("cez_pnd/register_audit/state",),
            {"payload": "INSUFFICIENT_PROFILE", "qos": 1, "retain": False},
        ),
    ]
