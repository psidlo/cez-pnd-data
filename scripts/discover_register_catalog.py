"""Local interactive PND assembly observation; no credentials or captures saved."""

from __future__ import annotations

import asyncio
import json
from getpass import getpass

from addon.src.register_discovery import capture_catalog

PORTAL = "https://pnd.cezdistribuce.cz/cezpnd2"


async def collect(meter: str) -> dict:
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

            return await capture_catalog(context, meter, interact)
        finally:
            await browser.close()


def main() -> int:
    try:
        meter = getpass("Meter identifier (local only): ").strip()
        if not meter:
            raise ValueError("Missing meter")
        catalog = asyncio.run(collect(meter))
    except (Exception, KeyboardInterrupt) as exc:
        # Never include arbitrary browser exception messages in output.
        print(json.dumps({"status": "ERROR", "type": type(exc).__name__}))
        return 1
    print(
        json.dumps(
            {
                "status": "OBSERVED" if catalog else "NO_MATCHING_RESPONSES",
                "assemblies": catalog,
                "complete_server_catalog": False,
            },
            indent=2,
        )
    )
    return 0 if catalog else 2


if __name__ == "__main__":
    raise SystemExit(main())
