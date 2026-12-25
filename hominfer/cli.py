"""Commands that talk to the running launcher (for agents and scripts): `hominfer swap <id>` swaps the GPU
to a model, `hominfer lease <id> -- <command...>` runs a command while it holds a lease on a model."""
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config
from .i18n import tr
from .infra.net import port_open
from .services.settings import Settings


def swap(argv):
    if len(argv) != 1:
        print("usage: hominfer swap <model id>", file=sys.stderr)
        return 2
    port = Settings(config.SETTINGS_FILE).listen()[1]  # the port chosen in the page, else the environment
    if not port_open(port):  # under WSL a closed local port hangs instead of refusing: fail fast
        print(f"hominfer is not reachable on port {port}", file=sys.stderr)
        return 1
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/swap/{argv[0]}", data=b"{}",
                                 headers={"content-type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=config.SWAP_TIMEOUT_S + 30) as r:
            print(r.read().decode())
            return 0
    except urllib.error.HTTPError as e:
        print(json.loads(e.read() or b"{}").get("error", e.reason), file=sys.stderr)
    except urllib.error.URLError as e:
        print(f"hominfer is not reachable on port {port}: {e.reason}", file=sys.stderr)
    return 1


LEASE_POLL_S = 0.5   # how often a waiting lease is looked at
LEASE_RENEW_S = 30   # well under the default lifetime of a lease (120 s)


def lease(argv):
    split = argv.index("--") if "--" in argv else len(argv)
    args, command, profile = argv[:split], argv[split + 1:], None
    if "--profile" in args[:-1]:
        i = args.index("--profile")
        profile = args[i + 1]
        del args[i:i + 2]
    port = Settings(config.SETTINGS_FILE).listen()[1]  # also sets the language of the messages
    if len(args) != 1 or args[0].startswith("-") or not command:
        return _fail(tr("cli.lease_usage"), 2)
    if not shutil.which(command[0]):
        return _fail(tr("cli.no_command", cmd=command[0]), 127)
    if not port_open(port):
        return _fail(tr("cli.unreachable", port=port))
    child = []

    def on_signal(sig, _frame):  # sent to this process only: pass it on, else give up waiting
        if not child:
            sys.exit(128 + sig)
        child[0].send_signal(sig)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)
    token = None
    try:
        held = _post(port, "/api/leases", {"model": args[0], "profile": profile, "holder": _holder(command)})
        token = held["token"]
        held = _wait_lease(port, args[0], held)
        if held["state"] == "failed":
            return _fail(held["error"])
        return _run_leased(port, args[0], held, command, child)
    except KeyboardInterrupt:
        return 128 + signal.SIGINT
    except urllib.error.HTTPError as e:
        return _fail(_error(e))
    except OSError:  # URLError, timeout
        return _fail(tr("cli.unreachable", port=port))
    finally:
        if token:
            try:
                _post(port, f"/api/leases/{token}/release")
            except OSError:
                pass  # it expires by itself


def _wait_lease(port, model, held):
    shown = None
    while held["state"] in ("queued", "loading"):
        if held["position"] not in (None, shown):
            shown = held["position"]
            print(tr("cli.lease_waiting", model=model, position=shown), file=sys.stderr)
        time.sleep(LEASE_POLL_S)
        held = _post(port, f"/api/leases/{held['token']}/renew")
    return held


def _run_leased(port, model, held, command, child):
    """Run the command, renewing the lease meanwhile; -> its exit code (128 + n when signal n ended it)."""
    done = threading.Event()

    def renew():
        while not done.wait(LEASE_RENEW_S):
            try:
                _post(port, f"/api/leases/{held['token']}/renew")
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return print(tr("cli.lease_lost", model=model), file=sys.stderr)
            except OSError:
                pass  # the launcher may be back for the next one
    try:
        child.append(subprocess.Popen(command, env=os.environ | {"HOMINFER_PORT_MODEL": str(held["port"])}))
    except OSError as e:
        return _fail(tr("cli.command_failed", error=e), 126)
    threading.Thread(target=renew, daemon=True).start()
    try:
        while True:
            try:
                code = child[0].wait()
                return code if code >= 0 else 128 - code
            except KeyboardInterrupt:
                pass  # the terminal sent Ctrl-C to the command too: the model is in use until it ends
    finally:
        done.set()


def _holder(command):
    """What the page and the errors show: the project folder, the command and its launcher's pid."""
    return f"{Path.cwd().name}: {Path(command[0]).name} ({os.getpid()})"[-200:]


def _post(port, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body or {}).encode(),
                                 headers={"content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def _error(e):
    """The launcher's message in an HTTP error."""
    try:
        return json.loads(e.read())["error"]
    except (ValueError, KeyError, TypeError):
        return e.reason


def _fail(message, code=1):
    print(message, file=sys.stderr)
    return code
