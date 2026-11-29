"""Check for, download and install a newer stable PS2 Servers release.

Only packaged builds update themselves; a source checkout updates with git.
The steps are:

1. Ask GitHub for the latest stable release (never a pre-release).
2. Pick the one asset that matches how this copy was packaged.
3. Download it and its .sha256.txt, and refuse it unless the hashes match.
4. Unpack it into a temporary folder.
5. Start a small helper script, then quit. The helper waits for this process
   to exit (a running program cannot be overwritten on Windows, and on Linux
   writing to a running binary fails), copies the new files over the old ones
   in place, and starts the program again.

Nothing beside the program is renamed, no backup copy is written, and files
the release does not contain (settings, the portable data folder, an older
backup someone made by hand) are left alone. The one exception is macOS: the
.app bundle is removed and copied fresh, because macOS caches a signed
binary's signature by file and kills a binary that was rewritten in place.
"""

import hashlib
import http.client
import json
import os
import platform
import re
import shutil
import ssl
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

from .release_metadata import DISPLAY_VERSION

REPO = "NathanNeurotic/PS2-Servers"
LATEST_API = "https://api.github.com/repos/{}/releases/latest".format(REPO)
RELEASES_PAGE = "https://github.com/{}/releases".format(REPO)
USER_AGENT = "PS2-Servers-updater"


class UpdateError(Exception):
    """A step failed; the message is shown to the user as-is."""


# -- versions ---------------------------------------------------------------- #
def parse_version(text):
    """'v0.9.8' -> (0, 9, 8). None when it is not a plain dotted number."""
    match = re.fullmatch(r"v?(\d+(?:\.\d+)*)", str(text or "").strip())
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(latest, current=DISPLAY_VERSION):
    """True when stable `latest` is newer than the installed `current`.

    `latest` must be a plain dotted number (a stable tag). `current` may carry
    a qualifier ("0.9.8-rc1"); a test build is older than the stable release
    of the same number, so that release is offered to it.
    """
    new = parse_version(latest)
    match = re.match(r"v?(\d+(?:\.\d+)*)(.*)", str(current or "").strip())
    if new is None or not match:
        return False
    old = tuple(int(part) for part in match.group(1).split("."))
    width = max(len(new), len(old))
    new, old = new + (0,) * (width - len(new)), old + (0,) * (width - len(old))
    return new > old or (new == old and bool(match.group(2)))


# -- which download matches this copy ---------------------------------------- #
class Install:
    """What to download and where it goes.

    mode "file": the asset replaces one file (Linux single binary, AppImage).
    mode "dir":  the asset is an archive whose top folder is copied over
                 `target`, a folder (Windows zips, Linux portable tar).
    mode "app":  a macOS zip holding one .app that replaces `target`.
    `launch` is what the helper starts once the copy is done.
    """

    def __init__(self, asset, mode, target, launch):
        self.asset = asset
        self.mode = mode
        self.target = target
        self.launch = launch

    def __repr__(self):
        return "Install({!r}, {!r}, {!r})".format(self.asset, self.mode, self.target)


def _is_onefile(folder, environ, python_exe=None):
    """Onefile or standalone build, told apart without portable.txt (that
    marker only says where settings live, and users may delete it).

    The onefile launcher unpacks Python to a temporary folder and says so in
    NUITKA_ONEFILE_PARENT; a standalone build's Python sits beside the program.
    """
    if environ.get("NUITKA_ONEFILE_PARENT") or environ.get("NUITKA_ONEFILE_BINARY"):
        return True
    python_exe = python_exe or sys.executable
    return os.path.dirname(os.path.abspath(python_exe)) != os.path.abspath(folder)


def detect_install(system=None, machine=None, exe=None, environ=None, pointer_bits=None,
                   onefile=None):
    """The Install for this packaged copy, or None when it cannot update itself
    (a source checkout, or a platform with no matching release download)."""
    system = system or platform.system()
    machine = (machine or platform.machine() or "").lower()
    environ = os.environ if environ is None else environ
    if exe is None:
        from .servers import frozen_self_exe, is_frozen
        if not is_frozen():
            return None
        exe = frozen_self_exe()
    exe = os.path.abspath(exe)
    folder = os.path.dirname(exe)
    standalone = not (_is_onefile(folder, environ) if onefile is None else onefile)

    if system == "Windows":
        bits = pointer_bits or struct.calcsize("P") * 8
        arch = "x64" if bits == 64 else "x86"
        name = "PS2Servers-windows-{}{}.zip".format(arch, "-portable" if standalone else "")
        return Install(name, "dir", folder, exe)

    if system == "Linux":
        if machine not in ("x86_64", "amd64"):
            return None
        appimage = environ.get("APPIMAGE", "")
        if appimage:
            appimage = os.path.abspath(appimage)
            return Install("PS2Servers-x86_64.AppImage", "file", appimage, appimage)
        if standalone:
            return Install("PS2Servers-linux-x64-portable.tar.gz", "dir", folder, exe)
        return Install("PS2Servers-linux-x64", "file", exe, exe)

    if system == "Darwin":
        app = folder
        while app and not app.endswith(".app"):
            parent = os.path.dirname(app)
            if parent == app:
                return None
            app = parent
        if not app:
            return None
        arch = "arm64" if machine == "arm64" else "x64"
        return Install("PS2Servers-macos-{}.zip".format(arch), "app", app, app)

    return None


# -- GitHub ------------------------------------------------------------------ #
# A packaged build's OpenSSL looks for certificates where the build machine
# kept them. When it found none up front, also try where this system keeps them.
_CA_BUNDLES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt",
               "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/ca-bundle.pem")


def _tls_context():
    context = ssl.create_default_context()
    if not context.cert_store_stats().get("x509_ca"):
        for bundle in _CA_BUNDLES:
            if os.path.isfile(bundle):
                try:
                    context.load_verify_locations(cafile=bundle)
                    break
                except (OSError, ssl.SSLError):
                    continue
    return context


def _open(url, timeout=30):
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(request, timeout=timeout, context=_tls_context())


def fetch_latest():
    """{'tag', 'page', 'assets': {name: url}} for the latest stable release."""
    try:
        with _open(LATEST_API, timeout=20) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise UpdateError("Could not reach GitHub to check for updates:\n{}".format(e))
    return parse_release(data)


def parse_release(data):
    if not isinstance(data, dict) or not data.get("tag_name"):
        raise UpdateError("GitHub sent an unexpected answer about the latest release.")
    # /releases/latest never returns these, but a stable copy must never be
    # offered one, so check rather than trust.
    if data.get("prerelease") or data.get("draft"):
        raise UpdateError("The latest release is marked as a pre-release; not updating.")
    assets = {}
    for asset in data.get("assets") or []:
        name, url = asset.get("name"), asset.get("browser_download_url")
        if name and url:
            assets[name] = url
    return {"tag": data["tag_name"], "page": data.get("html_url") or RELEASES_PAGE,
            "assets": assets}


def parse_checksum(text, asset_name):
    """The sha256 hex from a '<hash>  <name>' line (or a bare hash)."""
    for line in str(text or "").splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        digest = parts[0].lower()
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            continue
        if len(parts) == 1 or parts[-1].lstrip("*") == asset_name:
            return digest
    raise UpdateError("The checksum file for {} has no usable SHA-256.".format(asset_name))


def download(url, path, progress=None):
    """Stream url to path, returning its sha256 hex. progress(done, total)."""
    digest = hashlib.sha256()
    try:
        with _open(url, timeout=60) as response, open(path, "wb") as out:
            total = int(response.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except (OSError, http.client.HTTPException) as e:
        raise UpdateError("Download failed:\n{}".format(e))
    return digest.hexdigest()


def fetch_text(url):
    try:
        with _open(url, timeout=20) as response:
            return response.read(4096).decode("utf-8", "replace")
    except (OSError, http.client.HTTPException) as e:
        raise UpdateError("Could not download the checksum:\n{}".format(e))


# -- unpacking --------------------------------------------------------------- #
def _inside(root, name):
    path = os.path.realpath(os.path.join(root, name))
    root = os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


def extract(archive, dest, system=None):
    """Unpack a release archive into dest, refusing paths that escape it."""
    system = system or platform.system()
    os.makedirs(dest, exist_ok=True)
    try:
        if archive.endswith((".tar.gz", ".tgz")):
            with tarfile.open(archive, "r:gz") as tar:
                for member in tar.getmembers():
                    if not _inside(dest, member.name) or member.isdev():
                        raise UpdateError("The download contains an unsafe path: " + member.name)
                    if member.issym() or member.islnk():
                        link = os.path.join(os.path.dirname(member.name), member.linkname)
                        if os.path.isabs(member.linkname) or not _inside(dest, link):
                            raise UpdateError("The download contains an unsafe link: " + member.name)
                if hasattr(tarfile, "data_filter"):
                    tar.extractall(dest, filter="data")
                else:
                    tar.extractall(dest)
        elif system == "Darwin":
            # ditto keeps the .app's symlinks and permissions; zipfile drops both.
            subprocess.run(["ditto", "-x", "-k", archive, dest], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        else:
            with zipfile.ZipFile(archive) as zf:
                for name in zf.namelist():
                    if not _inside(dest, name):
                        raise UpdateError("The download contains an unsafe path: " + name)
                zf.extractall(dest)
    except (OSError, tarfile.TarError, zipfile.BadZipFile, subprocess.CalledProcessError) as e:
        raise UpdateError("Could not unpack the download:\n{}".format(e))


def payload_root(dest, mode):
    """The folder (mode dir) or .app (mode app) inside an unpacked archive."""
    entries = [e for e in os.listdir(dest) if not e.startswith("__MACOSX")]
    if mode == "app":
        apps = [e for e in entries if e.endswith(".app")]
        if len(apps) != 1:
            raise UpdateError("The download does not hold exactly one .app.")
        return os.path.join(dest, apps[0])
    if len(entries) == 1 and os.path.isdir(os.path.join(dest, entries[0])):
        return os.path.join(dest, entries[0])
    raise UpdateError("The download is not laid out as expected (one top folder).")


# -- the helper that finishes the job after we quit -------------------------- #
WINDOWS_HELPER = r"""@echo off
rem PS2 Servers update helper: %1 pid, %2 second pid or 0, %3 new files,
rem %4 install folder, %5 program to start, %6 temp folder to remove.
setlocal
set /a tries=0
:wait
tasklist /FI "PID eq %~1" 2>nul | find " %~1 " >nul && goto sleep
if not "%~2"=="0" tasklist /FI "PID eq %~2" 2>nul | find " %~2 " >nul && goto sleep
goto copy
:sleep
set /a tries+=1
if %tries% GEQ 120 goto copy
ping -n 2 127.0.0.1 >nul
goto wait
:copy
robocopy "%~3" "%~4" /E /R:30 /W:1 /NP /NJH /NJS >> "%~6\update-log.txt" 2>&1
if errorlevel 8 goto failed
start "" "%~5"
rmdir /s /q "%~6"
exit /b 0
:failed
echo Update copy failed. The new files are still in "%~3". >> "%~6\update-log.txt"
start "" notepad "%~6\update-log.txt"
start "" "%~5"
exit /b 1
"""

UNIX_HELPER = r"""#!/bin/sh
# PS2 Servers update helper: $1 pid, $2 second pid or 0, $3 mode (file|dir|app),
# $4 new file/folder, $5 target, $6 program to start, $7 temp folder to remove.
log="$7/update-log.txt"
n=0
while kill -0 "$1" 2>/dev/null || { [ "$2" != 0 ] && kill -0 "$2" 2>/dev/null; }; do
    n=$((n + 1)); [ "$n" -ge 120 ] && break; sleep 1
done
copy() {
    case "$3" in
        # cat writes into the existing file: same file, same permissions.
        file) cat "$4" > "$5" ;;
        dir)  cp -Rf "$4"/. "$5"/ ;;
        app)  rm -rf "$5" && ditto "$4" "$5" ;;
    esac
}
n=0
until copy "$@" >>"$log" 2>&1; do
    n=$((n + 1))
    if [ "$n" -ge 30 ]; then
        echo "Update copy failed. The new files are still in $4" >>"$log"
        exit 1
    fi
    sleep 1
done
if [ "$3" = app ]; then
    open "$6"
else
    nohup "$6" >/dev/null 2>&1 &
fi
rm -rf "$7"
"""


def _watch_pids():
    """This process, plus the onefile bootstrap that holds the binary open."""
    parent = os.environ.get("NUITKA_ONEFILE_PARENT", "")
    second = int(parent) if parent.isdigit() and int(parent) != os.getpid() else 0
    return os.getpid(), second


def start_helper(install, payload, workdir, system=None):
    """Write and start the helper. It runs on after this process exits."""
    system = system or platform.system()
    pid, second = _watch_pids()
    if system == "Windows":
        script = os.path.join(workdir, "apply-update.cmd")
        # Paths travel as arguments, so the script itself is plain ASCII.
        with open(script, "w", encoding="ascii", newline="\r\n") as f:
            f.write(WINDOWS_HELPER)
        # cmd /c keeps the quotes around each path only when the whole command
        # is wrapped in one more pair; without it a path with a space breaks.
        inner = subprocess.list2cmdline([script, str(pid), str(second),
                                         payload, install.target, install.launch, workdir])
        command = 'cmd.exe /d /c "{}"'.format(inner)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        # Leave the onefile launcher's job, if it has one, so the helper is
        # not killed with it. A job that forbids that refuses the flag; then
        # start without it.
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        try:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True,
                             creationflags=flags | breakaway)
            return
        except OSError:
            pass
        kwargs = {"creationflags": flags}
    else:
        script = os.path.join(workdir, "apply-update.sh")
        with open(script, "w", encoding="utf-8") as f:
            f.write(UNIX_HELPER)
        command = ["/bin/sh", script, str(pid), str(second), install.mode,
                   payload, install.target, install.launch, workdir]
        kwargs = {"start_new_session": True}
    try:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True, **kwargs)
    except OSError as e:
        raise UpdateError("Could not start the update helper:\n{}".format(e))


def check_writable(install):
    """Fail early, before downloading, when the install folder is read-only
    (for example Program Files without admin rights)."""
    folder = install.target if install.mode == "dir" else os.path.dirname(install.target)
    try:
        with tempfile.TemporaryFile(dir=folder):
            pass
    except OSError:
        raise UpdateError(
            "PS2 Servers cannot write to its own folder:\n{}\n\n"
            "Move it somewhere you can write to, or download the update by hand.".format(folder))


def _tree_size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def check_space(install, payload):
    """Files are overwritten in place, so a disk that fills up halfway would
    leave a broken program. Refuse before quitting unless the new files fit
    in the free space alone (the space the old files free up is a bonus)."""
    folder = install.target if install.mode == "dir" else os.path.dirname(install.target)
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return
    need = _tree_size(payload) + 8 * 1024 * 1024
    if free < need:
        raise UpdateError(
            "Not enough free space to install the update in\n{}\n\n"
            "It needs about {} MB; {} MB is free.".format(
                folder, need // 1048576, free // 1048576))


def _keep_settings_choice(install, payload):
    """Standalone archives ship portable.txt. A user who deleted it chose
    per-user settings; copying it back would switch them to the old data
    folder. Drop it from the (temporary) payload when the install has none."""
    if install.mode != "dir":
        return
    marker = os.path.join(payload, "portable.txt")
    if os.path.isfile(marker) and not os.path.exists(os.path.join(install.target, "portable.txt")):
        os.remove(marker)


def prepare(install, release, progress=None):
    """Download, verify and unpack. Returns (payload path, temp folder)."""
    url = release["assets"].get(install.asset)
    sums = release["assets"].get(install.asset + ".sha256.txt")
    if not url or not sums:
        raise UpdateError("Release {} has no {} download (or its checksum).".format(
            release["tag"], install.asset))
    check_writable(install)
    workdir = tempfile.mkdtemp(prefix="ps2servers-update-")
    try:
        expected = parse_checksum(fetch_text(sums), install.asset)
        archive = os.path.join(workdir, install.asset)
        actual = download(url, archive, progress)
        if actual != expected:
            raise UpdateError("The download does not match its published SHA-256, "
                              "so it was not installed.\n\nexpected {}\ngot      {}".format(expected, actual))
        if install.mode == "file":
            os.chmod(archive, 0o755)
            check_space(install, archive)
            return archive, workdir
        unpacked = os.path.join(workdir, "new")
        extract(archive, unpacked)
        os.remove(archive)
        payload = payload_root(unpacked, install.mode)
        _keep_settings_choice(install, payload)
        check_space(install, payload)
        return payload, workdir
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
