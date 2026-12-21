"""Swap: stop the models in the way, start one, wait until it answers. One call for agents and scripts
that switch the GPU between models (an image model on demand, then back to the LLM)."""
import threading
import time

from ..errors import LaunchError, NoVram
from ..i18n import tr

VRAM_GRACE_S = 30  # a stopped engine's process is gone a little before the driver frees its VRAM


class Swapper:
    def __init__(self, registry, supervisor, *, timeout_s, step_s=1.0, clock=time.monotonic, sleep=time.sleep):
        self.registry, self.supervisor, self.timeout_s, self.step_s = registry, supervisor, timeout_s, step_s
        self.clock, self.sleep = clock, sleep
        self.lock = threading.Lock()

    def swap(self, mid, opts):
        """-> {"state": "ready", "stopped": [ids]}; "stopped" lets the caller swap back afterwards."""
        if not self.lock.acquire(blocking=False):
            raise LaunchError(tr("swap.busy"))
        try:
            deadline = self.clock() + self.timeout_s
            stopped = self._stop_others(mid, deadline)
            self._start(mid, opts, deadline)
            self._wait(lambda s: s[mid]["state"] in ("ready", "error"), deadline)
            state = self._states()[mid]
            if state["state"] != "ready":
                raise LaunchError(state["error"] or tr("swap.failed"))
            return {"state": "ready", "stopped": stopped}
        finally:
            self.lock.release()

    def restart(self, mid, opts):
        """Stop mid, start it again with opts (other settings), wait until it answers. Nothing else stops."""
        if not self.lock.acquire(blocking=False):
            raise LaunchError(tr("swap.busy"))
        try:
            deadline = self.clock() + self.timeout_s
            self.supervisor.stop(mid)
            self._wait(lambda s: not s[mid]["pids"], deadline)
            self._start(mid, opts, deadline)
            self._wait(lambda s: s[mid]["state"] in ("ready", "error"), deadline)
            state = self._states()[mid]
            if state["state"] != "ready":
                raise LaunchError(state["error"] or tr("swap.failed"))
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

    def _stop_others(self, mid, deadline):
        """The running models on the GPU or on the same port; mid itself stays if already up."""
        port = self.registry.models[mid]["port"]
        others = [o for o, s in self._states().items() if o != mid and s["pids"]
                  and (s["on_gpu"] or self.registry.models[o]["port"] == port)]
        for o in others:
            self.supervisor.stop(o)
        self._wait(lambda s: not any(s[o]["pids"] for o in others), deadline)
        return others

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
