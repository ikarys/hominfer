"""Engine metrics of the running models (engines.json `metrics`): fetched from the engine's
Prometheus endpoint, evaluated (plus the `sessions` gauges), cached a few seconds so the page's polling doesn't hammer the engine."""
import time
from concurrent.futures import ThreadPoolExecutor

from ..domain import metrics
from ..i18n import loc
from ..infra import net

TTL_S = 5


class EngineMetrics:
    def __init__(self, registry, fetch=net.http_text):
        """fetch: (port, path) -> text or None."""
        self.registry, self.fetch = registry, fetch
        self.cache = {}  # model id -> (time, items, sessions sample, raw samples)

    def collect(self, mids):
        """{model id: items} for those of `mids` whose engine has metrics and answers. Never raises;
        a failing endpoint costs one timeout per TTL, not per poll."""
        models, engines = self.registry.models, self.registry.engines
        todo = {mid: (models[mid]["port"], engines[models[mid]["engine_id"]]["metrics"]) for mid in mids
                if mid in models and "metrics" in engines.get(models[mid]["engine_id"], {})}
        now = time.monotonic()
        stale = [mid for mid in todo if mid not in self.cache or now - self.cache[mid][0] >= TTL_S]
        if stale:
            with ThreadPoolExecutor(len(stale)) as ex:
                prev = {mid: self.cache.get(mid) for mid in stale}
                reads = ex.map(lambda mid: self._read(*todo[mid], prev[mid] and (now - prev[mid][0], prev[mid][3])),
                               stale)
                for mid, read in zip(stale, reads):
                    self.cache[mid] = (now, *read)
        self.cache = {mid: v for mid, v in self.cache.items() if mid in todo}
        return {mid: self.cache[mid][1] for mid in todo if self.cache[mid][1]}

    def samples(self):
        """{model id: {"running", "waiting", "limit", usage counters...}} read by the last collect, for
        engines with `sessions` or `usage`."""
        return {mid: c[2] for mid, c in self.cache.items() if c[2]}

    def running(self, mid):
        """Requests the engine is serving now, read fresh (not from the cache); None when it has no such gauge."""
        m = self.registry.models[mid]
        spec = self.registry.engines[m["engine_id"]].get("metrics", {})
        if "sessions" not in spec:
            return None
        _items, sample, _raw = self._read(m["port"], spec, None)
        return (sample or {}).get("running")

    def _read(self, port, spec, last):
        """last: (seconds since the previous read, its samples) or None."""
        try:
            text = self.fetch(port, spec["path"])
            if not text:
                return [], None, []
            samples = metrics.parse(text)
            gauges = spec.get("sessions", {}) | spec.get("usage", {})
            sessions = {k: metrics.select(samples, e) for k, e in gauges.items()} or None
            dt, prev = last or (0, [])
            return metrics.evaluate(spec["show"], samples, loc=loc, prev=prev, dt=dt), sessions, samples
        except Exception:
            return [], None, []
