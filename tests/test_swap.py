from types import SimpleNamespace

import pytest

from hominfer.errors import LaunchError, NoVram
from hominfer.services.swap import Swapper


class FakeSupervisor:
    """Models are "up" (pids) or not; a start is ready after `load` polls, a stop takes one poll."""

    def __init__(self, up, on_gpu, load=2, no_vram=0, dies=False):
        self.up, self.on_gpu, self.load, self.no_vram, self.dies = set(up), set(on_gpu), load, no_vram, dies
        self.loading, self.stopping, self.calls, self.opts = {}, set(), [], {}
        self.snapshot = {}

    def poll(self):
        self.up -= self.stopping
        self.stopping = set()
        for mid in list(self.loading):
            self.loading[mid] -= 1
        self.snapshot = {"models": {mid: self._view(mid) for mid in ("llm", "img", "embed")}}

    def _view(self, mid):
        if self.dies and mid in self.loading and self.loading[mid] <= 0:
            return {"pids": [], "on_gpu": False, "managed": False, "state": "error", "error": "boom",
                    "opts": None}
        state = "starting" if self.loading.get(mid, 0) > 0 else "ready" if mid in self.up else "stopped"
        return {"pids": [1] if mid in self.up else [], "on_gpu": mid in self.on_gpu, "state": state, "error": None,
                "managed": mid in self.up, "opts": self.opts.get(mid)}

    def stop(self, mid):
        self.calls.append(("stop", mid))
        self.stopping.add(mid)

    def start(self, mid, opts):
        self.calls.append(("start", mid))
        if self.no_vram:
            self.no_vram -= 1
            raise NoVram("no vram")
        self.up.add(mid)
        self.opts[mid] = opts
        self.loading[mid] = self.load


def swapper(sup, timeout_s=100):
    registry = SimpleNamespace(models={"llm": {"port": 8000}, "img": {"port": 8001}, "embed": {"port": 8002}})
    now = [0.0]
    return Swapper(registry, sup, timeout_s=timeout_s, clock=lambda: now[0],
                   sleep=lambda s: now.__setitem__(0, now[0] + s))


def test_swap_stops_gpu_models_starts_the_target_and_waits_until_ready():
    sup = FakeSupervisor(up={"llm", "embed"}, on_gpu={"llm"})
    assert swapper(sup).swap("img", {}) == {"state": "ready", "stopped": ["llm"]}
    assert sup.calls == [("stop", "llm"), ("start", "img")]
    assert sup.up == {"img", "embed"}  # a CPU model on another port is left alone


def test_swap_retries_while_the_stopped_model_still_holds_the_vram():
    sup = FakeSupervisor(up={"llm"}, on_gpu={"llm"}, no_vram=2)
    assert swapper(sup).swap("img", {})["state"] == "ready"
    assert sup.calls.count(("start", "img")) == 3


def test_swap_of_a_model_already_up_starts_nothing():
    sup = FakeSupervisor(up={"img"}, on_gpu={"img"})
    assert swapper(sup).swap("img", {}) == {"state": "ready", "stopped": []}
    assert sup.calls == []


def test_swap_reports_a_model_that_dies_while_loading():
    sup = FakeSupervisor(up=set(), on_gpu=set(), dies=True)
    with pytest.raises(LaunchError, match="boom"):
        swapper(sup).swap("img", {})


def test_swap_gives_up_after_the_timeout():
    sup = FakeSupervisor(up=set(), on_gpu=set(), load=10**6)
    with pytest.raises(LaunchError):
        swapper(sup, timeout_s=5).swap("img", {})


def test_restart_stops_then_starts_the_same_model_only():
    sup = FakeSupervisor(up={"llm", "embed"}, on_gpu={"llm"})
    assert swapper(sup).restart("llm", {"ctx": "8"}) == {"state": "ready"}
    assert sup.calls == [("stop", "llm"), ("start", "llm")]
    assert sup.up == {"llm", "embed"}


def test_restart_reports_an_engine_that_dies():
    sup = FakeSupervisor(up={"llm"}, on_gpu={"llm"}, dies=True)
    with pytest.raises(LaunchError):
        swapper(sup).restart("llm", {})


def test_swap_with_an_exact_list_stops_only_those_and_can_restart_the_target():
    sup = FakeSupervisor(up={"llm", "img", "embed"}, on_gpu={"llm", "img"})
    assert swapper(sup).swap("llm", {"ctx": "8"}, stops=["llm"]) == {"state": "ready", "stopped": ["llm"]}
    assert sup.calls == [("stop", "llm"), ("start", "llm")] and sup.opts["llm"] == {"ctx": "8"}


def test_swap_to_no_model_only_stops():
    sup = FakeSupervisor(up={"llm", "embed"}, on_gpu={"llm"})
    assert swapper(sup).swap(None, {}, stops=["llm"]) == {"state": "ready", "stopped": ["llm"]}
    assert sup.up == {"embed"}


def test_swap_fails_soon_when_the_target_is_stopped_while_it_loads():
    sup = FakeSupervisor(up=set(), on_gpu=set(), load=10**6)
    sw = swapper(sup, timeout_s=600)
    tick = sw.sleep
    sw.sleep = lambda s: (tick(s), sup.stop("img") if sw.clock() == 3 else None)
    with pytest.raises(LaunchError):
        sw.swap("img", {})
    assert sw.clock() < 20
