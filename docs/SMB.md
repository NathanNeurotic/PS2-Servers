# SMB setup: choose the dialect your client supports

Desktop/Core has SMBv1, SMBv2, and SMBv3. Edge provides SMBv1 only.
An SMBv1-only PS2 loader cannot connect to SMB2/3 simply because both servers
share the same folder. Use the loader's supported protocol.

## SMBv1 for traditional OPL clients

Select the parent of `DVD/` and `CD/` as the games folder, start the SMBv1 card,
and copy the running card's IP, port and share into the loader. Use address type
IP, user `guest`, and a blank password. The share name defaults to `games`.

**Port defaults depend on the entry point:**

| Entry point | Default TCP port |
|---|---|
| Desktop SMBv1 card | 1025 |
| Core `serve smbv1` / standalone Python script | 1111 |
| `Start-SMB-Server.bat` | 1111 |
| Edge `smb` | 1111 |

Saved settings and explicit arguments override these defaults. The Python SMBv1
server may move forward to a free port when the requested port is occupied;
use the port it actually prints. Two servers cannot share the same listening
address/port. See [the standalone guide](../smbv1_server/README.md).

**CHD and CSO (opt-in, Desktop/Core SMBv1 only).** Tick **Decompress CHD/CSO**
on the SMBv1 card, or pass `--enable-compression` to the script, and
`Game.chd` / `Game.cso` are listed as `Game.iso` and decompressed as the console
reads them. They are always read-only. A real `Game.iso` beside them wins. ZSO is
sent unchanged, because OPL decodes ZSO itself. The decoders are the same ones
UDPFS and HTTP use. Off by default; not yet tested on a console. The SMBv2/SMBv3
server and Edge do not decompress over SMB.

## SMB2 and SMB3

Use these cards only for a compatible client. SMBv2 negotiates up to SMB 2.1;
SMBv3 allows up to SMB 3.0.2. Both cards use the same implementation and default
to TCP 1445. Start only one on that port, or give each a different port.

Choose a games folder, enter a username (default `ps2`) and a password, then
start. The advanced **No password (anyone on the network can read it)** option
explicitly enables an open share. It removes the authentication requirement;
the separate **Read-only** control determines whether writes are allowed.
Without both a username and a password, and with **No password** unticked,
Start refuses and says why, instead of starting a server that exits at once.

Windows Explorer uses TCP 445 rather than a custom SMB port. The optional
**Take port 445 (admin)** setting temporarily stops Windows File Sharing to
free that port. Stopping the LanmanServer service alone is not enough on
Windows 10 and 11, because the SMB kernel drivers (`srv`, `srv2`, `srvnet`)
keep 445 bound, so the launcher pauses those too, in dependency order, and
only when the port is still busy after the service has stopped. It can still
fail if something else holds the port, and then names what does.
**Stop** starts the drivers and Windows File Sharing again before the server
exits. The launcher waits up to 20 seconds for that; only if the server is
ended before it finishes (a crash, or Task Manager) does file sharing stay
stopped until the next reboot. A client that supports a custom port can use
1445 without that setup. These modes do not enable the Windows SMB1 optional
feature.

On port 445 Windows first sends an SMB1-framed negotiate; the server answers
it with the SMB2 wildcard so the client moves to SMB2 without SMB1 being
enabled. Windows 11 also requires every message to be signed. A password card
signs (SMB 2.1 with HMAC-SHA256, SMB 3.x with AES-CMAC), so
`net use \\<PC>\games <password> /user:<user>` and Explorer work. A **No
password** card logs the client on as a guest, and guest sessions cannot be
signed, so Windows refuses them unless the `AllowInsecureGuestAuth` policy is
set; use a password card from Windows.

The launcher saves credentials in its per-user configuration. Treat that file
as private, and avoid including credentials or the full saved configuration in
bug reports. Authentication is not a reason to expose the server to the internet.

## Neutrino SMB

[Neutrino](https://github.com/ps2max32/neutrino)'s SMB driver
([ps2max32/neutrino PR #236](https://github.com/ps2max32/neutrino/pull/236), by
Ronnie Sahlberg — [@sahlberg](https://github.com/sahlberg); merged 2026-10-31)
reads games with [usmb2](https://github.com/sahlberg/usmb2). Install the complete
Neutrino folder from [v1.9.0-beta](https://github.com/ps2max32/neutrino/releases/tag/v1.9.0-beta)
or a later build that includes the SMB driver. The separate development release
tagged `latest` at commit `7be8de2` predates the driver. Use these settings:

| Setting | Value |
|---|---|
| Card | **SMBv3**, or **SMBv1**: the SMBv1 card hands an SMB2/3 client on its port to the SMB2/3 server, over the same share and login, so one card on 445 serves OPL's SMBv1 core and Neutrino. usmb2 offers only SMB 3.0, so the SMBv2 card refuses it and says so in the log. |
| Port | **445**. The driver has no port setting. |
| Share | The share name the loader passes (`share=` in `bsd-smb.toml`). Set on the card's **Share name** box (default `games`); case does not matter. |
| Login | The card's username and password, or a **No password** card with any user, such as Neutrino's default `guest` and a blank password. Neutrino keeps at most 31 bytes of the user name and of the password, and hashes the password byte by byte rather than as UTF-8, so use plain ASCII for both, 31 characters or fewer. |

Port 445 on each OS:

- **Windows:** tick **Take port 445 (admin)** and run as Administrator. Windows
  file sharing is paused while the card runs and restarted when it stops.
- **Linux / macOS:** set the port to 445 and run with `sudo`, and stop Samba
  (`smbd`) first if it is installed. On Linux you can instead keep the card on
  1445 unprivileged and forward 445 to it:
  `sudo iptables -t nat -A PREROUTING -p tcp --dport 445 -j REDIRECT --to-ports 1445`.
  Stopping the card does not remove that rule; remove it yourself (for example
  before starting Samba again):
  `sudo iptables -t nat -D PREROUTING -p tcp --dport 445 -j REDIRECT --to-ports 1445`.

RiptOPL's game list and Neutrino's game reader open separate SMB connections.
RiptOPL v1.0.3 offers SMB 2.0.2 and 2.1 first and falls back to its OPL core
if the browsing connection uses a dialect below SMB 3.0, which the SMBv3 card
answers with 2.1. RiptOPL builds after 2026-12-03 drop that check and start
the core you picked.

The server answers a client that sends bare NTLMSSP with a bare NTLMSSP
challenge, as usmb2 requires. `conformance/integration/neutrino_smb/run.py`
builds the pinned usmb2 and merged Neutrino SMB sources on the host and reads a
game through them; it runs in CI. That is a host check of the protocol, not a
test on a PS2.

## RiptOPL (SMB2)

[RiptOPL](https://github.com/NathanNeurotic/RiptOPL)'s SMB2/3 mode browses with
`smb2man.irx`, built on
[usmb2](https://github.com/sahlberg/usmb2) by Ronnie Sahlberg
([@sahlberg](https://github.com/sahlberg)) at commit 7171d08 with RiptOPL's patch.
It replaced a driver built on his [libsmb2](https://github.com/sahlberg/libsmb2).
It offers SMB 2.0.2 and 2.1 first, and 3.0 and 3.0.2 only when a server refuses
those, and it has no share list. RiptOPL loads games with its own in-game SMB2
reader, which offers the dialects in the same order.

| Setting | RiptOPL |
|---|---|
| Card | **SMBv2** or **SMBv3**; either negotiates 2.1. |
| Port | Network settings, **SMB Server** section, with **SMB Version** set to SMB2/3: **Port** = the card's port (1445 by default; RiptOPL's own default is 445). Use the PC's IPv4 address, not a name. |
| Share | The card's share (`games`), typed in: SMB2/3 has no share list. |
| Login | The card's username and password. With a **No password** card, any user (a blank one logs on as `Guest`). |

The server also gives libsmb2, which RiptOPL's driver was built on until November
2026, what it asks for: FileIdFullDirectoryInformation
listings, the attribute-tag query sent with every stat, related
CREATE + QUERY_INFO + CLOSE compounds (with enough credits for libsmb2 to send
them), and the share list over `IPC$` (`\PIPE\srvsvc`, NetrShareEnum levels 0-2).
Before these were added, listing, stat, truncate and the share picker all failed.

`conformance/integration/libsmb2/run.py` builds two older libsmb2 versions
(RiptOPL's vendored c6e4997, and d61b781 from libsmb2's wLaunchELF branch) on the host
and lists, stats, reads byte for byte, writes, truncates and enumerates shares
against both cards; it runs in CI. It does not build today's usmb2-based
`smb2man.irx`: RiptOPL's `tests/smb2-live` checks that driver on the host against Samba. RiptOPL's
in-game reader was checked with its `tests/smb2-live` harness against both
cards. All of these are host checks of the protocol, not tests on a PS2.

The server signs. Signing is advertised as enabled but not required, so the PS2
clients above, which do not sign, are served unsigned as before; a desktop
client whose policy requires signing (Samba's `smbclient`, Windows 11 24H2 by
default) gets signed replies and has its own requests verified. SMB 3.x
signing is AES-CMAC, computed with the operating system's crypto library where
there is one (Windows CNG, OpenSSL) and in pure Python elsewhere, where it is
slow. Encryption (SMB 3 AES-CCM) and dialect 3.1.1 are not offered.

## Writes and testing

Writable is the default for the bare servers. The OS account running the server
must also have permission to write the share. **Read-only** prevents settings,
saves, or VMC writes to that share; the client needs another supported destination.
Writable serving does not add a VMC implementation to a loader.

Use a known-good ISO and verify listing, launching, and saving separately on the
chosen loader. Host SMB unit tests and Edge/Python wire comparisons run in CI;
those tests do not establish compatibility with every SMB dialect/client pair.

## Deleting or replacing a game on the PC

Windows refuses this while the server has the file open. When a console is
restarted or switched off, the server notices it by itself and closes the game:
about one minute after a restart if the console is back on the network by then,
otherwise within three minutes. A paused game stays connected for as long as you
like.

This works for OPL and RiptOPL. Neutrino's SMB driver does not answer the server
while its game is paused, so the server cannot tell a pause from a console that is
gone: a game started with it stays open until you stop the card.

## Session summary (opt-in, SMBv1, SMBv2 and SMBv3)

Tick **Session summary** in the SMB card's advanced options, or pass
`--session-summary`. The server then prints one `SESSION smbv1 ...` (or
`smbv2` / `smbv3`) line per
console when it has been quiet for 60 seconds or the server stops, in the same
format as HTTP, UDPFS and UDPBD (see [HTTP.md](HTTP.md#session-summary-opt-in)).
`connections` counts TCP connections, `list` folder searches, `open` file and
folder opens, `read`/`bytes` reads and the bytes sent for them, `write` writes,
`close` closes. `errors` counts refused or broken requests. A console that was
restarted or switched off is not counted, nor a missing file, because OPL probes for
optional files on every launch. Counts are what the PC served, not proof a game
ran. On SMBv2/SMBv3 a `list` is each QUERY_DIRECTORY request (a listing is a
page plus the request that reports its end), and the end of a file, the end of a
listing and the NTLM challenge round-trip are not errors either.

## SMBv1 session diagnostics

SMBv1 now prints connection/disconnection events, the first read of each opened
file, and activity summaries without enabling Verbose logging. The Desktop
Terminal captures these lines; Core/standalone prints them to stderr.

During activity, summaries are emitted at most once every five seconds, after
a response completes. They include session uptime, request/read/write counts,
MiB served, interval read throughput, open files/searches, protocol/connection
errors, unexpected short reads, and slow disk-read/response-send counts. A final
summary is printed on disconnect. An idle session or an operation that has not
returned does not produce a heartbeat; silence alone does not establish a hang.

Disk time measures seek/read on the host. Send time measures the socket send,
which can reflect client/network backpressure and is not a packet-loss counter.
Operations taking at least 250 ms generate a warning, as do reads shorter than
the expected bytes before the file's known EOF. Repeated warnings are limited
to one per five seconds per connection; aggregate counters include all events.
Normal EOF and the existing SMBv1 read-size cap are not short-read errors.
Verbose logging adds detailed setup/open/browse tracing. Desktop turns it on by
default since v0.9.2 (once for existing settings too), and Terminal lines carry
the time.

For delayed loading, capture the terminal around the event and record the exact
PS2-Servers build, OPL build, game/Game ID, PS2 model, VMC/PADEMU states, host disk
and wired/Wi-Fi topology. Keep the same ISO, server, settings and route when
comparing OPL builds. A simulated aged-session host test does not establish
multi-hour gameplay stability; that still requires a physical PS2 reproduction.
