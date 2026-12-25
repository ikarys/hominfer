"""URL -> service call. A handler gets (app, match, body) and returns the JSON payload
(body: the JSON of a POST, the query parameters of a GET)."""
import re
import time
from dataclasses import dataclass
from typing import Callable

from ..services import folders
from . import presenters

OK = {"ok": True}


class NotFound(Exception):
    pass


@dataclass
class Route:
    method: str
    pattern: re.Pattern
    handler: Callable


def _model(app, mid):
    if mid not in app.registry.models:
        raise NotFound
    return mid


def _then_poll(app, result=OK):
    app.supervisor.poll()  # the page sees the new state at once
    return result


def _update(app, eid):
    if not app.registry.engines.get(eid, {}).get("repo"):
        raise NotFound
    app.updates.start(eid)
    return _then_poll(app)


def _check(app, eid):
    if not app.registry.engines.get(eid, {}).get("repo"):
        raise NotFound
    return app.updates.check(eid)


def _save_model(app, match, body):
    mid = match[1]
    if match[2]:
        app.editor.delete(mid)
    else:
        app.editor.save(mid, body)
    return OK


def _set_profile(app, match, body):
    if match[1] not in app.registry.cfg:
        raise NotFound
    app.editor.set_profile(match[1], body.get("name"), body.get("opts"))
    return OK


def _by_hand(app, action, mid, body):
    """{"force": true} next to the start options: do it even if it breaks a lease."""
    return app.leases.by_hand(action, _model(app, mid), body, body.pop("force", None) is True)


def _start_stop(app, match, body):
    action, mid = match[1], match[2]
    with _by_hand(app, action, mid, body):
        if action == "start":
            app.supervisor.start(mid, body)
        else:
            app.supervisor.stop(mid)
        return _then_poll(app)


def _swap_restart(app, match, body):
    action, mid = match[1], match[2]
    with _by_hand(app, action, mid, body):
        return getattr(app.swapper, action)(mid, body)


def _renew(app, match, body):
    lease = app.leases.renew(match[1])
    if not lease:
        raise NotFound
    return lease


def _download(app, body):
    app.downloads.start(str(body.get("repo", "")), [str(f) for f in body.get("files", [])])
    return OK


def _install(app, cid):
    gpu = app.supervisor.gpu_cached()
    app.catalog.install(cid, gpu)
    return OK


def _engine_params(app, eid, body):
    if eid not in app.registry.engines:
        raise NotFound
    app.registry.set_param_defaults(eid, body)  # {param: default}, "" removes the default
    return OK


def _events(app, body):
    try:
        since = int(body.get("since", 0))
    except ValueError:
        since = 0
    return app.events.since(since)


def _stats(app, query):
    """GET /api/stats?from=&to= (epoch seconds; default: the last 7 days)."""
    now = time.time()
    try:
        end = float(query.get("to", now))
        start = float(query.get("from", end - 7 * 86400))
    except ValueError:
        end, start = now, now - 7 * 86400
    return app.supervisor.stats.query(start, end) if app.supervisor.stats else {}


def _live(app, query):
    """GET /api/live?since= (epoch seconds; default: the whole buffer)."""
    try:
        since = float(query.get("since", 0))
    except ValueError:
        since = 0
    return app.live.since(since)


def _do(action):
    """A handler running action(app) and answering {"ok": true}."""
    def handler(app, match, body):
        action(app, match, body)
        return OK
    return handler


ROUTES = [
    Route("GET", re.compile(r"/api/status"), lambda app, m, b: presenters.status(app)),
    Route("GET", re.compile(r"/api/stats"), lambda app, m, b: _stats(app, b)),
    Route("GET", re.compile(r"/api/events"), lambda app, m, b: _events(app, b)),
    Route("GET", re.compile(r"/api/live"), lambda app, m, b: _live(app, b)),
    Route("GET", re.compile(r"/api/models"), lambda app, m, b: presenters.models(app)),
    Route("GET", re.compile(r"/api/library"), lambda app, m, b: presenters.library(app)),
    Route("GET", re.compile(r"/api/engines"), lambda app, m, b: presenters.engines(app)),
    Route("GET", re.compile(r"/api/logs/(\w+)"), lambda app, m, b: {"log": app.supervisor.log(_model(app, m[1]))}),
    Route("POST", re.compile(r"/api/model/(\w+)(/delete)?"), _save_model),
    Route("POST", re.compile(r"/api/profile/(\w+)"), _set_profile),
    Route("POST", re.compile(r"/api/hf/info"), lambda app, m, b: app.hub.check(str(b.get("repo", "")).strip())),
    Route("POST", re.compile(r"/api/hf/download"), lambda app, m, b: _download(app, b)),
    Route("POST", re.compile(r"/api/hf/cancel/(\d+)"), _do(lambda app, m, b: app.downloads.cancel(int(m[1])))),
    Route("POST", re.compile(r"/api/hf/dismiss/(\d+)"), _do(lambda app, m, b: app.downloads.dismiss(int(m[1])))),
    Route("POST", re.compile(r"/api/engines/([\w.-]+)/params"), lambda app, m, b: _engine_params(app, m[1], b)),
    Route("POST", re.compile(r"/api/engines/([\w.-]+)/check"), lambda app, m, b: _check(app, m[1])),
    Route("POST", re.compile(r"/api/engines/([\w.-]+)/update"), lambda app, m, b: _update(app, m[1])),
    Route("POST", re.compile(r"/api/engines/install/([\w.-]+)"), lambda app, m, b: _install(app, m[1])),
    Route("POST", re.compile(r"/api/library/delete"), _do(lambda app, m, b: app.library.delete(str(b.get("path", ""))))),
    Route("POST", re.compile(r"/api/reload"), _do(lambda app, m, b: app.registry.reload_models())),
    Route("GET", re.compile(r"/api/settings"), lambda app, m, b: app.settings.values),
    Route("GET", re.compile(r"/api/folders"), lambda app, m, b: folders.browse(b.get("path"))),
    Route("POST", re.compile(r"/api/settings"), _do(lambda app, m, b: app.settings.update(b))),
    Route("POST", re.compile(r"/api/(start|stop)/(\w+)"), _start_stop),
    Route("POST", re.compile(r"/api/(swap|restart)/(\w+)"), _swap_restart),
    Route("GET", re.compile(r"/api/leases"), lambda app, m, b: app.leases.list()),
    Route("POST", re.compile(r"/api/leases"), lambda app, m, b: app.leases.request(b)),
    Route("POST", re.compile(r"/api/leases/(\w+)/renew"), _renew),
    Route("POST", re.compile(r"/api/leases/(\w+)/release"), _do(lambda app, m, b: app.leases.release(m[1]))),
    Route("POST", re.compile(r"/api/command/(\w+)"),
          lambda app, m, b: app.supervisor.preview(_model(app, m[1]), b)),
]


def match(method, path):
    for route in ROUTES:
        if route.method == method and (m := route.pattern.fullmatch(path)):
            return route.handler, m
    return None, None
