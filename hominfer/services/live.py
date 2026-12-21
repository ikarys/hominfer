"""Live series of the ready models (GET /api/live): their usage counters read every second, turned into
per-second rates kept for 15 minutes in memory, so a page opened late still gets the recent past."""
import json
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from ..domain import live as rules
from ..domain import metrics
from ..infra import net

KEEP = 900  # points: 15 minutes at one per second


class LiveSeries:
    def __init__(self, registry, states, fetch=net.http_text, clock=time.time, keep=KEEP):
        """states: () -> {model id: {"state": ...}} (the supervisor's last snapshot)."""
        self.registry, self.states, self.fetch, self.clock, self.keep = registry, states, fetch, clock, keep
        self.series = {}  # model id -> deque of points
        self.last = {}    # model id -> (time, counters and gauges) of the previous read

    def _targets(self):
        models, engines, states = self.registry.models, self.registry.engines, self.states()
        out = {}
        for mid, s in states.items():
            spec = engines.get(models.get(mid, {}).get("engine_id"), {}).get("metrics", {})
            if s.get("state") == "ready" and "usage" in spec:
                out[mid] = (models[mid]["port"], spec)
        return out

    def _read(self, port, spec, prev):
        try:
            text = self.fetch(port, spec["path"])
            if not text:
                return None
            samples = metrics.parse(text)
            exprs = spec["usage"] | {k: v for k, v in spec.get("sessions", {}).items() if k in ("running", "waiting", "limit")}
            cur = {k: metrics.select(samples, e) for k, e in exprs.items()}
            if "in_flight" in spec:  # read after the counters: a request ending in between is missed, not counted twice
                slots = json.loads(self.fetch(port, spec["in_flight"]["path"]))
                cur = rules.add_in_flight(prev, cur, metrics.in_flight(slots, spec["in_flight"]))
            return cur
        except Exception:
            return None

    def sample(self):
        """One read of every ready model with usage counters; never raises."""
        todo = self._targets()
        for mid in [m for m in self.series if m not in todo]:  # stopped: its curve ends with it
            self.series.pop(mid)
            self.last.pop(mid, None)
        if not todo:
            return
        with ThreadPoolExecutor(len(todo)) as ex:
            reads = dict(zip(todo, ex.map(lambda mid: self._read(*todo[mid], self.last.get(mid, (0, None))[1]), todo)))
        now = self.clock()
        for mid, cur in reads.items():
            if cur is None:
                continue
            prev_t, prev = self.last.get(mid, (now, None))
            p = rules.point(now, prev, cur, now - prev_t)
            if p:
                self.series.setdefault(mid, deque(maxlen=self.keep)).append(p)
            self.last[mid] = (now, cur)

    def since(self, t):
        """{"points": {model id: [points newer than t]}, "totals": {model id: counters and gauges}}."""
        return {"points": {mid: [p for p in s if p[0] > t] for mid, s in self.series.items()},
                "totals": {mid: cur for mid, (_, cur) in self.last.items()}}

    def run_forever(self, interval=1.0):
        while True:
            self.sample()
            time.sleep(interval)
