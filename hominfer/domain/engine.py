"""Inference engines (engines.json): validation and command building.

An engine = how to run one kind of model: command, env, health check, params. Engines are
declared by hand (never by the page): the page picks an engine for a model, never a command.
Placeholders in command / env: {port} {file} {file_name} {file_dir} {models_dir} {model_id}
and every param ({ctx}...). Optional param: an env var or argument that ends up empty is
dropped, and so is a group of arguments (a list inside command) with any empty placeholder.
"""
import re
from pathlib import Path

from ..errors import LaunchError
from ..i18n import tr
from . import metrics, sessions

PLACEHOLDER = re.compile(r"\{(\w+)\}")
BUILTIN_VARS = {"port", "file", "file_name", "file_dir", "models_dir", "model_id"}
WORD = re.compile(r"\w+")
# a model uses its "auto" device on GPU only if this much VRAM stays free on top of its own
AUTO_DEVICE_MARGIN_MIB = 1536
SECRET = re.compile(r"(?:^|[-_])(?:key|token|secret|password|passwd)$", re.I)  # --api-key, HF_TOKEN; not --draft-tokens


def redact(argv, env=None):
    """Copy argv/env with secret values replaced by '***'."""
    out = []
    skip_next = False
    for a in argv:
        if skip_next:
            out.append("***")
            skip_next = False
            continue
        if isinstance(a, str) and a.startswith("-"):
            prefix, sep, _ = a.partition("=")
            if SECRET.search(prefix.lstrip("-")):
                if sep:
                    out.append(prefix + "=***")
                else:
                    out.append(a)
                    skip_next = True
                continue
        out.append(a)
    env = dict(env) if env else {}
    return out, {k: ("***" if SECRET.search(k) else v) for k, v in env.items()}


def expand(s):
    """'~/x' -> '/home/me/x' (only a leading ~/, as in the JSON files)."""
    return str(Path.home() / s[2:]) if isinstance(s, str) and s.startswith("~/") else s


def flat(command):
    return [x for a in command for x in (a if isinstance(a, list) else [a])]


def validate(eid, e):
    """Raise LaunchError on the first problem of a raw engines.json entry."""
    def need(cond, msg_key, /, **kw):
        if not cond:
            raise LaunchError(tr("cfg.engines_prefix", id=eid, msg=tr(msg_key, **kw)))
    need(re.fullmatch(r"[\w.-]+", eid), "cfg.engine_id")
    need(isinstance(e.get("label"), (str, dict)) and e["label"], "cfg.label_missing")
    command = e.get("command")
    need(isinstance(command, list) and command and isinstance(command[0], str)
         and all(isinstance(a, str) or isinstance(a, list) and all(isinstance(x, str) for x in a) for a in command),
         "cfg.command")
    env = e.get("env", {})
    need(isinstance(env, dict) and all(isinstance(v, str) for v in env.values()), "cfg.env")
    need(isinstance(e.get("procs"), list) and e["procs"], "cfg.procs")
    need(isinstance(e.get("restart", True), bool), "cfg.restart")
    for k in ("health", "endpoint"):
        need(str(e.get(k, "")).startswith("/"), "cfg.http_path", key=k)
    if "metrics" in e:
        m = e["metrics"]
        need(isinstance(m, dict) and str(m.get("path", "")).startswith("/") and metrics.valid_show(m.get("show")),
             "cfg.metrics", max=metrics.MAX_ITEMS, units=", ".join(metrics.UNITS))
        need("sessions" not in m or sessions.valid_spec(m["sessions"]), "cfg.metrics_sessions")
        need("usage" not in m or metrics.valid_usage(m["usage"]), "cfg.metrics_usage", keys=", ".join(metrics.USAGE))
        need("in_flight" not in m or metrics.valid_in_flight(m["in_flight"], m.get("usage")), "cfg.metrics_in_flight")
    params = e.get("params", {})
    need(isinstance(params, dict) and all(WORD.fullmatch(k) for k in params), "cfg.params_keys")
    need(e.get("device_param") in (None, *params), "cfg.device_param")
    for arg in [*flat(command), *env.values()]:
        for var in PLACEHOLDER.findall(arg):
            need(var in BUILTIN_VARS or var in params, "cfg.placeholder", var="{" + var + "}",
                 builtins=", ".join(sorted(BUILTIN_VARS)))


def normalize(e):
    """Validated raw entry -> the form the launcher uses (params as dicts, derived fields)."""
    e = dict(e)
    e["params"] = {k: v if isinstance(v, dict) else {"label": v} for k, v in e.get("params", {}).items()}
    e["file_ext"] = e.get("file_ext", [])
    e["needs_file"] = bool(e["file_ext"])
    if e.get("repo"):
        e["repo"] = expand(e["repo"])
    return e


MAX_DEFAULT = 200


def with_default(raw, eid, key, value):
    """Raw engines.json content -> a copy where param `key` of engine `eid` has the default `value`
    ("" removes it). Only that field can change: the page never edits a command or an env."""
    def need(cond, msg_key, /, **kw):
        if not cond:
            raise LaunchError(tr(msg_key, **kw))
    need(eid in raw, "cfg.unknown_engine", engines=", ".join(raw))
    params = raw[eid].get("params", {})
    need(key in params, "cfg.unknown_param", engine=eid, key=key, params=", ".join(params))
    need(isinstance(value, str) and len(value) <= MAX_DEFAULT and not any(ord(c) < 32 or ord(c) == 127 for c in value),
         "cfg.bad_value", key=key, value=repr(value)[:40])
    spec = params[key]
    allowed = [v[0] if isinstance(v, list) else v for v in spec.get("values", [])] if isinstance(spec, dict) else []
    need(not value or not allowed or value in allowed, "cfg.value_not_allowed",
         key=key, value=value, allowed=", ".join(allowed))
    spec = dict(spec) if isinstance(spec, dict) else {"label": spec}
    if value:
        spec["default"] = value
    else:
        spec.pop("default", None)
    return {**raw, eid: {**raw[eid], "params": {**params, key: spec}}}


def uses_gpu(e, params):
    """A model started with these params uses the GPU: always, unless its engine has a device param set
    to cpu ("auto" may pick the GPU)."""
    dev = e.get("device_param")
    return not dev or params.get(dev, e["params"][dev].get("default", "")) != "cpu"


def build_command(e, mid, model, params, *, vram_need, free_vram, models_dir):
    """Engine + models.json entry + chosen params -> (argv, env, VRAM to reserve).

    vram_need: VRAM the model needs on GPU; free_vram: VRAM free now (for device "auto")."""
    p = {k: spec.get("default", "") for k, spec in e["params"].items()} | params
    dev = e.get("device_param")
    if dev:
        if p[dev] == "auto":
            p[dev] = "cuda" if free_vram >= vram_need + AUTO_DEVICE_MARGIN_MIB else "cpu"
        if p[dev] == "cpu":
            vram_need = 0
    values = {k: str(spec.get("map", {}).get(p[k], p[k])) for k, spec in e["params"].items()}
    f = Path(model["file"]) if model.get("file") else None
    values |= {"port": str(model["port"]), "models_dir": str(models_dir), "model_id": mid,
               "file": str(f or ""), "file_name": f.name if f else "", "file_dir": str(f.parent) if f else ""}

    def sub(s):
        return PLACEHOLDER.sub(lambda m: values[m.group(1)], expand(s))

    def has_empty(s):
        return any(not values[v] for v in PLACEHOLDER.findall(s))
    argv = []
    for a in e["command"]:
        if isinstance(a, list):
            if not any(has_empty(x) for x in a):
                argv += [sub(x) for x in a]
        elif sub(a):
            argv.append(sub(a))
    argv += [str(a) for a in model.get("extra_args", [])]
    env = {k: v for k, v in ((k, sub(v)) for k, v in e.get("env", {}).items()) if v}
    return argv, env, vram_need
