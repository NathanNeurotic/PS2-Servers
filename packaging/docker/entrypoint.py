#!/usr/bin/env python3
"""Container entry point for PS2 Servers Core.

With no arguments it starts every server named in SERVERS (comma separated,
default "udpfs") and builds each command line from environment variables with
the same code the desktop launcher uses, so every desktop setting exists here
under the name <SERVER>_<FIELD>, for example SMBV3_PASSWORD or
UDPFS_PROTOCOL_MODE. Folder settings default to GAMES (/games).

With arguments it runs one server exactly as `ps2servers serve` would. The
variables above are not used then, except that UDPFS itself reads RO, as it
does outside the container; the command line says everything else:

    docker run IMAGE udpfs --root-dir /games --read-only

A variable that is set but empty counts as not set, as orchestrators often
pass empty values.
"""

import os
import signal
import subprocess
import sys
import threading

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if not os.path.isdir(os.path.join(APP_DIR, "launcher")):
    APP_DIR = os.path.dirname(os.path.dirname(APP_DIR))  # run from a checkout
sys.path.insert(0, APP_DIR)

from launcher.achievements import SignalStop  # noqa: E402
from launcher.servers import REGISTRY  # noqa: E402

TRUE = ("1", "true", "yes", "on")
FALSE = ("0", "false", "no", "off")  # an empty value keeps its default; spaces alone are refused
# Fields that take the shared games folder when nothing else is set.
GAMES_FIELDS = ("games_folder", "root_dir")
# A fixed UDPFS data port can be opened in a firewall or published.
CONTAINER_DEFAULTS = {("udpfs", "data_port"): "62967"}


def _flag(name, raw):
    text = raw.strip().lower()
    if text in TRUE:
        return True
    if text in FALSE:
        return False
    raise ValueError("{} must be 1 or 0, not {!r}".format(name, raw))


def server_values(key, environ):
    """The desktop card's values for one server, read from the environment."""
    games = environ.get("GAMES") or "/games"
    read_only = _flag("RO", environ.get("RO") or "1")
    values = {}
    for field in REGISTRY[key].fields:
        name = "{}_{}".format(key, field.key).upper()
        raw = environ.get(name) or CONTAINER_DEFAULTS.get((key, field.key))
        if raw is not None:
            values[field.key] = _flag(name, raw) if field.kind == "bool" else raw
        elif field.key in GAMES_FIELDS:
            values[field.key] = games
        elif field.key == "read_only":
            values[field.key] = read_only
        elif field.key == "allow_writes":
            values[field.key] = not read_only
        elif field.key == "verbose":
            values[field.key] = False  # container logs are kept; say less by default
        elif field.default is not None:
            values[field.key] = field.default
    if key == "udpbd" and not any(
            values.get(k) for k in ("image_file", "raw_device", "virtual_folder")):
        values["virtual_folder"] = games
    return values


def server_commands(environ):
    """[(key, argv)] for every server named in SERVERS."""
    keys = [k.strip().lower() for k in (environ.get("SERVERS") or "udpfs").split(",") if k.strip()]
    if not keys:
        raise ValueError("SERVERS is empty; name at least one of " + ", ".join(REGISTRY))
    commands = []
    for key in keys:
        if key not in REGISTRY:
            raise ValueError("SERVERS names {!r}; choose from {}".format(key, ", ".join(REGISTRY)))
        if key in [k for k, _ in commands]:
            raise ValueError("SERVERS names {} twice".format(key))
        commands.append((key, REGISTRY[key].build_argv(server_values(key, environ))))
    config = environ.get("XDG_CONFIG_HOME") or "/config"
    if "retroachievements" in keys and not os.access(config, os.W_OK | os.X_OK):
        raise ValueError("RetroAchievements keeps its sign-in in {0}, which user {1}:{2} "
                         "cannot write. Mount a folder that user owns at {0}."
                         .format(config, os.getuid(), os.getgid()))
    return commands


def _serve(key, args):
    return [sys.executable, os.path.join(APP_DIR, "ps2servers.py"), "serve", key, *args]


def _relay(key, stream):
    for line in stream:
        sys.stdout.write("[{}] {}".format(key, line))
        sys.stdout.flush()


def run_all(commands):
    """Run every server; stop them all when one exits or the container stops."""
    children = []
    for key, args in commands:
        print("[{}] starting: serve {} {}".format(key, key, _redact(args)), flush=True)
        child = subprocess.Popen(_serve(key, args), cwd=APP_DIR, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, errors="backslashreplace")
        threading.Thread(target=_relay, args=(key, child.stdout), daemon=True).start()
        children.append((key, child))

    stopping = SignalStop()  # Event.set() in a signal handler can deadlock against wait()
    for name in ("SIGTERM", "SIGINT"):
        signal.signal(getattr(signal, name), lambda *_: stopping.set())

    code = 0
    while not stopping.wait(0.5):
        ended = [(key, child) for key, child in children if child.poll() is not None]
        if ended:
            key, child = ended[0]
            code = child.returncode or 1
            print("[{}] exited with code {}; stopping the container".format(key, child.returncode),
                  flush=True)
            break
    for _, child in children:
        if child.poll() is None:
            child.terminate()  # the servers unwind on SIGTERM like Ctrl+C
    for _, child in children:
        try:
            child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    return code


def _redact(args):
    """The command line for the log, with any --user name:password hidden."""
    shown = list(args)
    for i, arg in enumerate(shown[:-1]):
        if arg == "--user":
            shown[i + 1] = shown[i + 1].split(":", 1)[0] + ":***"
    return " ".join(shown)


def main(argv=None, environ=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    environ = os.environ if environ is None else environ
    os.chdir(APP_DIR)
    if argv:
        # UDPFS reads RO itself here. An empty RO keeps the image's 1, as with the variables.
        if not os.environ.get("RO", "1").strip():
            os.environ["RO"] = "1"
        if argv[0].startswith("-"):  # --list, --selfcheck
            command = [sys.executable, os.path.join(APP_DIR, "ps2servers.py"), *argv]
        else:
            command = _serve(argv[0], argv[1:])
        os.execv(command[0], command)
    try:
        commands = server_commands(environ)
    except ValueError as error:
        print("error: {}".format(error), file=sys.stderr)
        return 2
    # RO is in each server's flags now. UDPFS would read it again, and then
    # UDPFS_READ_ONLY=0 could not make it writable.
    os.environ.pop("RO", None)
    if len(commands) == 1:
        key, args = commands[0]
        print("starting: serve {} {}".format(key, _redact(args)), flush=True)
        command = _serve(key, args)
        os.execv(command[0], command)
    return run_all(commands)


if __name__ == "__main__":
    sys.exit(main())
