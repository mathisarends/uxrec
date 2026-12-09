import time

from uxrec.clock import SessionClock


def test_page_and_cdp_timestamps_map_onto_session_time():
    clock = SessionClock(wall_ms=1_000_000.0, perf_ns=0)

    assert clock.from_epoch_ms(1_083_412.4) == 83_412
    assert clock.from_epoch_s(1_000.5) == 500


def test_now_advances_from_zero():
    clock = SessionClock.start()
    first = clock.now()
    time.sleep(0.02)

    assert 0 <= first < 15
    assert clock.now() - first >= 15


def test_both_clocks_agree_at_session_start():
    clock = SessionClock.start()

    assert abs(clock.from_epoch_ms(time.time() * 1000) - clock.now()) < 50
