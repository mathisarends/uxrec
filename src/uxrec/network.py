"""Network metadata from the CDP ``Network`` domain.

One record per request: URL, method, status and timing. Headers and bodies are
never read, so cookies, tokens and form contents stay out of the session folder.
"""

from __future__ import annotations

import logging
from typing import Any

from uxrec.clock import SessionClock
from uxrec.session import JsonlWriter

logger = logging.getLogger(__name__)

_URL_LIMIT = 2000


def _clip_url(url: str) -> str:
    # data: URLs carry their whole payload.
    return url if len(url) <= _URL_LIMIT else url[:_URL_LIMIT] + "…"


class NetworkLog:
    """Assembles ``Network.*`` events into one line per finished request."""

    def __init__(self, writer: JsonlWriter, clock: SessionClock) -> None:
        self._writer = writer
        self._clock = clock
        self._pending: dict[tuple[str, str], dict[str, Any]] = {}
        self._next_id = 1
        # CDP stamps most network events with a monotonic time of unknown origin.
        # requestWillBeSent carries wall time as well, which gives the offset.
        self._monotonic_to_epoch_s: float | None = None

    @property
    def count(self) -> int:
        return self._writer.count

    def handle(self, method: str, params: dict[str, Any], session_id: str, tab: str) -> None:
        handler = _HANDLERS.get(method)
        if handler is None:
            return
        key = (session_id, params.get("requestId", ""))
        handler(self, key, params, tab)

    def close(self) -> None:
        """Write the requests still in flight, marked as incomplete."""
        for record in self._pending.values():
            record["incomplete"] = True
            self._writer.write(record)
        self._pending.clear()

    def _time(self, monotonic_s: float | None) -> int:
        if monotonic_s is None or self._monotonic_to_epoch_s is None:
            return self._clock.now()
        return self._clock.from_epoch_s(monotonic_s + self._monotonic_to_epoch_s)

    def _finish(self, key: tuple[str, str], t_end: int) -> dict[str, Any] | None:
        record = self._pending.pop(key, None)
        if record is None:
            return None
        record["t_end"] = t_end
        record["duration_ms"] = max(0, t_end - record["t"])
        return record

    def _on_request(self, key: tuple[str, str], params: dict[str, Any], tab: str) -> None:
        timestamp, wall_time = params.get("timestamp"), params.get("wallTime")
        if timestamp is not None and wall_time:
            self._monotonic_to_epoch_s = wall_time - timestamp
        t = self._time(timestamp)
        request = params.get("request", {})

        # A redirect reuses the request id: close the hop that was answered with 3xx.
        redirect = params.get("redirectResponse")
        if redirect is not None and (previous := self._finish(key, t)) is not None:
            previous["status"] = redirect.get("status")
            previous["redirected_to"] = _clip_url(request.get("url", ""))
            self._writer.write(previous)

        record: dict[str, Any] = {
            "id": self._next_id,
            "t": t,
            "tab": tab,
            "method": request.get("method", ""),
            "url": _clip_url(request.get("url", "")),
        }
        self._next_id += 1
        if resource_type := params.get("type"):
            record["resource_type"] = resource_type
        if initiator := (params.get("initiator") or {}).get("type"):
            record["initiator"] = initiator
        self._pending[key] = record

    def _on_response(self, key: tuple[str, str], params: dict[str, Any], tab: str) -> None:
        record = self._pending.get(key)
        if record is None:
            return
        response = params.get("response", {})
        record["status"] = response.get("status")
        if mime := response.get("mimeType"):
            record["mime"] = mime
        if protocol := response.get("protocol"):
            record["protocol"] = protocol
        if response.get("fromDiskCache") or response.get("fromPrefetchCache"):
            record["from_cache"] = True
        record["t_response"] = self._time(params.get("timestamp"))

    def _on_served_from_cache(self, key: tuple[str, str], params: dict[str, Any], tab: str) -> None:
        if (record := self._pending.get(key)) is not None:
            record["from_cache"] = True

    def _on_finished(self, key: tuple[str, str], params: dict[str, Any], tab: str) -> None:
        record = self._finish(key, self._time(params.get("timestamp")))
        if record is None:
            return
        if (size := params.get("encodedDataLength")) is not None:
            record["encoded_bytes"] = int(size)
        self._writer.write(record)

    def _on_failed(self, key: tuple[str, str], params: dict[str, Any], tab: str) -> None:
        record = self._finish(key, self._time(params.get("timestamp")))
        if record is None:
            return
        record["error"] = (
            "canceled" if params.get("canceled") else params.get("errorText", "failed")
        )
        if blocked := params.get("blockedReason"):
            record["error"] = f"blocked: {blocked}"
        self._writer.write(record)


_HANDLERS = {
    "Network.requestWillBeSent": NetworkLog._on_request,
    "Network.responseReceived": NetworkLog._on_response,
    "Network.requestServedFromCache": NetworkLog._on_served_from_cache,
    "Network.loadingFinished": NetworkLog._on_finished,
    "Network.loadingFailed": NetworkLog._on_failed,
}
