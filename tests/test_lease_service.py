"""The lease service: requests, the thread's tick, and the actions asked by hand."""
import threading
from types import SimpleNamespace

import pytest

from hominfer.errors import LaunchError
from hominfer.services.leases import Leases
from hominfer.services.swap import Swapper
from tests.conftest import make_engine
from tests.test_swap import FakeSupervisor

DEVICE = {"device": {"label": "Device", "default": "cpu"}}
CTX = [{"key": "ctx", "choices": [["8", "8"], ["16", "16"]], "default": "8"}]


class Bench:
    """llm runs on the GPU (ctx 8), embed on the CPU, img is stopped."""

    def __init__(self, up=("llm", "embed"), limits=None, **sup):
        def model(mid, port, engine="gpu", options=(), profiles=None):
            return {"port": port, "engine_id": engine, "fixed": {}, "options": list(options),
                    "profiles": profiles or {}, "max_leases": (limits or {}).get(mid)}
        registry = SimpleNamespace(
            engines={"gpu": make_engine(), "cpu": make_engine(params=DEVICE, device_param="device", command=["serve"])},
            models={"llm": model("llm", 8000, options=CTX, profiles={"long": {"ctx": "16"}, "short": {"ctx": "8"}}),
                    "img": model("img", 8001), "embed": model("embed", 8002, "cpu")})
        self.now, self.running = 0.0, {}
        self.sup = FakeSupervisor(up=set(up), on_gpu={"llm", "img"}, **sup)
        self.sup.opts["llm"] = {"ctx": "8"}
        self.sup.poll()
        swapper = Swapper(registry, self.sup, timeout_s=100, clock=lambda: self.now, sleep=self.wait)
        self.leases = Leases(registry, self.sup, swapper, requests=self.running.get, clock=lambda: self.now)
        self.registry = registry

    def wait(self, s):
        self.now += s

    def ask(self, model, holder="job", **kw):
        return self.leases.request({"model": model, "holder": holder, **kw})["token"]

    def state(self, token):
        lease = self.leases.renew(token)
        return lease and lease["state"]

    def tick(self, n=1):
        for _ in range(n):
            self.sup.poll()
            self.leases.tick()
            self.now += 1

    def by_hand(self, action, mid, force=False, opts=None):
        with self.leases.by_hand(action, mid, opts or {}, force):
            if action in ("start", "stop"):
                self.sup.start(mid, {}) if action == "start" else self.sup.stop(mid)
                self.sup.poll()
            else:
                getattr(self.leases.swapper, action)(mid, opts or {})


def test_a_running_model_is_granted_at_once_up_to_its_limit():
    b = Bench(limits={"llm": 2})
    first = b.leases.request({"model": "llm", "holder": "job"})
    assert (first["state"], first["port"], first["position"], first["error"]) == ("ready", 8000, None, None)
    b.ask("llm")
    third = b.leases.request({"model": "llm", "holder": "job"})
    assert (third["state"], third["position"]) == ("queued", 1)
    b.leases.release(first["token"])
    assert b.state(third["token"]) == "ready"
    assert b.sup.calls == []


def test_a_swap_waits_for_the_leases_in_its_way_and_the_queue_behind_it():
    b = Bench()
    llm = b.ask("llm")
    img, again = b.ask("img"), b.ask("llm")
    b.tick(5)
    assert (b.state(img), b.state(again), b.sup.calls) == ("queued", "queued", [])
    b.leases.release(llm)
    b.tick()
    assert (b.state(img), b.state(again)) == ("ready", "queued")
    assert b.sup.up == {"img", "embed"}
    b.leases.release(img)
    b.tick()
    assert b.state(again) == "ready" and b.sup.up == {"llm", "embed"}


def test_leases_for_the_model_just_loaded_are_granted_together():
    b = Bench(limits={"img": 2})
    img, llm, img2, img3 = b.ask("img"), b.ask("llm"), b.ask("img"), b.ask("img")
    assert [b.state(t) for t in (img, llm)] == ["queued", "queued"]
    b.tick()
    assert [b.state(t) for t in (img, llm, img2, img3)] == ["ready", "queued", "ready", "queued"]


def test_running_requests_get_time_to_end():
    b = Bench()
    b.running["llm"] = 1
    img = b.ask("img")
    b.tick(10)
    assert b.state(img) == "queued" and b.sup.calls == []
    b.running["llm"] = 0
    b.tick()
    assert b.state(img) == "ready"


def test_running_requests_do_not_hold_a_swap_for_more_than_a_minute():
    b = Bench()
    b.running["llm"] = 1
    img = b.ask("img")
    b.tick(60)
    assert b.sup.calls == []
    b.state(img)
    b.tick()
    assert b.state(img) == "ready"


def test_a_lease_released_while_its_swap_waits_stops_nothing():
    b = Bench()
    img = b.ask("img")
    b.leases.requests = lambda mid: b.leases.release(img)  # gone during the gauge read; None = unknown
    b.tick(3)
    assert b.sup.calls == [] and b.leases.list() == []


def test_a_profile_is_resolved_on_the_server_and_restarts_the_model():
    b = Bench()
    assert b.state(b.ask("llm", profile="short")) == "ready"
    b = Bench()
    long = b.ask("llm", profile="long")
    assert b.state(long) == "queued"
    b.tick()
    assert b.state(long) == "ready"
    assert b.sup.calls == [("stop", "llm"), ("start", "llm")] and b.sup.opts["llm"] == {"ctx": "16"}


def test_a_failed_load_fails_its_lease_and_the_queue_moves_on():
    b = Bench(dies=True)
    img, llm = b.ask("img"), b.ask("llm")
    b.tick()
    lease = b.leases.renew(img)
    assert (lease["state"], lease["error"]) == ("failed", "boom")
    b.sup.dies = False
    b.tick()
    assert b.state(llm) == "ready"
    assert [x["model"] for x in b.leases.list()] == ["llm"]


def test_an_unexpected_error_does_not_block_the_queue():
    b = Bench()
    img = b.ask("img")
    swap, b.leases.swapper.swap = b.leases.swapper.swap, lambda *a, **kw: 1 / 0
    b.tick()
    assert "ZeroDivisionError" in b.leases.renew(img)["error"]
    b.leases.swapper.swap = swap
    again = b.ask("img")
    b.tick()
    assert b.state(again) == "ready"


def test_the_whole_gpu_stops_the_gpu_models_and_starts_nothing():
    b = Bench()
    gpu = b.ask(None)
    b.tick()
    lease = b.leases.renew(gpu)
    assert (lease["state"], lease["port"], lease["model"]) == ("ready", None, None)
    assert b.sup.up == {"embed"} and b.sup.calls == [("stop", "llm")]
    llm = b.ask("llm")
    b.tick(3)
    assert b.state(llm) == "queued"
    b.leases.release(gpu)
    b.tick()
    assert b.state(llm) == "ready"


def test_a_stopped_cpu_model_starts_next_to_a_leased_gpu_model():
    b = Bench(up=["llm"])
    b.ask("llm")
    embed = b.ask("embed")
    b.tick()
    assert b.state(embed) == "ready" and b.sup.calls == [("start", "embed")]


def test_leases_not_renewed_disappear_queued_ones_too():
    b = Bench()
    llm, img = b.ask("llm"), b.ask("img", ttl_s=30)
    b.now = 31
    assert [x["model"] for x in b.leases.list()] == ["llm"] and b.leases.renew(img) is None
    b.now = 119
    assert b.state(llm) == "ready"  # renewed: 120 s from now
    b.now = 238
    assert len(b.leases.list()) == 1
    b.now = 239
    assert b.leases.list() == [] and b.leases.renew(llm) is None
    b.leases.release(llm)  # already gone: fine


def test_the_list_never_shows_a_token():
    b = Bench()
    tokens = [b.ask("llm"), b.ask("img")]
    assert [x["state"] for x in b.leases.list()] == ["ready", "queued"]
    assert not any(t in str(b.leases.list()) for t in tokens)


@pytest.mark.parametrize("body", [
    [], {}, {"holder": "job"}, {"model": "nope", "holder": "job"}, {"model": 3, "holder": "job"},
    {"model": "llm"}, {"model": "llm", "holder": " "}, {"model": "llm", "holder": "x" * 500},
    {"model": "llm", "holder": "job", "profile": "nope"}, {"model": None, "holder": "job", "profile": "long"},
    {"model": "llm", "holder": "job", "ttl_s": 0}, {"model": "llm", "holder": "job", "ttl_s": "60"},
    {"model": "llm", "holder": "job", "ttl_s": float("nan")}, {"model": "llm", "holder": "job", "ttl_s": True}])
def test_bad_requests_are_refused(body):
    b = Bench()
    with pytest.raises(LaunchError):
        b.leases.request(body)
    assert b.leases.list() == []


@pytest.mark.parametrize("action, mid", [("stop", "llm"), ("restart", "llm"), ("swap", "img")])
def test_actions_that_stop_a_leased_model_are_refused_unless_forced(action, mid):
    b = Bench()
    llm, embed = b.ask("llm", holder="agent 7"), b.ask("embed")
    with pytest.raises(LaunchError, match="agent 7"):
        b.by_hand(action, mid)
    assert b.sup.calls == [] and b.state(llm) == "ready"
    b.by_hand(action, mid, force=True)
    assert ("stop", "llm") in b.sup.calls
    assert b.leases.renew(llm) is None and b.state(embed) == "ready"


def test_a_gpu_model_does_not_start_during_a_whole_gpu_lease():
    b = Bench(up=[])
    gpu = b.ask(None, holder="render")
    for action in ("start", "swap", "restart"):
        with pytest.raises(LaunchError, match="render"):
            b.by_hand(action, "llm")
    b.by_hand("start", "embed")
    b.sup.no_vram = 1
    with pytest.raises(LaunchError, match="no vram"):
        b.by_hand("start", "llm", force=True)
    assert b.state(gpu) == "ready"  # the start failed: nothing was broken
    b.by_hand("start", "llm", force=True)
    assert b.leases.renew(gpu) is None and "llm" in b.sup.up


def test_without_leases_nothing_is_refused():
    b = Bench()
    b.by_hand("swap", "img")
    b.by_hand("restart", "img")
    b.by_hand("stop", "img")
    assert b.sup.calls == [("stop", "llm"), ("start", "img"), ("stop", "img"), ("start", "img"), ("stop", "img")]


def test_nothing_is_granted_or_swapped_during_a_manual_swap():
    b = Bench()
    with b.leases.by_hand("swap", "img", {}):
        llm = b.ask("llm")
        b.tick(3)
        assert b.state(llm) == "queued" and b.sup.calls == []
    assert b.state(llm) == "ready"


def test_a_crashed_model_keeps_its_leases_while_it_restarts():
    b = Bench()
    llm, img = b.ask("llm"), b.ask("img")
    b.sup.up.discard("llm")
    b.tick(3)
    assert (b.state(llm), b.state(img)) == ("loading", "queued") and b.sup.calls == []
    b.sup.up.add("llm")
    b.tick()
    assert b.state(llm) == "ready"


def test_the_list_answers_while_a_swap_runs():
    b = Bench()
    img = b.ask("img")
    seen, real = [], b.leases.swapper.swap

    def swap(*args, **kw):
        t = threading.Thread(target=lambda: seen.append((b.state(img), b.leases.list()[0]["state"])))
        t.start()
        t.join(5)
        with pytest.raises(LaunchError):
            b.by_hand("swap", "llm", force=True)
        return real(*args, **kw)
    b.leases.swapper.swap = swap
    b.tick()
    assert seen == [("loading", "loading")] and b.state(img) == "ready"
