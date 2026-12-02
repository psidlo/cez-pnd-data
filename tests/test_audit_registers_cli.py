"""Synthetic offline tests for the local audit entry point."""

import json
from datetime import datetime, timezone

import pytest

from scripts import audit_registers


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
    assert json.loads(capsys.readouterr().out) == {"status": "ERROR", "type": "ValueError"}
