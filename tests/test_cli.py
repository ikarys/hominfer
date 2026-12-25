"""`hominfer lease`: a real child process, against a fake launcher."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

PORT_ECHO = "import os, sys; print(os.environ['HOMINFER_PORT_MODEL']); sys.exit(7)"


@pytest.fixture
def launcher():
    """Answers each lease call with the next of `states` (the last one repeats) and records the calls."""
    calls, states = [], ["ready"]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            calls.append((self.path, body))
            state = states[0] if len(states) == 1 or self.path.endswith("/release") else states.pop(0)
            code = state if isinstance(state, int) else 200
            data = json.dumps({"error": "refused"} if code != 200 else {
                "token": "t0k", "model": "llm", "state": state, "port": 8000,
                "position": 1 if state == "queued" else None, "error": "boom" if state == "failed" else None}).encode()
            self.send_response(code)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    server.calls, server.states = calls, states
    yield server
    server.shutdown()


def spawn(launcher, tmp_path, *args):
    env = os.environ | {"HOMINFER_CONFIG_DIR": str(tmp_path), "HOMINFER_PORT": str(launcher.server_port)}
    return subprocess.Popen([sys.executable, "-m", "hominfer", "lease", *args], env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)


def run(launcher, tmp_path, *args):
    p = spawn(launcher, tmp_path, *args)
    out, err = p.communicate(timeout=20)
    return p.returncode, out, err


def paths(launcher):
    return [path for path, _body in launcher.calls]


def wait_for(cond):
    end = time.monotonic() + 10
    while not cond():
        assert time.monotonic() < end
        time.sleep(0.02)


def test_runs_the_command_with_the_port_then_releases_and_keeps_its_exit_code(launcher, tmp_path):
    code, out, _err = run(launcher, tmp_path, "llm", "--profile", "long", "--", sys.executable, "-c", PORT_ECHO)
    assert (code, out.strip()) == (7, "8000")
    assert paths(launcher) == ["/api/leases", "/api/leases/t0k/release"]
    body = launcher.calls[0][1]
    assert (body["model"], body["profile"]) == ("llm", "long") and body["holder"]


def test_waits_for_its_turn(launcher, tmp_path):
    launcher.states[:] = ["queued", "loading", "ready"]
    code, _out, err = run(launcher, tmp_path, "llm", "--", "true")
    assert code == 0 and "position 1" in err
    assert paths(launcher) == ["/api/leases", *["/api/leases/t0k/renew"] * 2, "/api/leases/t0k/release"]


def test_a_failed_lease_does_not_run_the_command(launcher, tmp_path):
    launcher.states[:] = ["failed"]
    code, out, err = run(launcher, tmp_path, "llm", "--", "echo", "ran")
    assert (code, out) == (1, "") and "boom" in err
    assert paths(launcher)[-1].endswith("/release")


def test_a_refused_request_shows_the_launcher_message(launcher, tmp_path):
    launcher.states[:] = [409]
    code, _out, err = run(launcher, tmp_path, "nope", "--", "true")
    assert code == 1 and "refused" in err and len(launcher.calls) == 1


@pytest.mark.parametrize("args, expected", [
    ([], 2), (["llm"], 2), (["llm", "--"], 2), (["--", "true"], 2), (["a", "b", "--", "true"], 2),
    (["llm", "--profile", "--", "true"], 2), (["llm", "--", "no-such-command-here"], 127)])
def test_bad_command_lines_ask_for_no_lease(launcher, tmp_path, args, expected):
    assert run(launcher, tmp_path, *args)[0] == expected
    assert launcher.calls == []


@pytest.mark.parametrize("sig, group, expected", [
    (signal.SIGINT, True, 130),    # Ctrl-C: the terminal signals the command too
    (signal.SIGTERM, False, 143)])
def test_a_signal_ends_the_command_and_releases(launcher, tmp_path, sig, group, expected):
    p = spawn(launcher, tmp_path, "llm", "--", "sh", "-c", "echo up; exec sleep 30")
    assert p.stdout.readline() == "up\n"
    time.sleep(0.1)
    os.killpg(p.pid, sig) if group else os.kill(p.pid, sig)
    p.communicate(timeout=10)
    assert p.returncode == expected
    assert paths(launcher)[-1].endswith("/release")


@pytest.mark.parametrize("sig, expected", [(signal.SIGINT, 130), (signal.SIGTERM, 143)])
def test_a_signal_while_waiting_releases_the_place_in_the_queue(launcher, tmp_path, sig, expected):
    launcher.states[:] = ["queued"]
    p = spawn(launcher, tmp_path, "llm", "--", "echo", "ran")
    wait_for(lambda: len(launcher.calls) >= 2)
    os.kill(p.pid, sig)
    out, _err = p.communicate(timeout=10)
    assert (p.returncode, out) == (expected, "")
    assert paths(launcher)[-1].endswith("/release")
