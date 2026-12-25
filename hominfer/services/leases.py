"""Leases: jobs say "I am using this model" until they are done, and wait their turn for the GPU.

The rules are in domain/leases. This service holds the state, in memory only, and one thread that runs the
swaps: a request only reads or changes the list. `lock` covers that list and is never held during a
swap, a gauge read or a health check."""
import sys
import threading
import time
from contextlib import contextmanager
from secrets import token_hex

from ..domain import leases as rules
from ..domain.engine import uses_gpu
from ..domain.model import clean_options, profile_options
from ..errors import LaunchError
from ..i18n import tr

TICK_S = 1.0
DRAIN_S = 60  # the running requests of a model to stop get this long to end
TTL_S, TTL_MIN_S, TTL_MAX_S = 120, 5, 3600
HOLDER_MAX = 200


class Leases:
    def __init__(self, registry, supervisor, swapper, *, requests, clock=time.monotonic):
        """requests: (model id) -> requests its engine is serving right now, or None when unknown."""
        self.registry, self.supervisor, self.swapper = registry, supervisor, swapper
        self.requests, self.clock = requests, clock
        self.lock = threading.Lock()
        self.leases = []
        self.swapping = False  # the thread is running a swap
        self.manual = 0        # start / stop / swap / restart requests under way
        self.drain = None      # (lease, time the swap starts whatever still runs)

    # -- API
    def request(self, body):
        lease = self._parse(body)
        with self.lock:
            self.leases.append(lease)
            return self._answer(lease)

    def renew(self, token):
        """The lease, or None when it is unknown or expired."""
        with self.lock:
            self._settle()
            lease = self._find(token)
            if lease:
                lease.expires = self.clock() + lease.ttl_s
                return self._answer(lease)

    def release(self, token):
        with self.lock:
            self.leases = [x for x in self.leases if x.token != token]
            self._settle()

    def list(self):
        """The granted and queued leases, without their tokens."""
        with self.lock:
            models = self._settle()
            return [rules.view(x, self.leases, models) for x in self.leases if x.state != "failed"]

    @contextmanager
    def by_hand(self, action, mid, opts, force=False):
        """Around a start / stop / swap / restart asked by hand: refused when it would break a lease,
        unless forced, which drops the leases concerned. No lease is granted until it is over."""
        with self.lock:
            models = self._settle()
            if action in ("swap", "restart") and (self.swapping or self.swapper.lock.locked()):
                raise LaunchError(tr("swap.busy"))
            hit = rules.hit_by(action, mid, self._uses_gpu(self.registry.models[mid], opts), self.leases, models)
            if hit and not force:
                raise LaunchError(tr("lease.held", holders=", ".join(dict.fromkeys(x.holder for x in hit))))
            if action != "start":
                self._drop(hit)
            self.manual += 1
        try:
            yield
            with self.lock:
                self._drop(hit)  # a start that fails breaks nothing
        finally:
            with self.lock:
                self.manual -= 1

    # -- the thread
    def run_forever(self):
        while True:
            try:
                self.tick()
            except Exception as e:  # the queue must keep moving
                print("leases:", e, file=sys.stderr)
            time.sleep(TICK_S)

    def tick(self):
        """Expire and grant; run the swap of the head of the queue once nothing holds it back."""
        with self.lock:
            found = self._next_swap()
            if not found:
                self.drain = None
                return
            lease, stops = found
            if not self.drain or self.drain[0] is not lease:
                self.drain = (lease, self.clock() + DRAIN_S)
            limit = self.drain[1]
        if self.clock() < limit and any(self.requests(mid) for mid in stops):
            return
        with self.lock:  # reading the gauges took time: the lease may be gone, or a stop asked by hand
            found = self._next_swap()
            if not found or found[0] is not lease or found[1] != stops:
                return
            lease.state, self.swapping, self.drain = "loading", True, None
        error = None
        try:
            self.swapper.swap(lease.model, lease.opts or {}, stops=stops)
        except LaunchError as e:
            error = str(e)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
        with self.lock:
            self.swapping = False
            lease.state, lease.error = ("failed", error) if error else ("granted", None)
            if not error and lease.model is not None and not self.manual:
                models = self._models()
                if lease.model in models:
                    rules.grant_same_model(lease.model, self.leases, models)
            self._settle()

    # -- with the lock held
    def _find(self, token):
        return next((x for x in self.leases if x.token == token), None)

    def _drop(self, leases):
        gone = {x.token for x in leases}
        self.leases = [x for x in self.leases if x.token not in gone]

    def _answer(self, lease):
        models = self._settle()
        return {"token": lease.token} | rules.view(lease, self.leases, models)

    def _settle(self):
        """Bring the list up to date with the clock and the models; -> the models."""
        now, models = self.clock(), self._models()
        self.leases = rules.alive(self.leases, now)
        if not self.manual and not self.swapping:
            rules.fail_lost(self.leases, models, now)
            rules.grant(self.leases, models)
        return models

    def _next_swap(self):
        models = self._settle()
        return None if self.manual or self.swapping else rules.next_swap(self.leases, models)

    def _models(self):
        """The models as of the last poll (a few seconds old at most)."""
        views, out = self.supervisor.snapshot.get("models", {}), {}
        for mid, m in self.registry.models.items():
            v = views.get(mid, {})
            state, opts = v.get("state", "stopped"), v.get("opts")
            # while a model loads, its VRAM may not be allocated yet: go by its settings
            gpu = v.get("on_gpu", False) or (state != "ready" and self._uses_gpu(m, opts or {}))
            out[mid] = rules.Model(port=m["port"], state=state, pids=bool(v.get("pids")) or state == "stopping",
                                   gpu=gpu, opts=opts, limit=m["max_leases"], error=v.get("error"))
        return out

    # -- without it
    def _uses_gpu(self, m, opts):
        return uses_gpu(self.registry.engines[m["engine_id"]], m["fixed"] | clean_options(m, opts))

    def _parse(self, body):
        """A request's JSON -> its lease (the API is a trust boundary)."""
        def need(cond, key, **kw):
            if not cond:
                raise LaunchError(tr(key, **kw))
        need(isinstance(body, dict) and "model" in body, "lease.bad_model")  # left out is not "the whole GPU"
        mid, profile, holder = body["model"], body.get("profile"), body.get("holder")
        ttl = body.get("ttl_s", TTL_S)
        need(mid is None or isinstance(mid, str), "lease.bad_model")
        model = self.registry.models.get(mid)
        need(mid is None or model, "lease.unknown_model", id=mid)
        need(profile is None or (mid is not None and isinstance(profile, str)), "lease.bad_profile")
        need(isinstance(holder, str) and 0 < len(holder.strip()) <= HOLDER_MAX, "lease.bad_holder", max=HOLDER_MAX)
        need(type(ttl) in (int, float) and TTL_MIN_S <= ttl <= TTL_MAX_S, "lease.bad_ttl", min=TTL_MIN_S, max=TTL_MAX_S)
        opts = None if profile is None else profile_options(model, profile)
        return rules.Lease(token=token_hex(16), model=mid, holder=holder.strip(), ttl_s=ttl,
                           expires=self.clock() + ttl, opts=opts,
                           gpu=mid is None or self._uses_gpu(model, opts or {}))
