"""Smoke-test actual desktop packages without an RA account or game image."""
import json
import itertools
from contextlib import contextmanager
import os
from pathlib import Path
import platform
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from launcher.achievements import claim_service


def package_command():
    dist = ROOT / "dist"
    if platform.system() == "Darwin":
        return [str(next(dist.glob("*.app/Contents/MacOS/PS2Servers")))]
    name = "PS2Servers.exe" if os.name == "nt" else "PS2Servers"
    if os.environ.get("PS2_BUILD_MODE") == "standalone":
        return [str(next(dist.glob("*.dist/" + name)))]
    return [str(dist / name)]


@contextmanager
def temporary_profile():
    directory = tempfile.TemporaryDirectory()
    try:
        yield directory.name
    finally:
        # Windows retains a process's cwd until final process teardown, which
        # can follow release of the service lock and sockets. Never ignore a
        # persistent lock: a surviving child must still fail this gate.
        deadline = time.monotonic() + 15
        while True:
            try:
                directory.cleanup()
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)


def report(proc, log):
    """Show what a failed or hung package printed, plus a native stack on macOS."""
    if proc.poll() is None:
        if platform.system() == "Darwin":
            with tempfile.TemporaryDirectory() as scratch:
                stack = Path(scratch) / "sample.txt"
                try:
                    subprocess.run(["sample", str(proc.pid), "2", "-file", str(stack)],
                                   timeout=60, check=False, capture_output=True)
                except (OSError, subprocess.SubprocessError):
                    pass  # never let sampling hide the package log or the original failure
                if stack.is_file():
                    sys.stderr.write("--- native stack ---\n" + stack.read_text(errors="replace") + "\n")
        if hasattr(signal, "SIGABRT") and os.name != "nt":
            # PYTHONFAULTHANDLER (set below) makes a source run print every
            # thread's Python stack on SIGABRT before it dies.
            proc.send_signal(signal.SIGABRT)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
    try:
        log.seek(0)
        sys.stderr.write("--- package output ---\n" + log.read().decode(errors="replace") + "\n")
    except (OSError, ValueError):
        pass
    sys.stderr.flush()


def check(command):
    for flag in ("--selfcheck-ra-resolver", "--selfcheck-ra-evaluator", "--selfcheck-ra-account"):
        subprocess.run(command + [flag], check=True, timeout=60)
    profiles = (("xerabora", "ranl"), ("xerabora", "ran2"), ("caduceus", "ranl"))
    for (mode, watch_format), owned, test_mode in itertools.product(profiles, (False, True), (False, True)):
        with temporary_profile() as temporary:
            root = Path(temporary)
            folder = root / "games"
            folder.mkdir()
            env = dict(os.environ, LOCALAPPDATA=temporary, APPDATA=temporary,
                       XDG_CONFIG_HOME=temporary, HOME=temporary, PS2SERVERS_RA_NO_BROWSER="1", PYTHONFAULTHANDLER="1")
            env.pop("PYTHONPATH", None)
            args = command + ["--serve", "retroachievements", "--mode", mode, "--no-sound"]
            if owned:
                args += ["--owned-runtime"]
            if test_mode:
                args += ["--test-mode"]
            if watch_format == "ran2":
                args += ["--watch-format", "ran2"]
            if mode == "caduceus":
                args += ["--games-folder", str(folder)]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            # The onefile child can retain stdout briefly after releasing its
            # service resources. Keep this delete-on-close file outside the
            # profile directory so Windows cleanup does not race that handle.
            with tempfile.TemporaryFile() as log, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as console:
                console.bind(("127.0.0.1", 0))
                console.settimeout(0.3)
                proc = subprocess.Popen(args, env=env, cwd=temporary, stdout=log, stderr=log,
                                        creationflags=flags)
                try:
                    deadline = time.monotonic() + 60
                    while True:
                        console.sendto(("RAP1 127.0.0.1 " + str(console.getsockname()[1])).encode(),
                                       ("127.0.0.1", 18194))
                        try:
                            if console.recvfrom(1024)[0].startswith(b"RAO1 OK"):
                                break
                        except (socket.timeout, ConnectionResetError):
                            pass
                        if time.monotonic() > deadline or proc.poll() is not None:
                            log.seek(0)
                            raise RuntimeError(log.read().decode(errors="replace"))
                    port_file = next(root.rglob("account-port"))
                    account_port = int(port_file.read_text("ascii"))
                    with urllib.request.urlopen("http://127.0.0.1:{}/state".format(account_port), timeout=3) as response:
                        state = json.load(response)
                    assert not state["login"]["ok"] and not state.get("lan", {}).get("on", False)
                    assert state["test_mode"] is test_mode
                    # No set loaded: neither runtime may fabricate a report.
                    try:
                        urllib.request.urlopen("http://127.0.0.1:{}/diagnostics".format(account_port), timeout=3)
                    except urllib.error.HTTPError as error:
                        assert error.code == 503, error.code
                    else:
                        raise AssertionError("Diagnostics must require an active set")
                    duplicate = subprocess.run(args, env=env, cwd=temporary, capture_output=True,
                                               timeout=30, creationflags=flags)
                    assert duplicate.returncode and b"already running" in duplicate.stderr, duplicate.stderr
                    if mode == "caduceus":
                        key = (folder / "ART/CADUCEUS.KEY").read_text("ascii").strip()
                        console.sendto(("CADA1 1 G 0 0 0 " + key).encode(), ("127.0.0.1", 18198))
                        # The pairing loop above sent one probe per 0.3 s until the
                        # engine answered, so late "RAO1 OK" replies can still be
                        # queued ahead of the answer. Read until the answer arrives.
                        reply_deadline = time.monotonic() + 10
                        while True:
                            try:
                                reply = console.recvfrom(1024)[0].rstrip(b"\0")
                            except (socket.timeout, ConnectionResetError):
                                if time.monotonic() > reply_deadline:
                                    raise
                                continue
                            if reply.startswith(b"CADB1"):
                                break
                        assert reply == b"CADB1 1 OFFLINE", reply
                except BaseException as error:
                    if not isinstance(error, RuntimeError):  # RuntimeError already carries the log
                        report(proc, log)
                    raise
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                    try:
                        proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        report(proc, log)
                        raise
                deadline = time.monotonic() + 15
                while True:
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                        if os.name == "nt":
                            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                        try:
                            probe.bind(("0.0.0.0", 18194))
                            break
                        except OSError:
                            if time.monotonic() > deadline:
                                raise RuntimeError("Achievement engine survived its supervisor")
                    time.sleep(0.1)
                while True:
                    try:
                        claim_service(port_file.parent).close()
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise RuntimeError("Supervisor retained its profile lock")
                        time.sleep(0.1)
            print("{}/{}/{}{}: startup, discovery, pairing, duplicate rejection, diagnostics and shutdown passed".format(
                mode, watch_format, "owned" if owned else "managed", "/test" if test_mode else ""), flush=True)


if __name__ == "__main__":
    check(sys.argv[1:] or package_command())
