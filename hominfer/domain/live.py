"""Live series: one point per second per model, from two reads of its usage counters (engines.json
`metrics.usage`) and its session gauges (`metrics.sessions`)."""
from .stats import increase

RATES = ("generated", "prompt", "cached")


def point(t, prev, cur, dt):
    """-> [t, generated/s, prompt/s, cached/s, running] or None without a previous read. A counter that
    went down (engine restart) counts what it has counted since; a missing gauge or counter is None."""
    if not prev or dt <= 0:
        return None
    gained = increase(prev, cur)
    rate = [round(gained[k] / dt, 2) if k in gained else None for k in RATES]
    running = cur.get("running")
    return [round(t, 3), *rate, None if running is None else round(running)]
