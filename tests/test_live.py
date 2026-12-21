import json
from types import SimpleNamespace

from hominfer.domain import live
from hominfer.services.live import LiveSeries


def test_point_needs_a_previous_read_and_handles_resets():
    assert live.point(10, None, {"prompt": 5}, 1) is None
    assert live.point(10, {"prompt": 100, "generated": 50, "cached": 80}, {"prompt": 300, "generated": 70, "cached": 230,
                                                                          "running": 2.0}, 2) == [10, 10.0, 100.0, 75.0, 2]
    assert live.point(10, {"generated": 500}, {"generated": 40}, 1) == [10, 40.0, None, None, None]


def series(texts, states, **metrics):
    eng = {"metrics": {"path": "/m", "show": [{"label": "A", "value": "g"}],
                       "usage": {"generated": "g", "prompt": "p"}, "sessions": {"running": "r"}} | metrics}
    reg = SimpleNamespace(models={"m": {"port": 1, "engine_id": "e"}, "x": {"port": 2, "engine_id": "plain"}},
                          engines={"e": eng, "plain": {}})
    clock = iter(range(100, 200))
    return LiveSeries(reg, lambda: states, fetch=lambda port, path: next(texts), clock=lambda: next(clock))


def test_samples_ready_models_with_usage_and_forgets_stopped_ones():
    states = {"m": {"state": "ready"}, "x": {"state": "ready"}}
    s = series(iter(["g 10\np 100\nr 1\n", "g 40\np 400\nr 2\n"]), states)
    s.sample()
    s.sample()
    assert s.since(0) == {"points": {"m": [[101, 30.0, 300.0, None, 2]]},
                          "totals": {"m": {"generated": 40, "prompt": 400, "running": 2}}}
    assert s.since(101)["points"] == {"m": []}
    states["m"] = {"state": "stopped"}
    s.sample()
    assert s.since(0) == {"points": {}, "totals": {}}


def test_a_failed_read_keeps_the_previous_one():
    states = {"m": {"state": "ready"}}
    s = series(iter(["g 10\np 1\n", None, "g 30\np 1\n"]), states)
    for _ in range(3):
        s.sample()
    assert s.since(0)["points"]["m"] == [[102, 10.0, 0.0, None, None]]


SLOTS = {"path": "/s", "busy": "busy", "generated": "next.0.n"}


def slots(*counts):
    return json.dumps([{"busy": n is not None, "next": [{"n": n or 7}]} for n in counts] + [{"busy": True}])


def test_unfinished_requests_count_in_the_live_rate():
    reads = ["g 100\n", slots(None), "g 100\n", slots(30, 20), "g 100\n", slots(60, 40),
             "g 100\n", slots(None, 50),           # the first request ended between the two reads
             "g 170\n", slots(None, 60),           # its 70 tokens are now in the counter
             "g 170\n", None,                      # slots unreadable: no point, the next one spans 2 s
             "g 170\n", slots(None, 100),
             "g 0\n", slots(5)]                    # engine restarted
    s = series(iter(reads), {"m": {"state": "ready"}}, in_flight=SLOTS)
    for _ in range(8):
        s.sample()
    assert [p[1] for p in s.since(0)["points"]["m"]] == [50.0, 50.0, 0.0, 30.0, 20.0, 5.0]
