"""Leases: who is using a model, who waits for the GPU, and what a swap may stop.

Pure: the service keeps the leases, reads the models and gives the time. The leases are one list in
the order they were asked for; the queued ones, in that order, are the queue."""
from dataclasses import dataclass

from ..i18n import tr

GONE_S = 30  # a model that is down this long without an error is not coming back (an automatic restart takes less)
UP = ("starting", "ready")


@dataclass
class Lease:
    token: str
    model: str | None    # None: the whole GPU, with no model on it
    holder: str
    ttl_s: float
    expires: float
    opts: dict | None = None  # option values of the profile asked for; None: any running settings are fine
    gpu: bool = True          # its model would use the GPU if started with these options
    state: str = "queued"     # queued, loading (its swap is running), granted, failed
    error: str | None = None
    down_since: float | None = None


@dataclass(frozen=True)
class Model:
    """What the rules need to know about a model now."""
    port: int
    state: str = "stopped"    # as on its card
    pids: bool = False        # has processes, or had some a moment ago (stopping)
    gpu: bool = False         # uses the GPU, or will once loaded
    opts: dict | None = None  # what it runs with; None: unknown (started outside the launcher)
    limit: int | None = None  # max_leases
    error: str | None = None


def alive(leases, now):
    return [x for x in leases if now < x.expires]


def held(leases):
    """The leases whose model must not be stopped."""
    return [x for x in leases if x.state in ("loading", "granted")]


def queue(leases):
    return [x for x in leases if x.state == "queued"]


def fits(lease, model):
    """The model runs with settings this lease accepts."""
    if lease.opts is None:
        return True
    return model.opts is not None and all(model.opts.get(k) == v for k, v in lease.opts.items())


def on_gpu(lease, models):
    """The lease holds the GPU. A model that is down (crashed, being restarted) will take it back."""
    m = models.get(lease.model)
    return m.gpu if m and m.pids else lease.gpu


def grantable(lease, leases, models):
    """The lease can be granted now, without stopping or starting anything."""
    if lease.model is None:
        return not in_the_way(lease, models) and not blocked(lease, leases, models)
    m = models[lease.model]
    users = [x for x in held(leases) if x.model == lease.model]
    return m.state in UP and fits(lease, m) and (m.limit is None or len(users) < m.limit)


def in_the_way(lease, models):
    """The models a swap for this lease stops: on the GPU if it needs it, on the same port, and its own
    model when it runs (with other settings: a running model is granted without a swap)."""
    port = models[lease.model].port if lease.model is not None else None
    return [mid for mid, m in models.items()
            if m.pids and (mid == lease.model or m.port == port or (lease.gpu and m.gpu))]


def blocked(lease, leases, models):
    """A swap for this lease would take the model or the GPU from a lease that holds it."""
    port = models[lease.model].port if lease.model is not None else None
    return any(x.model == lease.model or (x.model in models and models[x.model].port == port)
               or (lease.gpu and on_gpu(x, models)) for x in held(leases))


def grant(leases, models):
    """Grant from the head of the queue, up to the first lease that has to wait."""
    for x in queue(leases):
        if not grantable(x, leases, models):
            return
        x.state = "granted"


def grant_same_model(mid, leases, models):
    """After a swap to mid: also the leases further in the queue that accept it as it runs."""
    for x in queue(leases):
        if x.model == mid and grantable(x, leases, models):
            x.state = "granted"


def next_swap(leases, models):
    """(lease, models to stop) of the head of the queue when its swap may start, else None."""
    head = next(iter(queue(leases)), None)
    if head is None or blocked(head, leases, models):
        return None
    stops = in_the_way(head, models)
    if any(models[mid].state == "stopping" for mid in stops):
        return None  # being stopped, or restarted after a crash: wait for the outcome
    return head, stops


def fail_lost(leases, models, now):
    """Fail the leases whose model is gone: removed from models.json, or down for good."""
    for x in leases:
        if x.model is None or x.state == "failed":
            continue
        m = models.get(x.model)
        if m is None:
            x.state, x.error = "failed", tr("lease.unknown_model", id=x.model)
        elif x.state == "granted":
            if m.state != "stopped":
                x.down_since = None
            elif x.down_since is None:
                x.down_since = now
            if m.state == "error" or (x.down_since is not None and now - x.down_since >= GONE_S):
                x.state, x.error = "failed", m.error or tr("lease.model_stopped")


def hit_by(action, mid, gpu, leases, models):
    """The held leases a start / stop / swap / restart asked by hand would break.

    gpu: mid uses the GPU with the options asked for. A swap stops the GPU models whatever its target is."""
    def hit(x):
        if x.model is None:
            return gpu and action != "stop"
        if action in ("stop", "restart"):
            return x.model == mid
        return action == "swap" and x.model != mid and (
            on_gpu(x, models) or (x.model in models and models[x.model].port == models[mid].port))
    return [x for x in held(leases) if hit(x)]


def view(lease, leases, models):
    """The lease as the API shows it, without its token."""
    m = models.get(lease.model)
    state = lease.state
    if state == "granted":
        state = "ready" if lease.model is None or (m and m.state == "ready") else "loading"
    return {"model": lease.model, "holder": lease.holder, "state": state,
            "position": queue(leases).index(lease) + 1 if state == "queued" else None,
            "port": m.port if m else None, "error": lease.error}
