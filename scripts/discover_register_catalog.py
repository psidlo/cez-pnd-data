"""Local interactive PND observation with optional private register export."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from getpass import getpass
from pathlib import Path
from zoneinfo import ZoneInfo

from addon.src.register_audit import snapshots
from addon.src.register_discovery import capture_catalog

PORTAL = "https://pnd.cezdistribuce.cz/cezpnd2"


class RegisterExport:
    """Retain only accepted register snapshots, never raw response bodies."""

    def __init__(self, meter: str, timezone_name: str):
        self.meter = meter
        self.zone = ZoneInfo(timezone_name)
        self.records = {}

    def observe(self, payload):
        for record in snapshots([payload], self.meter, self.zone):
            previous = self.records.get(record.end)
            if previous is not None and previous != record:
                raise ValueError("Conflicting register snapshots")
            self.records[record.end] = record

    def payload(self):
        names = [
            "Datum",
            f"+E_NT/{self.meter}",
            f"+E_VT/{self.meter}",
            f"+E/{self.meter}",
        ]
        rows = []
        for record in sorted(self.records.values(), key=lambda item: item.end):
            rows.append(
                {
                    "0": {"v": record.end.astimezone(self.zone).strftime("%d.%m.%Y %H:%M")},
                    "1": {"v": str(record.nt), "s": 32},
                    "2": {"v": str(record.vt), "s": 32},
                    "3": {"v": str(record.total), "s": 32},
                }
            )
        return {
            "hasData": bool(rows),
            "columns": [
                {"id": str(index), "name": name} for index, name in enumerate(names)
            ],
            "values": rows,
        }


def export_path(path: Path) -> Path:
    """Require a new destination outside this repository."""
    parent = path.parent.resolve(strict=True)
    target = parent / path.name
    repository = Path(__file__).resolve().parents[1]
    if repository == target or repository in target.parents:
        raise ValueError("Export must be outside the repository")
    if target.exists() or target.is_symlink():
        raise FileExistsError("Export destination already exists")
    return target


def write_export(path: Path, records: RegisterExport) -> None:
    if not records.records:
        raise ValueError("No valid register snapshots")
    target = export_path(path)
    encoded = json.dumps(records.payload(), indent=2, allow_nan=False) + "\n"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(encoded)


async def collect(meter: str, records: RegisterExport | None = None) -> dict:
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=False)
        try:
            context = await browser.new_context()
            page = await context.new_page()
            await page.goto(PORTAL, wait_until="domcontentloaded")
            await asyncio.to_thread(
                input,
                "Log in manually, select your meter, then press Enter here: ",
            )

            async def interact():
                await asyncio.to_thread(
                    input,
                    "Open the available register views, run the queries, "
                    "wait for results, then press Enter here: ",
                )

            return await capture_catalog(
                context, meter, interact, records.observe if records else None
            )
        finally:
            await browser.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-registers", type=Path)
    parser.add_argument("--timezone", default="Europe/Prague")
    args = parser.parse_args(argv)
    try:
        if args.export_registers is not None:
            export_path(args.export_registers)
        meter = getpass("Meter identifier (local only): ").strip()
        if not meter:
            raise ValueError("Missing meter")
        records = (
            RegisterExport(meter, args.timezone)
            if args.export_registers is not None
            else None
        )
        catalog = asyncio.run(collect(meter, records))
        if records is not None and records.records:
            write_export(args.export_registers, records)
    except (Exception, KeyboardInterrupt) as exc:
        # Never include arbitrary browser exception messages in output.
        print(json.dumps({"status": "ERROR", "type": type(exc).__name__}))
        return 1
    result = {
        "status": "OBSERVED" if catalog else "NO_MATCHING_RESPONSES",
        "assemblies": catalog,
        "complete_server_catalog": False,
    }
    if records is not None:
        result["exported_snapshot_count"] = len(records.records)
        if not records.records:
            result["status"] = "NO_VALID_REGISTERS"
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "OBSERVED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
