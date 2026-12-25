"""Lease rules: the queue, who is granted, what a swap stops."""
from hominfer.domain import leases as rules
from hominfer.domain.leases import Lease, Model


def lease(token, model, state="queued", **kw):
    return Lease(token=token, model=model, holder=f"job {token}", ttl_s=120, expires=120, state=state, **kw)


def world(**over):
    """llm runs on the GPU, embed on the CPU, img is stopped."""
    return {"llm": Model(8000, "ready", True, True, {"ctx": "8", "par": "2"}),
            "img": Model(8001, gpu=True), "embed": Model(8002, "ready", True, False, {})} | over


def states(leases):
    return "".join(x.state[0] for x in leases)  # g(ranted), q(ueued), l(oading), f(ailed)


def test_leases_up_to_the_limit_then_wait():
    models = world(llm=Model(8000, "ready", True, True, {}, limit=2))
    q = [lease(t, "llm") for t in "abc"]
    rules.grant(q, models)
    assert states(q) == "ggq"
    assert rules.next_swap(q, models) is None  # a place to wait for, nothing to swap
    rules.grant(q[1:], models)
    assert states(q) == "ggg"


def test_no_limit_by_default():
    q = [lease(t, "llm") for t in "abcdef"]
    rules.grant(q, world())
    assert states(q) == "gggggg"


def test_later_requests_wait_behind_a_swap_even_for_the_running_model():
    q = [lease("a", "llm", "granted"), lease("b", "img"), lease("c", "llm"), lease("d", "embed")]
    rules.grant(q, world())
    assert states(q) == "gqqq"
    assert rules.next_swap(q, world()) is None  # a holds the model in the way
    assert rules.next_swap(q[1:], world()) == (q[1], ["llm"])
    assert [rules.view(x, q, world())["position"] for x in q] == [None, 1, 2, 3]


def test_a_profile_is_compared_on_its_own_keys():
    models = world()
    assert rules.fits(lease("a", "llm"), models["llm"])
    assert rules.fits(lease("a", "llm", opts={"ctx": "8"}), models["llm"])
    assert not rules.fits(lease("a", "llm", opts={"ctx": "16"}), models["llm"])
    external = Model(8000, "ready", True, True, None)  # settings unknown
    assert rules.fits(lease("a", "llm"), external) and not rules.fits(lease("a", "llm", opts={}), external)


def test_other_settings_restart_the_model_once_it_is_free():
    q = [lease("a", "llm", "granted"), lease("b", "llm", opts={"ctx": "16"})]
    rules.grant(q, world())
    assert states(q) == "gq" and rules.next_swap(q, world()) is None
    assert rules.next_swap(q[1:], world()) == (q[1], ["llm"])


def test_after_a_swap_the_leases_for_the_same_model_and_settings_skip_the_queue():
    models = world(llm=Model(8000, "ready", True, True, {"ctx": "8"}, limit=2))
    q = [lease("a", "llm", "granted"), lease("b", "img"), lease("c", "llm", opts={"ctx": "16"}),
         lease("d", "llm", opts={"ctx": "8"}), lease("e", "llm")]
    rules.grant_same_model("llm", q, models)
    assert states(q) == "gqqgq"  # c wants other settings, e is over the limit


def test_a_cpu_model_is_neither_stopped_nor_waited_for():
    q = [lease("a", "embed", "granted"), lease("b", "img")]
    assert rules.next_swap(q, world()) == (q[1], ["llm"])


def test_a_lease_on_a_cpu_model_does_not_need_the_gpu():
    models = world(embed=Model(8002))
    q = [lease("a", "llm", "granted"), lease("b", "embed", gpu=False)]
    assert rules.next_swap(q, models) == (q[1], [])


def test_a_model_on_the_same_port_is_in_the_way():
    models = world(embed=Model(8000), llm=Model(8000, "ready", True, False, {}))
    q = [lease("a", "llm", "granted", gpu=False), lease("b", "embed", gpu=False)]
    assert rules.next_swap(q, models) is None
    assert rules.next_swap(q[1:], models) == (q[1], ["llm"])


def test_the_whole_gpu_is_exclusive():
    idle = world(llm=Model(8000, gpu=True))
    q = [lease("a", None), lease("b", None)]
    rules.grant(q, world())
    assert states(q) == "qq" and rules.next_swap(q, world()) == (q[0], ["llm"])
    rules.grant(q, idle)
    assert states(q) == "gq" and rules.next_swap(q, idle) is None
    assert rules.next_swap([q[0], lease("c", "img")], idle) is None
    cpu = [q[0], lease("d", "embed")]
    rules.grant(cpu, idle)
    assert states(cpu) == "gg"


def test_a_leased_model_being_restarted_still_holds_the_gpu():
    for crashed in (Model(8000, "stopping", True, True), Model(8000, "stopped", False, True)):
        q = [lease("a", "llm", "granted"), lease("b", "img")]
        assert rules.next_swap(q, world(llm=crashed)) is None
        assert rules.next_swap([q[0], lease("c", None)], world(llm=crashed)) is None


def test_a_swap_waits_for_a_model_that_is_stopping():
    assert rules.next_swap([lease("a", "img")], world(llm=Model(8000, "stopping", True, True))) is None


def test_leases_of_a_dead_model_fail():
    q = [lease("a", "llm", "granted"), lease("b", "gone")]
    rules.fail_lost(q, world(llm=Model(8000, "error", error="boom")), 0)
    assert states(q) == "ff" and q[0].error == "boom" and "gone" in q[1].error


def test_a_stopped_model_fails_its_leases_after_a_grace():
    down, a = world(llm=Model(8000)), lease("a", "llm", "granted")
    rules.fail_lost([a], down, 0)
    rules.fail_lost([a], world(), 10)  # back: an automatic restart
    rules.fail_lost([a], down, 20)
    rules.fail_lost([a], down, 40)
    assert a.state == "granted"
    rules.fail_lost([a], down, 50)
    assert a.state == "failed" and a.error


def test_expired_leases_disappear_queued_ones_too():
    a, b = lease("a", "llm", "granted"), lease("b", "img")
    b.expires = 200
    assert rules.alive([a, b], 119) == [a, b]
    assert rules.alive([a, b], 120) == [b]
    assert rules.alive([a, b], 200) == []


def test_what_a_request_by_hand_would_break():
    llm, embed = lease("a", "llm", "granted"), lease("b", "embed", "granted", gpu=False)
    q = [llm, embed, lease("c", "llm")]
    hit = lambda action, mid, gpu=True, leases=q: rules.hit_by(action, mid, gpu, leases, world())  # noqa: E731
    assert hit("stop", "llm") == [llm] and hit("stop", "img") == []
    assert hit("restart", "llm") == [llm] and hit("restart", "img") == []
    assert hit("swap", "img") == [llm]  # the CPU model is left alone
    assert hit("swap", "llm") == []     # it stays as it is
    assert hit("start", "img") == []
    whole = [lease("d", None, "loading")]
    assert all(hit(a, "img", True, whole) == whole for a in ("start", "swap", "restart"))
    assert hit("start", "embed", False, whole) == [] and hit("stop", "embed", True, whole) == []


def test_the_view_has_no_token():
    v = rules.view(lease("a", "llm", "granted"), [], world())
    assert v == {"model": "llm", "holder": "job a", "state": "ready", "position": None, "port": 8000, "error": None}
    starting = world(llm=Model(8000, "starting", True, True))
    assert rules.view(lease("a", "llm", "granted"), [], starting)["state"] == "loading"
