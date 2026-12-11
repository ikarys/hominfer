"""`hominfer swap <id>`: ask the running launcher to swap the GPU to a model (for agents and scripts)."""
import json
import sys
import urllib.error
import urllib.request

from . import config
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
