"""Fixtures that drive a real headless Chrome through the browser recorder."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from cdpify import CdpClient, CdpSession

from uxrec.browser import BrowserRecorder
from uxrec.chrome import launch_chrome
from uxrec.clock import SessionClock
from uxrec.session import SessionPaths, read_jsonl

PAGES = Path(__file__).parent.parent / "pages"


@dataclass
class Recording:
    recorder: BrowserRecorder
    paths: SessionPaths
    tab: str

    @property
    def page(self) -> CdpSession:
        return self.recorder.page_session(self.tab)

    def events(self, *types: str) -> list[dict[str, Any]]:
        records = sorted(read_jsonl(self.paths.events), key=lambda record: record["id"])
        return [record for record in records if not types or record["type"] in types]

    async def wait_for(self, event_type: str, count: int = 1, timeout_s: float = 5.0) -> list[dict]:
        async with asyncio.timeout(timeout_s):
            while len(found := self.events(event_type)) < count:
                await asyncio.sleep(0.05)
        return found

    async def open(self, page: str) -> None:
        before = len(self.events("navigation"))
        await self.recorder.navigate(self.tab, (PAGES / page).as_uri())
        await self.wait_for("navigation", before + 1)
        await asyncio.sleep(0.3)

    async def click(self, x: float, y: float, button: str = "left") -> None:
        for kind in ("mousePressed", "mouseReleased"):
            await self.page.input.dispatch_mouse_event(
                type=kind, x=x, y=y, button=button, click_count=1
            )

    async def press(self, key: str, text: str | None = None) -> None:
        code = {"Enter": 13, "Tab": 9}.get(key, ord(key.upper()) if len(key) == 1 else 0)
        await self.page.input.dispatch_key_event(
            type="keyDown" if text else "rawKeyDown",
            key=key,
            text=text,
            windows_virtual_key_code=code,
        )
        await self.page.input.dispatch_key_event(
            type="keyUp", key=key, windows_virtual_key_code=code
        )

    async def type(self, text: str) -> None:
        for character in text:
            await self.press(character, character)

    async def evaluate(self, expression: str) -> Any:
        result = await self.page.runtime.evaluate(
            expression=expression, return_by_value=True, await_promise=True
        )
        return result.result.value


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def page_servers():
    """Two HTTP servers for the test pages, to build cross-origin frames from."""
    handler = partial(_QuietHandler, directory=str(PAGES))
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), handler) for _ in range(2)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield [server.server_address[1] for server in servers]
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
async def recording(tmp_path: Path):
    chrome = await launch_chrome(headless=True)
    paths = SessionPaths(tmp_path / "session")
    paths.screenshots.mkdir(parents=True)
    try:
        async with CdpClient(chrome.ws_url, default_timeout_seconds=10) as client:
            recorder = BrowserRecorder(client, SessionClock.start(), paths, pointer_hz=0)
            await recorder.start()
            tab = await recorder.wait_for_page()
            try:
                yield Recording(recorder=recorder, paths=paths, tab=tab)
            finally:
                await recorder.stop()
                await client.browser.close()
    finally:
        await chrome.close()
