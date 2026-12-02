"""Offline tests of passive discovery using synthetic browser responses."""

import asyncio
import json
import stat
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from addon.src.register_audit import snapshots
from addon.src.register_discovery import (
    DATA_URL,
    capture_catalog,
    observe_browser_response,
    request_assembly,
)

from scripts import discover_register_catalog as cli

METER = "SYNTHETIC"


class Response:
    url = DATA_URL
    status = 200

    def __init__(self, meter=METER, assembly=-1, has_data=True):
        self.request = SimpleNamespace(
            url=DATA_URL,
            method="POST",
            post_data=json.dumps(
                {"electrometerId": meter, "idAssembly": assembly}
            ),
        )
        self.meter = meter
        self.has_data = has_data

    async def json(self):
        return {
            "hasData": self.has_data,
            "columns": [
                {"name": name}
                for name in [
                    "Datum",
                    f"+E/{self.meter}",
                    f"+E_NT/{self.meter}",
                    f"+E_VT/{self.meter}",
                    "PRIVATE_LABEL",
                ]
            ],
            "values": [{"0": {"v": "PRIVATE_VALUE"}}],
        }


class Context:
    def __init__(self):
        self.listener = None

    def on(self, event, callback):
        assert event == "response"
        assert self.listener is None
        self.listener = callback

    def remove_listener(self, event, callback):
        assert event == "response"
        assert self.listener is callback
        self.listener = None


@pytest.mark.parametrize(
    "body, expected",
    [
        ('{"electrometerId":"SYNTHETIC","idAssembly":-1}', -1),
        ("electrometerId=SYNTHETIC&idAssembly=-1", -1),
        ("electrometerId=OTHER&idAssembly=-1", None),
        ("electrometerId=SYNTHETIC&idAssembly=-1&idAssembly=-2", None),
        ('{"electrometerId":"SYNTHETIC","idAssembly":true}', None),
        ("invalid", None),
    ],
)
def test_request_filter(body, expected):
    assert request_assembly(DATA_URL, "POST", body, METER) == expected
    assert request_assembly(DATA_URL, "GET", body, METER) is None
    assert request_assembly("https://example.invalid", "POST", body, METER) is None


def test_response_contains_only_metadata():
    observed = asyncio.run(observe_browser_response(Response(), METER))
    assert observed == {
        "assembly_id": -1,
        "columns": ["+E", "+E_NT", "+E_VT", "Datum"],
        "has_data": True,
    }
    assert "PRIVATE" not in json.dumps(observed)
    assert METER not in json.dumps(observed)
    assert asyncio.run(observe_browser_response(Response("OTHER"), METER)) is None


def test_failed_response_is_unknown():
    response = Response()
    response.status = 403
    assert asyncio.run(observe_browser_response(response, METER)) is None


def test_capture_drains_and_detaches():
    context = Context()

    async def interact():
        context.listener(Response(has_data=False))
        context.listener(Response())
        context.listener(Response("OTHER", -2))

    result = asyncio.run(capture_catalog(context, METER, interact))
    assert result == {-1: {"register_columns": True, "has_data": True}}
    assert context.listener is None


def test_capture_detaches_on_failure():
    context = Context()

    async def interact():
        context.listener(Response())
        raise RuntimeError("synthetic interaction failure")

    with pytest.raises(RuntimeError):
        asyncio.run(capture_catalog(context, METER, interact))
    assert context.listener is None


def test_capture_rejects_overflow():
    context = Context()

    async def interact():
        for _ in range(33):
            context.listener(Response())

    with pytest.raises(RuntimeError, match="Incomplete register observation"):
        asyncio.run(capture_catalog(context, METER, interact))
    assert context.listener is None


def test_register_callback_is_opt_in_and_meter_specific():
    collected = []

    async def interact():
        context.listener(Response())
        context.listener(Response("OTHER"))
        context.listener(Response(has_data=False))

    context = Context()
    result = asyncio.run(
        capture_catalog(context, METER, interact, collected.append)
    )
    assert result == {-1: {"register_columns": True, "has_data": True}}
    assert len(collected) == 1
    assert context.listener is None


def test_register_callback_failure_aborts_capture():
    context = Context()

    def fail(_):
        raise ValueError("synthetic failure")

    async def interact():
        context.listener(Response())
        await asyncio.sleep(0)

    with pytest.raises(RuntimeError, match="Incomplete register observation"):
        asyncio.run(capture_catalog(context, METER, interact, fail))
    assert context.listener is None


def register_payload(nt="2"):
    return {
        "hasData": True,
        "columns": [
            {"id": str(index), "name": name}
            for index, name in enumerate(
                ["Datum", f"+E_NT/{METER}", f"+E_VT/{METER}", f"+E/{METER}"]
            )
        ],
        "values": [
            {
                "0": {"v": "31.01.2000 23:59"},
                "1": {"v": nt, "s": 32},
                "2": {"v": "3", "s": 32},
                "3": {"v": "5", "s": 32},
                "4": {"v": "PRIVATE_VALUE"},
            }
        ],
        "extra": "PRIVATE_METADATA",
    }


def test_export_roundtrip_and_file_permissions(tmp_path):
    records = cli.RegisterExport(METER, "UTC")
    records.observe(register_payload())
    target = tmp_path / "synthetic.json"
    cli.write_export(target, records)
    raw = target.read_text(encoding="utf-8")
    assert "PRIVATE" not in raw
    restored = snapshots([json.loads(raw)], METER, ZoneInfo("UTC"))
    assert restored == list(records.records.values())
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        cli.write_export(target, records)
    assert target.read_text(encoding="utf-8") == raw


def test_export_rejects_repository_and_symlink(tmp_path, monkeypatch):
    repository = tmp_path / "repository"
    scripts = repository / "scripts"
    scripts.mkdir(parents=True)
    monkeypatch.setattr(cli, "__file__", str(scripts / "tool.py"))
    with pytest.raises(ValueError, match="outside"):
        cli.export_path(repository / "synthetic.json")
    alias = tmp_path / "alias"
    alias.symlink_to(repository, target_is_directory=True)
    with pytest.raises(ValueError, match="outside"):
        cli.export_path(alias / "synthetic.json")
    target = tmp_path / "link.json"
    target.symlink_to(tmp_path / "nonexistent.json")
    with pytest.raises(FileExistsError):
        cli.export_path(target)


def test_empty_export_creates_no_file(tmp_path):
    records = cli.RegisterExport(METER, "UTC")
    payload = register_payload()
    payload["values"][0]["1"]["s"] = 8
    records.observe(payload)
    target = tmp_path / "synthetic.json"
    with pytest.raises(ValueError, match="No valid"):
        cli.write_export(target, records)
    assert not target.exists()


def test_export_rejects_conflicting_snapshots():
    records = cli.RegisterExport(METER, "UTC")
    records.observe(register_payload())
    records.observe(register_payload())
    assert len(records.records) == 1
    with pytest.raises(ValueError, match="Conflicting"):
        records.observe(register_payload(nt="4"))


def test_cli_default_never_collects_register_values(monkeypatch, capsys):
    async def collect(meter, records):
        assert meter == METER
        assert records is None
        return {-1: {"register_columns": True, "has_data": True}}

    monkeypatch.setattr(cli, "getpass", lambda _: METER)
    monkeypatch.setattr(cli, "collect", collect)
    assert cli.main([]) == 0
    output = capsys.readouterr().out
    assert METER not in output
    assert "exported_snapshot_count" not in json.loads(output)
