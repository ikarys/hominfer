"""Engine metrics: parse Prometheus text exposition and evaluate the `metrics.show` items of an engine.

An EXPR is `name` or `name{k="v",k2="v2"}`: it selects the samples that have at least those labels,
and their values are summed. No sample selected -> no value. A `rate` item is the increase per second of
a counter between two reads.
"""
import math
import re

UNITS = ("count", "bytes", "pct", "x", "per_s")
KINDS = ("value", "ratio", "rate")
USAGE = ("requests", "prompt", "generated", "cached")  # counters kept in the usage history
MAX_ITEMS = 16
MAX_LABEL = 60
MAX_HELP = 400
_NAME = r"[a-zA-Z_:][a-zA-Z0-9_:]*"
_PAIR = re.compile(r'\s*(\w+)\s*=\s*"((?:[^"\\]|\\.)*)"\s*(?:,|$)')
# a label value is quoted: braces and commas inside it do not end the label set
_LINE = re.compile(rf'({_NAME})(?:\{{((?:[^"}}]|"(?:[^"\\]|\\.)*")*)\}})?\s+(\S+)')
EXPR = re.compile(rf'{_NAME}(?:\{{\s*\w+="[^"\\]*"\s*(?:,\s*\w+="[^"\\]*"\s*)*\}})?')
FIELD = re.compile(r"\w+(?:\.\w+)*")  # dotted path in a JSON object, a number picks a list item
EVENT_TAG = re.compile(r"\w{1,32}")
_ESC = re.compile(r"\\(.)")


def _labels(body):
    return {k: _ESC.sub(lambda m: "\n" if m[1] == "n" else m[1], v) for k, v in _PAIR.findall(body or "")}


def parse(text):
    """Prometheus text -> [(name, labels, value)]. Comments, malformed lines, NaN / Inf are skipped;
    a timestamp after the value is ignored."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        m = line and not line.startswith("#") and _LINE.match(line)
        if not m:
            continue
        try:
            v = float(m[3])
        except ValueError:
            continue
        if math.isfinite(v):
            out.append((m[1], _labels(m[2]), v))
    return out


def select(samples, expr):
    """Sum of the samples matching EXPR, or None when none matches."""
    name, _, rest = expr.partition("{")
    want = _labels(rest.rstrip("}"))
    hits = [v for n, lab, v in samples if n == name and all(lab.get(k) == x for k, x in want.items())]
    return sum(hits) if hits else None


def _field(obj, path):
    for k in path.split("."):
        try:
            obj = obj[int(k)] if isinstance(obj, list) else obj[k]
        except (KeyError, IndexError, ValueError, TypeError):
            return None
    return obj


def in_flight(slots, spec):
    """Tokens generated so far by the unfinished requests: the sum of `generated` over the busy slots.
    A slot without the field (it never ran a request) counts for nothing."""
    if not isinstance(slots, list):
        raise ValueError("not a list of slots")
    counts = [_field(s, spec["generated"]) for s in slots if _field(s, spec["busy"]) is True]
    return sum(n for n in counts if isinstance(n, (int, float)))


def _rate(expr, samples, prev, dt):
    a, b = select(samples, expr), select(prev, expr)
    if a is None or b is None or dt <= 0 or a < b:  # first read, or the counter was reset
        return None
    return (a - b) / dt


def _value(item, samples, prev, dt):
    if "rate" in item:
        return _rate(item["rate"], samples, prev, dt)
    if "value" in item:
        return select(samples, item["value"])
    a, b = (select(samples, e) for e in item["ratio"])
    if a is None or not b:
        return None
    return 1 - a / b if item.get("one_minus") else a / b


def evaluate(show, samples, *, loc=str, prev=(), dt=0):
    """-> [{"label", "value", "unit"}] plus "help" and "event" when the item has them, the items with a value only.
    loc: text of a label or help (str or {lang: text}).
    prev, dt: the samples of the previous read and the seconds since, for `rate` items."""
    out = []
    for item in show:
        v = _value(item, samples, prev, dt)
        if v is not None:
            unit = item.get("unit", "per_s" if "rate" in item else "count")
            out.append({"label": loc(item["label"]), "value": v, "unit": unit}
                       | ({"help": loc(item["help"])} if "help" in item else {})
                       | ({"event": item["event"]} if "event" in item else {}))
    return out


def _text_ok(x, longest):
    """A text, or one per language ({lang: text})."""
    texts = list(x.values()) if isinstance(x, dict) else [x]
    return bool(texts) and all(isinstance(s, str) and 0 < len(s) <= longest for s in texts)


def _item_ok(i):
    if not isinstance(i, dict):
        return False
    if not _text_ok(i.get("label"), MAX_LABEL) or "help" in i and not _text_ok(i["help"], MAX_HELP):
        return False
    if sum(k in i for k in KINDS) != 1 or i.get("unit", "count") not in UNITS:
        return False
    if "event" in i and not (isinstance(i["event"], str) and EVENT_TAG.fullmatch(i["event"])):
        return False
    if "ratio" not in i:
        exprs = [i.get("value", i.get("rate"))]
    else:
        exprs = i["ratio"]
        if not (isinstance(exprs, list) and len(exprs) == 2):
            return False
    return all(isinstance(e, str) and EXPR.fullmatch(e) for e in exprs)


def valid_show(show):
    """True when `metrics.show` is well formed (see docs/configuration.md)."""
    return isinstance(show, list) and 0 < len(show) <= MAX_ITEMS and all(_item_ok(i) for i in show)


def valid_usage(spec):
    """True when `metrics.usage` maps some of USAGE to an EXPR (see docs/configuration.md)."""
    return (isinstance(spec, dict) and bool(spec) and set(spec) <= set(USAGE)
            and all(isinstance(e, str) and EXPR.fullmatch(e) for e in spec.values()))


def valid_in_flight(spec, usage):
    """True when `metrics.in_flight` names a path and its fields, next to a `generated` usage counter."""
    return (isinstance(spec, dict) and set(spec) == {"path", "busy", "generated"}
            and all(isinstance(v, str) for v in spec.values()) and spec["path"].startswith("/")
            and all(FIELD.fullmatch(spec[k]) for k in ("busy", "generated"))
            and isinstance(usage, dict) and "generated" in usage)
