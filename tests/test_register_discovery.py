"""Offline tests of passive discovery using synthetic browser responses."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from addon.src.register_discovery import (
    DATA_URL,
    capture_catalog,
    observe_browser_response,
    request_assembly,
)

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
