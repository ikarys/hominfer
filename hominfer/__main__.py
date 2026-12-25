"""Entry point: the `hominfer` command or python -m hominfer."""
import os
import signal
import sys
import threading

from . import config
from .app import build
from .web.server import serve


def main():
    if sys.argv[1:2] in (["swap"], ["lease"]):
        from . import cli
        sys.exit(getattr(cli, sys.argv[1])(sys.argv[2:]))
    config.migrate_legacy_config()
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    app = build()
    host, port = app.settings.listen()
    server = serve(app, host, port)

    def stop(*_):
        app.supervisor.shutdown()
        os._exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop)
    app.supervisor.poll()
    threading.Thread(target=app.supervisor.run_forever, args=(config.POLL_S,), daemon=True).start()
    threading.Thread(target=app.leases.run_forever, daemon=True).start()
    threading.Thread(target=app.live.run_forever, daemon=True).start()
    print(f"Hominfer: http://{host}:{port}   (Ctrl+C to stop)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
