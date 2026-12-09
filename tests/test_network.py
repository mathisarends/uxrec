import pytest

from uxrec.clock import SessionClock
from uxrec.network import NetworkLog
from uxrec.session import JsonlWriter, read_jsonl

# CDP monotonic time 500.0 s corresponds to session time 1000 ms.
WALL_S = 1_000.0
CLOCK = SessionClock(wall_ms=(WALL_S - 1.0) * 1000, perf_ns=0)


@pytest.fixture
def log(tmp_path):
    writer = JsonlWriter(tmp_path / "network.jsonl")
    yield NetworkLog(writer, CLOCK)
    writer.close()


def request(request_id="1", url="https://app.example/api/cart", monotonic=500.0, **extra):
    return {
        "requestId": request_id,
        "timestamp": monotonic,
        "wallTime": WALL_S + (monotonic - 500.0),
        "type": "XHR",
        "initiator": {"type": "script"},
        "request": {"method": "POST", "url": url, "headers": {"Cookie": "session=secret"}},
    } | extra


def records(log):
    return list(read_jsonl(log._writer.path))


def test_finished_request_becomes_one_line_of_metadata(log):
    log.handle("Network.requestWillBeSent", request(), "S1", "T1")
    log.handle(
        "Network.responseReceived",
        {
            "requestId": "1",
            "timestamp": 500.2,
            "response": {"status": 201, "mimeType": "application/json", "protocol": "h2"},
        },
        "S1",
        "T1",
    )
    log.handle(
        "Network.loadingFinished",
        {"requestId": "1", "timestamp": 500.25, "encodedDataLength": 1832},
        "S1",
        "T1",
    )

    assert records(log) == [
        {
            "id": 1,
            "t": 1000,
            "tab": "T1",
            "method": "POST",
            "url": "https://app.example/api/cart",
            "resource_type": "XHR",
            "initiator": "script",
            "status": 201,
            "mime": "application/json",
            "protocol": "h2",
            "t_response": 1200,
            "t_end": 1250,
            "duration_ms": 250,
            "encoded_bytes": 1832,
        }
    ]


def test_headers_and_bodies_are_never_written(log):
    log.handle("Network.requestWillBeSent", request(postData="iban=DE89"), "S1", "T1")
    log.handle("Network.loadingFinished", {"requestId": "1", "timestamp": 500.1}, "S1", "T1")

    text = log._writer.path.read_text(encoding="utf-8")
    assert "secret" not in text and "DE89" not in text


def test_redirect_hops_are_separate_lines(log):
    log.handle("Network.requestWillBeSent", request(url="http://app.example/"), "S1", "T1")
    log.handle(
        "Network.requestWillBeSent",
        request(url="https://app.example/", monotonic=500.1, redirectResponse={"status": 301}),
        "S1",
        "T1",
    )
    log.handle("Network.loadingFinished", {"requestId": "1", "timestamp": 500.3}, "S1", "T1")

    hop, final = records(log)
    assert (hop["status"], hop["redirected_to"]) == (301, "https://app.example/")
    assert (final["url"], final["t"], final["t_end"]) == ("https://app.example/", 1100, 1300)


def test_failed_request_records_the_error(log):
    log.handle("Network.requestWillBeSent", request(), "S1", "T1")
    log.handle(
        "Network.loadingFailed",
        {"requestId": "1", "timestamp": 500.5, "errorText": "net::ERR_CONNECTION_REFUSED"},
        "S1",
        "T1",
    )

    (record,) = records(log)
    assert record["error"] == "net::ERR_CONNECTION_REFUSED"
    assert "status" not in record


def test_same_request_id_in_two_targets_does_not_collide(log):
    log.handle("Network.requestWillBeSent", request(url="https://a.example/"), "S1", "T1")
    log.handle("Network.requestWillBeSent", request(url="https://b.example/"), "S2", "T2")
    log.handle("Network.loadingFinished", {"requestId": "1", "timestamp": 500.1}, "S2", "T2")
    log.handle("Network.loadingFinished", {"requestId": "1", "timestamp": 500.2}, "S1", "T1")

    assert [(r["tab"], r["url"]) for r in records(log)] == [
        ("T2", "https://b.example/"),
        ("T1", "https://a.example/"),
    ]


def test_requests_in_flight_at_stop_are_written_as_incomplete(log):
    log.handle("Network.requestWillBeSent", request(), "S1", "T1")

    log.close()

    (record,) = records(log)
    assert record["incomplete"] is True
    assert "t_end" not in record


def test_data_urls_are_clipped(log):
    log.handle(
        "Network.requestWillBeSent", request(url="data:image/png;base64," + "A" * 9000), "S1", "T1"
    )
    log.handle("Network.loadingFinished", {"requestId": "1", "timestamp": 500.1}, "S1", "T1")

    assert len(records(log)[0]["url"]) < 2100
