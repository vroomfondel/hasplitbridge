"""Tests of the traffic counters and the statistics lines."""

import threading

from hasplitbridge.stats import MAIN
from hasplitbridge.stats import Metric
from hasplitbridge.stats import TrafficCounters
from hasplitbridge.stats import main_summary
from hasplitbridge.stats import satellite_summary


def test_take_returns_the_counts_and_resets_them() -> None:
    counters = TrafficCounters()
    counters.add(Metric.state_events)
    counters.add(Metric.state_events, amount=2)
    counters.add(Metric.published, "example")
    first = counters.take()
    assert first.get(Metric.state_events) == 3
    assert first.get(Metric.published, "example") == 1
    assert first.get(Metric.published) == 0
    assert counters.take().get(Metric.state_events, MAIN) == 0


def test_concurrent_adds_are_not_lost() -> None:
    counters = TrafficCounters()

    def work() -> None:
        for _ in range(10_000):
            counters.add(Metric.messages_in, "example")

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert counters.take().get(Metric.messages_in, "example") == 40_000


def test_summaries_name_every_counter() -> None:
    counters = TrafficCounters()
    counters.add(Metric.state_events, amount=7)
    counters.add(Metric.granted_state_events, amount=2)
    counters.add(Metric.service_calls)
    counters.add(Metric.messages_in, "example", 3)
    counters.add(Metric.unconfirmed, "example")
    counters.add(Metric.presence_forwarded, "example")
    snapshot = counters.take()
    assert main_summary(snapshot, 300.4, False) == (
        "stats 300 s: main instance NOT connected; read 7 state event(s) (2 granted), 0 registry event(s); "
        "wrote 1 service call(s) (0 failed), 0 registry reload(s)"
    )
    assert satellite_summary(snapshot, "example", 300.0, True) == (
        "stats 300 s: satellite example broker connected; read 3 message(s) (0 dropped); "
        "wrote 0 message(s) (1 unconfirmed), 0 unchanged skipped; commands 0 executed, 0 rejected, 0 failed; "
        "presence 1 forwarded, 0 rejected, 0 failed"
    )
