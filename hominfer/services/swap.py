"""Swap: stop the models in the way, start one, wait until it answers. One call for agents and scripts
that switch the GPU between models (an image model on demand, then back to the LLM)."""
import threading
import time

from ..errors import LaunchError, NoVram
from ..i18n import tr

VRAM_GRACE_S = 30  # a stopped engine's process is gone a little before the driver frees its VRAM
GONE_S = 5  # a model started here has a live process: without one this long, it was stopped while loading


class Swapper:
    def __init__(self, registry, supervisor, *, timeout_s, step_s=1.0, clock=time.monotonic, sleep=time.sleep):
        self.registry, self.supervisor, self.timeout_s, self.step_s = registry, supervisor, timeout_s, step_s
        self.clock, self.sleep = clock, sleep
        self.lock = threading.Lock()

    def swap(self, mid, opts, stops=None):
        """-> {"state": "ready", "stopped": [ids]}; "stopped" lets the caller swap back afterwards.

        stops: the exact models to stop (for a lease), instead of whatever is in the way; mid itself in
        them restarts it with opts. mid None starts nothing: the GPU is left free."""
        if not self.lock.acquire(blocking=False):
            raise LaunchError(tr("swap.busy"))
        try:
            deadline = self.clock() + self.timeout_s
            stopped = self._stop(self._in_the_way(mid) if stops is None else stops, deadline)
            if mid is not None:
                self._start(mid, opts, deadline)
                self._wait_ready(mid, deadline)
            return {"state": "ready", "stopped": stopped}
        finally:
            self.lock.release()

    def restart(self, mid, opts):
        """Stop mid, start it again with opts (other settings), wait until it answers. Nothing else stops."""
        if not self.lock.acquire(blocking=False):
            raise LaunchError(tr("swap.busy"))
        try:
            deadline = self.clock() + self.timeout_s
            self._stop([mid], deadline)
            self._start(mid, opts, deadline)
            self._wait_ready(mid, deadline)
            return {"state": "ready"}
        finally:
            self.lock.release()

    def _states(self):
        self.supervisor.poll()
        return self.supervisor.snapshot["models"]

    def _wait(self, done, deadline):
        while not done(self._states()):
            if self.clock() >= deadline:
                raise LaunchError(tr("swap.timeout"))
            self.sleep(self.step_s)

    def _wait_ready(self, mid, deadline):
        gone = None  # since when the model has neither a process nor a run of ours
        while (s := self._states()[mid])["state"] != "ready":
            if s["state"] == "error":
                raise LaunchError(s["error"] or tr("swap.failed"))
            gone = None if s["pids"] or s["managed"] else gone if gone is not None else self.clock()
            if gone is not None and self.clock() - gone >= GONE_S:
                raise LaunchError(tr("swap.failed"))
            if self.clock() >= deadline:
                raise LaunchError(tr("swap.timeout"))
            self.sleep(self.step_s)

    def _in_the_way(self, mid):
        """The running models on the GPU or on the same port; mid itself stays if already up."""
        port = self.registry.models[mid]["port"]
        return [o for o, s in self._states().items() if o != mid and s["pids"]
                and (s["on_gpu"] or self.registry.models[o]["port"] == port)]

    def _stop(self, mids, deadline):
        for o in mids:
            self.supervisor.stop(o)
        self._wait(lambda s: not any(s[o]["pids"] for o in mids), deadline)
        return mids

    def _start(self, mid, opts, deadline):
        if self._states()[mid]["pids"]:
            return
        grace = min(deadline, self.clock() + VRAM_GRACE_S)
        while True:
            try:
                return self.supervisor.start(mid, opts)
            except NoVram:
                if self.clock() >= grace:
                    raise
                self.sleep(self.step_s)
