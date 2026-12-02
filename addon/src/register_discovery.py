"""Opt-in observation of register requests, without retaining private payloads."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs

from .register_audit import discover_assemblies, observe_response

DATA_URL = "https://pnd.cezdistribuce.cz/cezpnd2/external/data"


def request_assembly(url, method, body, meter):
    """Recognize only requests for the selected meter at the known endpoint."""
    if url != DATA_URL or method != "POST" or not isinstance(body, str):
        return None
    try:
        try:
            fields = json.loads(body)
        except ValueError:
            fields = {
                key: values[0]
                for key, values in parse_qs(
                    body, keep_blank_values=True, max_num_fields=32
                ).items()
                if len(values) == 1
            }
        if not isinstance(fields, dict):
            return None
        if str(fields.get("electrometerId")) != str(meter):
            return None
        value = fields.get("idAssembly")
        if type(value) is int:
            return value
        if isinstance(value, str) and value.lstrip("-").isdigit():
            return int(value)
    except (ValueError, TypeError):
        return None
    return None


async def observe_browser_response(response, meter, on_register_payload=None):
    """Return sanitized metadata from an existing browser response or None.

    No network request, login, storage or raw HTTP logging is performed here.
    An explicitly supplied local callback receives verified register payloads.
    Browser or response failures are treated as unknown, not as empty data.
    """
    try:
        if response.status != 200 or response.url != DATA_URL:
            return None
        request = response.request
        assembly_id = request_assembly(
            request.url, request.method, request.post_data, meter
        )
        if assembly_id is None:
            return None
        payload = await response.json()
        if not isinstance(payload, dict):
            return None
        observation = observe_response(assembly_id, payload, meter)
    except Exception:
        return None
    if on_register_payload is not None and discover_assemblies([observation])[
        assembly_id
    ]["register_columns"]:
        on_register_payload(payload)
    return observation


class RegisterDiscovery:
    """Collect only a per-meter catalog, in memory, from observed responses."""

    def __init__(self, meter, on_register_payload=None):
        self._meter = meter
        self._on_register_payload = on_register_payload
        self._catalog = {}

    async def observe(self, response):
        item = await observe_browser_response(
            response, self._meter, self._on_register_payload
        )
        if item is None:
            return
        current = discover_assemblies([item])
        for assembly_id, value in current.items():
            previous = self._catalog.setdefault(
                assembly_id, {"register_columns": False, "has_data": False}
            )
            previous["register_columns"] |= value["register_columns"]
            previous["has_data"] |= value["has_data"]

    def catalog(self):
        return {key: value.copy() for key, value in self._catalog.items()}


async def capture_catalog(
    context: Any,
    meter: str,
    interact: Callable[[], Awaitable[None]],
    on_register_payload: Callable[[dict], None] | None = None,
) -> dict:
    """Observe responses during an explicitly bounded local interaction.

    Attach only to the caller's context. Remove the listener and await
    pending observations before returning. No authentication or navigation.
    """
    discovery = RegisterDiscovery(meter, on_register_payload)
    pending: set[asyncio.Task] = set()
    overflow = False
    failed = False

    def finished(task: asyncio.Task) -> None:
        nonlocal failed
        pending.discard(task)
        if not task.cancelled() and task.exception() is not None:
            failed = True

    def listener(response: Any) -> None:
        nonlocal overflow
        if response.url != DATA_URL or response.status != 200:
            return
        if len(pending) >= 32:
            overflow = True
            return
        task = asyncio.create_task(discovery.observe(response))
        pending.add(task)
        task.add_done_callback(finished)

    context.on("response", listener)
    try:
        await interact()
    finally:
        context.remove_listener("response", listener)
        if pending:
            done, unfinished = await asyncio.wait(list(pending), timeout=10)
            for task in unfinished:
                task.cancel()
            outcomes = await asyncio.gather(
                *done, *unfinished, return_exceptions=True
            )
            if any(isinstance(value, BaseException) for value in outcomes):
                failed = True
            if unfinished:
                overflow = True
    if overflow or failed:
        raise RuntimeError("Incomplete register observation; repeat interaction")
    return discovery.catalog()
