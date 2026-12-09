"""Recording what happens in Chrome over CDP.

The recorder attaches to every tab, popup and iframe, injects the page listener
into each new document and turns what it reports into ``events.jsonl`` lines,
screenshots and ``network.jsonl`` lines. It is the only writer of event data.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cdpify import CdpClient, CDPError, CdpSession

from uxrec.clock import SessionClock
from uxrec.listener import BINDING_NAME, WORLD_NAME, listener_source
from uxrec.network import NetworkLog
from uxrec.session import JsonlWriter, SessionPaths

logger = logging.getLogger(__name__)

SYNC_MARKER_COLOR = "#ff00ff"
SYNC_MARKER_HOLD_MS = 300

_SCREENSHOT_EVENTS = frozenset({"click", "contextmenu", "submit"})
_MODIFIER_KEYS = frozenset({"Shift", "Control", "Alt", "Meta", "AltGraph", "CapsLock"})
_TYPING_PAUSE_MS = 2000
_MAX_PENDING_SCREENSHOTS = 3
_SCREENSHOT_TIMEOUT_S = 5.0
_LOAD_TIMEOUT_S = 5.0
_OFFSET_TIMEOUT_S = 0.5
_SYNC_MARKER_TIMEOUT_S = 5.0

# The sync marker: a short full-viewport flash before the first task. Its frame
# in the video gives the offset between session time and video time.
#
# The flash is the page's reaction to a mouse press the recorder sends, stamped
# with the time of that press. It therefore takes the same way to the screen as
# the visible effect of a participant's click, and the offset holds for both.
_ARM_SYNC_MARKER_JS = f"""
(() => {{
  globalThis.__uxrecSyncMarker = new Promise((resolve) => {{
    addEventListener('mousedown', (event) => {{
      const overlay = document.createElement('div');
      overlay.style.cssText =
        'position:fixed;inset:0;z-index:2147483647;pointer-events:none;background:{SYNC_MARKER_COLOR}';
      document.documentElement.appendChild(overlay);
      setTimeout(() => {{
        overlay.remove();
        resolve(performance.timeOrigin + event.timeStamp);
      }}, {SYNC_MARKER_HOLD_MS});
    }}, {{ once: true, capture: true }});
  }});
}})()
"""
_AWAIT_SYNC_MARKER_JS = "globalThis.__uxrecSyncMarker"


class BrowserError(Exception):
    """The browser did not do what the recorder asked for."""


@dataclass(slots=True, eq=False)
class _Tab:
    """What the recorder knows about one browser tab."""

    label: str = ""
    """``T1``, ``T2``, ... in the order the tabs appeared."""
    url: str = ""
    viewport: dict[str, Any] | None = None
    last_key_t: int = -(10**9)


@dataclass(slots=True, eq=False)
class _Target:
    """One attached CDP target: a tab, a page in it, or an out-of-process iframe."""

    session: CdpSession
    target_id: str
    kind: str
    tab: _Tab
    parent: _Target | None = None
    hidden: bool = False
    """A prerendered page: loaded, but not what the participant sees yet."""
    url: str = ""
    main_frame_id: str = ""
    recorder_navigation: bool = False
    contexts: dict[int, str] = field(default_factory=dict)
    """Listener execution contexts and the frame each one belongs to."""
    load_waiters: list[asyncio.Future[None]] = field(default_factory=list)
    pending_screenshots: int = 0

    @property
    def page(self) -> _Target:
        """The page this target is drawn in."""
        target = self
        while target.kind != "page" and target.parent is not None:
            target = target.parent
        return target


class BrowserRecorder:
    def __init__(
        self,
        client: CdpClient,
        clock: SessionClock,
        paths: SessionPaths,
        *,
        pointer_hz: float = 0.0,
        screenshots: bool = True,
        screenshot_format: str = "png",
        network: bool = True,
    ) -> None:
        self._client = client
        self._clock = clock
        self._paths = paths
        self._listener = listener_source(pointer_hz=pointer_hz)
        self._screenshots = screenshots
        self._screenshot_format = screenshot_format
        self._events = JsonlWriter(paths.events)
        self._network_writer = JsonlWriter(paths.network) if network else None
        self._network = NetworkLog(self._network_writer, clock) if self._network_writer else None

        self._targets: dict[str, _Target] = {}
        self._tabs: list[_Tab] = []
        self._next_event_id = 1
        self._screenshot_count = 0
        self._tasks: set[asyncio.Task[None]] = set()
        self._stream = None
        self._pump: asyncio.Task[None] | None = None
        self._page_attached = asyncio.Event()
        self._muted_tab: _Tab | None = None
        self.closed = asyncio.Event()
        """Set when the connection to Chrome ends, for whatever reason."""

    # --- Lifecycle ------------------------------------------------------------------

    async def start(self) -> None:
        self._stream = self._client.listen_all_raw()
        self._pump = asyncio.create_task(self._run(), name="uxrec-events")
        # Tabs are attached first and pages below them, so a tab keeps its label
        # when Chrome swaps the page inside it (prerender activation).
        await self._auto_attach(self._client, [{"type": "tab"}])

    async def stop(self) -> None:
        if self._stream is not None:
            await self._stream.aclose()
        if self._pump is not None:
            await asyncio.gather(self._pump, return_exceptions=True)
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=_SCREENSHOT_TIMEOUT_S)
        for task in self._tasks:
            task.cancel()
        if self._network is not None:
            self._network.close()
        if self._network_writer is not None:
            self._network_writer.close()
        self._events.close()

    @property
    def counts(self) -> dict[str, int]:
        return {
            "events": self._events.count,
            "network": self._network.count if self._network else 0,
            "screenshots": self._screenshot_count,
        }

    # --- What the session recorder drives -------------------------------------------

    async def wait_for_page(self, timeout_s: float = 15.0) -> str:
        """The label of the first tab, once its page is attached."""
        try:
            await asyncio.wait_for(self._page_attached.wait(), timeout_s)
        except TimeoutError as error:
            raise BrowserError("no browser tab appeared") from error
        return self._tabs[0].label

    def page_session(self, tab: str) -> CdpSession:
        """The CDP session of the page shown in a tab."""
        return self._page_of(tab).session

    async def navigate(self, tab: str, url: str) -> None:
        """Open the start page. The resulting navigation is not the participant's."""
        page = self._page_of(tab)
        page.recorder_navigation = True
        result = await page.session.page.navigate(url=url)
        if result.error_text:
            page.recorder_navigation = False
            raise BrowserError(f"could not open {url}: {result.error_text}")

    async def flash_sync_marker(self, tab: str) -> int:
        """Flash the sync marker and return the session time at which it was triggered."""
        page = self._page_of(tab)
        session = page.session
        # The press that triggers the flash is the recorder's, not the participant's.
        self._muted_tab = page.tab
        try:
            async with asyncio.timeout(_SYNC_MARKER_TIMEOUT_S):
                await session.page.bring_to_front()
                await session.runtime.evaluate(expression=_ARM_SYNC_MARKER_JS)
                for kind in ("mousePressed", "mouseReleased"):
                    await session.input.dispatch_mouse_event(
                        type=kind, x=10, y=10, button="left", click_count=1
                    )
                result = await session.runtime.evaluate(
                    expression=_AWAIT_SYNC_MARKER_JS, await_promise=True, return_by_value=True
                )
        except (CDPError, TimeoutError) as error:
            raise BrowserError(f"the sync marker could not be shown: {error}") from error
        finally:
            self._muted_tab = None
        if result.exception_details is not None or result.result.value is None:
            raise BrowserError("the sync marker could not be shown")
        t = self._clock.from_epoch_ms(float(result.result.value))
        self._write_event({"id": self._new_id(), "t": t, "type": "sync_marker", "tab": tab})
        return t

    def _page_of(self, tab: str) -> _Target:
        for target in self._targets.values():
            if target.kind == "page" and target.tab.label == tab and not target.hidden:
                return target
        raise BrowserError(f"tab {tab} has no page")

    # --- Event pump -----------------------------------------------------------------

    async def _run(self) -> None:
        assert self._stream is not None
        try:
            async for event in self._stream:
                try:
                    await self._dispatch(event.method, event.params, event.session_id)
                except Exception:
                    logger.exception("failed to handle %s", event.method)
        except CDPError as error:
            logger.info("event stream ended: %s", error)
        finally:
            self.closed.set()

    async def _dispatch(self, method: str, params: dict[str, Any], session_id: str | None) -> None:
        if method == "Target.attachedToTarget":
            self._on_attached(params, session_id)
            return
        if method == "Target.detachedFromTarget":
            self._on_detached(params)
            return
        target = self._targets.get(session_id or "")
        if target is None:
            return

        if method == "Runtime.bindingCalled":
            await self._on_binding(target, params)
        elif method == "Runtime.executionContextCreated":
            context = params["context"]
            if context.get("name") == WORLD_NAME:
                frame_id = (context.get("auxData") or {}).get("frameId")
                if frame_id:
                    target.contexts[context["id"]] = frame_id
        elif method == "Runtime.executionContextDestroyed":
            target.contexts.pop(params.get("executionContextId"), None)
        elif method == "Runtime.executionContextsCleared":
            target.contexts.clear()
        elif method == "Page.frameNavigated":
            self._on_frame_navigated(target, params)
        elif method == "Page.navigatedWithinDocument":
            self._on_same_document_navigation(target, params)
        elif method == "Page.loadEventFired":
            waiters, target.load_waiters = target.load_waiters, []
            for waiter in waiters:
                if not waiter.done():
                    waiter.set_result(None)
        elif method.startswith("Network.") and self._network is not None:
            self._network.handle(method, params, session_id or "", target.tab.label)

    # --- Targets --------------------------------------------------------------------

    async def _auto_attach(self, executor: Any, filters: list[dict[str, Any]]) -> None:
        # New targets wait for the debugger, so the listener is in place before
        # their first document runs.
        await executor.execute(
            "Target.setAutoAttach",
            {
                "autoAttach": True,
                "waitForDebuggerOnStart": True,
                "flatten": True,
                "filter": filters,
            },
        )

    def _on_attached(self, params: dict[str, Any], parent_session_id: str | None) -> None:
        info = params["targetInfo"]
        kind = info.get("type", "")
        session = self._client.bind_session(params["sessionId"])
        parent = self._targets.get(parent_session_id or "")

        if kind == "tab":
            # Chrome also wraps things nobody sees in tab targets (extension
            # background pages); a tab counts once a page shows up in it.
            target = _Target(session=session, target_id=info["targetId"], kind=kind, tab=_Tab())
            self._targets[session.session_id] = target
            self._spawn(self._setup_tab(target))
            return

        if parent is None or kind not in ("page", "iframe"):
            # Not something the participant interacts with; let it run and ignore it.
            self._spawn(self._release(session))
            return

        target = _Target(
            session=session,
            target_id=info["targetId"],
            kind=kind,
            tab=parent.tab,
            parent=parent,
            hidden=kind == "page" and info.get("subtype") == "prerender",
            url=info.get("url", ""),
            main_frame_id=info["targetId"],
        )
        self._targets[session.session_id] = target
        if kind == "page" and not target.tab.label:
            self._open_tab(target.tab, info)
        self._spawn(self._setup_document_target(target))

    def _on_detached(self, params: dict[str, Any]) -> None:
        target = self._targets.pop(params.get("sessionId", ""), None)
        if target is None:
            return
        for waiter in target.load_waiters:
            if not waiter.done():
                waiter.cancel()
        if target.kind == "tab" and target.tab.label:
            self._write_event(
                {
                    "id": self._new_id(),
                    "t": self._clock.now(),
                    "type": "tab_close",
                    "tab": target.tab.label,
                }
            )
        elif target.kind == "page" and not target.hidden:
            self._activate_prerendered_page(target.tab)

    def _activate_prerendered_page(self, tab: _Tab) -> None:
        """A prerendered page took over the tab: the participant now sees it."""
        for target in self._targets.values():
            if target.kind == "page" and target.tab is tab and target.hidden:
                target.hidden = False
                self._record_navigation(target, target.url, same_document=False)
                return

    def _open_tab(self, tab: _Tab, info: dict[str, Any]) -> None:
        tab.label = f"T{len(self._tabs) + 1}"
        tab.url = info.get("url", "")
        self._tabs.append(tab)
        record: dict[str, Any] = {
            "id": self._new_id(),
            "t": self._clock.now(),
            "type": "tab_open",
            "tab": tab.label,
        }
        if tab.url:
            record["url"] = tab.url
        self._write_event(record)

    async def _setup_tab(self, target: _Target) -> None:
        try:
            await self._auto_attach(target.session, [{"type": "page"}])
        except CDPError as error:
            logger.warning("could not attach to the pages of %s: %s", target.tab.label, error)
        await self._release(target.session)

    async def _setup_document_target(self, target: _Target) -> None:
        session = target.session
        try:
            await session.page.enable()
            # Runtime events tell which frame a listener context belongs to.
            await session.runtime.enable()
            await session.runtime.add_binding(name=BINDING_NAME, execution_context_name=WORLD_NAME)
            await session.page.add_script_to_evaluate_on_new_document(
                source=self._listener, world_name=WORLD_NAME, run_immediately=True
            )
            if self._network is not None:
                await session.network.enable()
            await self._auto_attach(session, [{"type": "iframe"}])
        except CDPError as error:
            logger.warning("could not set up %s target %s: %s", target.kind, target.url, error)
        await self._release(session)
        if target.kind == "page" and not target.hidden:
            await self._read_viewport(target)
            self._page_attached.set()

    async def _read_viewport(self, page: _Target) -> None:
        """Learn the viewport before the listener reports it with its first event."""
        try:
            result = await page.session.runtime.evaluate(
                expression="[innerWidth, innerHeight, devicePixelRatio]", return_by_value=True
            )
        except CDPError:
            return
        if page.tab.viewport is None and isinstance(result.result.value, list):
            width, height, dpr = result.result.value
            page.tab.viewport = {"w": width, "h": height}
            if dpr != 1:
                page.tab.viewport["dpr"] = dpr

    async def _release(self, session: CdpSession) -> None:
        try:
            await session.runtime.run_if_waiting_for_debugger()
        except CDPError:
            pass

    # --- Page events ----------------------------------------------------------------

    async def _on_binding(self, target: _Target, params: dict[str, Any]) -> None:
        if params.get("name") != BINDING_NAME or target.tab is self._muted_tab:
            return
        payload: dict[str, Any] = json.loads(params["payload"])
        event_type = payload.pop("type")
        tab = target.tab
        is_top = bool(payload.pop("top", False))
        frame_local = bool(payload.pop("local", False))
        url = payload.pop("url", "")
        width, height, dpr = payload.pop("vw", None), payload.pop("vh", None), payload.pop("dpr", 1)
        hint = payload.pop("target", None)

        record: dict[str, Any] = {
            "id": self._new_id(),
            "t": self._clock.from_epoch_ms(float(payload.pop("ts"))),
            "type": event_type,
        }

        if width is not None and height is not None:
            tab.viewport = {"w": width, "h": height}
            if dpr != 1:
                tab.viewport["dpr"] = dpr
        if is_top:
            tab.url = url

        if frame_local and "x" in payload:
            # The listener sits behind a cross-origin frame boundary and could not
            # translate its coordinates into the top-level viewport.
            offset = await self._frame_offset(target, params.get("executionContextId"))
            if offset is None:
                record["frame_local"] = True
            else:
                payload["x"] = round(payload["x"] + offset[0])
                payload["y"] = round(payload["y"] + offset[1])

        record.update(payload)
        record["tab"] = tab.label
        record["url"] = tab.url or url
        if not is_top:
            record["frame_url"] = url
        if tab.viewport is not None:
            record["viewport"] = dict(tab.viewport)
        if hint is not None:
            record["target"] = hint

        if self._wants_screenshot(record, tab):
            self._request_screenshot(target.page, record)
        self._write_event(record)

    def _wants_screenshot(self, record: dict[str, Any], tab: _Tab) -> bool:
        event_type = record["type"]
        if event_type in _SCREENSHOT_EVENTS:
            return True
        if event_type != "key" or record.get("repeat") or record.get("key") in _MODIFIER_KEYS:
            return False
        # Typing is one action: the screenshot belongs to its first key. Enter
        # usually commits something and gets its own.
        starts_typing = record["t"] - tab.last_key_t > _TYPING_PAUSE_MS
        tab.last_key_t = record["t"]
        return starts_typing or record.get("key") == "Enter"

    async def _frame_offset(
        self, target: _Target, context_id: int | None
    ) -> tuple[float, float] | None:
        """Where a frame's viewport sits in the top-level viewport."""
        frame_id = target.contexts.get(context_id) if context_id is not None else None
        if frame_id is None:
            return None
        x = y = 0.0
        try:
            async with asyncio.timeout(_OFFSET_TIMEOUT_S):
                while True:
                    if frame_id == target.main_frame_id:
                        if target.kind == "page" or target.parent is None:
                            return x, y
                        # The frame is the root of an out-of-process iframe; its
                        # owner element lives in the target that embeds it.
                        target = target.parent
                    owner = await target.session.dom.get_frame_owner(frame_id=frame_id)
                    box = await target.session.dom.get_box_model(
                        backend_node_id=owner.backend_node_id
                    )
                    content = box.model.content
                    # Box-model quads are relative to the viewport of this target's root frame.
                    x += min(content[0::2])
                    y += min(content[1::2])
                    frame_id = target.main_frame_id
        except (CDPError, TimeoutError) as error:
            logger.debug("could not resolve frame offset: %s", error)
            return None

    # --- Navigation -----------------------------------------------------------------

    def _on_frame_navigated(self, target: _Target, params: dict[str, Any]) -> None:
        frame = params["frame"]
        if target.kind != "page" or frame.get("parentId"):
            return
        target.main_frame_id = frame["id"]
        target.url = frame.get("url", "") + frame.get("urlFragment", "")
        if not target.hidden:
            self._record_navigation(target, target.url, same_document=False)

    def _on_same_document_navigation(self, target: _Target, params: dict[str, Any]) -> None:
        if target.kind != "page" or params.get("frameId") != target.main_frame_id:
            return
        target.url = params.get("url", "")
        if not target.hidden:
            self._record_navigation(target, target.url, same_document=True)

    def _record_navigation(self, page: _Target, url: str, *, same_document: bool) -> None:
        tab = page.tab
        tab.url = url
        record: dict[str, Any] = {
            "id": self._new_id(),
            "t": self._clock.now(),
            "type": "navigation",
            "tab": tab.label,
            "url": url,
        }
        if same_document:
            record["same_document"] = True
        elif page.recorder_navigation:
            page.recorder_navigation = False
            record["initiator"] = "recorder"
        if tab.viewport is not None:
            record["viewport"] = dict(tab.viewport)
        self._request_screenshot(page, record, after_load=not same_document)
        self._write_event(record)

    # --- Screenshots ----------------------------------------------------------------

    def _request_screenshot(
        self, page: _Target, record: dict[str, Any], *, after_load: bool = False
    ) -> None:
        if not self._screenshots or page.pending_screenshots >= _MAX_PENDING_SCREENSHOTS:
            return
        extension = "jpg" if self._screenshot_format == "jpeg" else self._screenshot_format
        path = self._paths.screenshot(record["id"], extension)
        # The line is written before the image exists, so a crash keeps the event.
        record["screenshot"] = self._paths.relative(path)
        page.pending_screenshots += 1
        self._spawn(self._capture(page, path, after_load))

    async def _capture(self, page: _Target, path: Path, after_load: bool) -> None:
        try:
            if after_load:
                # A screenshot of a page that has not rendered yet shows nothing.
                waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                page.load_waiters.append(waiter)
                try:
                    await asyncio.wait_for(waiter, _LOAD_TIMEOUT_S)
                except (TimeoutError, asyncio.CancelledError):
                    pass
            async with asyncio.timeout(_SCREENSHOT_TIMEOUT_S):
                result = await page.session.page.capture_screenshot(
                    format=self._screenshot_format,  # type: ignore[arg-type]
                    quality=None if self._screenshot_format == "png" else 80,
                    optimize_for_speed=True,
                )
            await asyncio.to_thread(path.write_bytes, base64.b64decode(result.data))
            self._screenshot_count += 1
        except (CDPError, TimeoutError) as error:
            logger.warning("screenshot %s failed: %s", path.name, error)
        finally:
            page.pending_screenshots -= 1

    # --- Helpers --------------------------------------------------------------------

    def _new_id(self) -> int:
        event_id = self._next_event_id
        self._next_event_id += 1
        return event_id

    def _write_event(self, record: dict[str, Any]) -> None:
        try:
            self._events.write(record)
        except ValueError:
            logger.debug("dropped %s event after stop", record.get("type"))

    def _spawn(self, coroutine: Any) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("background task failed", exc_info=error)
