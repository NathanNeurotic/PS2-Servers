<!--
Shared changelog for published releases. Keep this short: the release page is a
changelog and a download table, not another copy of the operator manual.
-->

## Changelog

- Desktop (Windows): starting a new PS2 Servers version from a different folder no longer asks to add Windows Firewall rules again when the required port rules already exist (such as UDPFS on UDP 62966). "Allow through firewall" still refreshes the per-app rule whenever needed, successful firewall setup caches the result immediately (while firewall cleanup invalidates in-flight cache writes), and artwork import preserves PNG tRNS transparency under Pillow 13.1+ (#406).

### Earlier, in v1.0.9

- A game no longer stays open on the PC after its PS2 was restarted or switched off, so Windows can delete or replace the file again. It closes within about 1 minute once the restarted PS2 is back on the network, and after about 2 minutes 40 seconds if the PS2 was switched off. A paused game stays connected. This covers games over SMBv1, RiptOPL's games over SMB2/3, and HTTP, on the desktop and in Edge; Neutrino over SMB2/3 stays as it was. Edge also no longer cuts the connection of a game that is paused for more than 5 minutes. Tested with RiptOPL on a PS2 (SCPH-39001); consoles that are switched off were simulated (#401).
- UDPFS: writing to the PC survives lost packets. A lost confirmation is sent again, and no write runs twice, also when a game's loader takes over the connection. An incomplete write is reported as an error. Desktop and Edge. On a PS2 (SCPH-39001) copying to the PC stopped halfway when 3 % of the packets were lost; now every file arrives unchanged. Reported with an installation of PlayOnline Viewer / Final Fantasy XI through Neutrino, which was not repeated in full (#396).
- Covers and achievement icons are opened only as PNG, JPEG, WEBP or BMP. Anything else is refused as an unknown picture (#400).

### Earlier, in v1.0.8

- Android SAF storage now looks up individual files directly by document ID on Android external storage instead of listing the whole folder on every open, fixing UDPFS cover art (loose files and `art.tar`) failing to load from large `ART` folders. Also timestamps folder listings after completion with generation-fenced cache invalidation, keeps top-level `Android/` folders out of direct lookup, and enforces create-only and rename destination checks at the VFS boundary (#398, #399).

### Earlier, in v1.0.7

- Android UDPFS now sends file-open replies in the layout RiptOPL expects and confirms delivery of single-packet replies. It also handles repeated requests after a loader restart, avoids duplicate write acknowledgments and reports incomplete writes as errors (#397).

### Earlier, in v1.0.6

- Desktop / Windows Firewall: replaced Windows 8+ `*-NetFirewallRule` PowerShell cmdlets with the Vista+ `HNetCfg.FwPolicy2` / `HNetCfg.FWRule` COM API in firewall setup, cleanup, and `tools/remove-windows-firewall-rules.ps1` (using PowerShell 2.0-compatible syntax), fixing firewall setup failures on Windows 7; treats disabled active Windows Firewall profiles (such as third-party firewalls leaving `mpssvc` running) as inactive without caching that state, and hardens COM error handling and Group Policy checks (#391, #392). Reported by Valhisir; verified on Windows via COM unit and PowerShell runtime tests.
- Build / Packaging: updated Nuitka to 4.4.4 (#390) and zstandard to 0.26.0 (#374).

### Earlier, in v1.0.5

- Edge / UDPFS: fixed a UDPFS flow-control stall during Neutrino boot reads by advancing the 8-packet send window whenever a partial cumulative ACK (such as Neutrino's 6-packet ACK cadence) frees a slot, while keeping retransmission handling and final ACK confirmation (#379). Hardware-tested by treyturner on a SCPH-39001 with RiptOPL-RA, and covered by regression and container replay tests.
- Edge Docker (`ghcr.io/nathanneurotic/ps2-servers-edge`): enabled CHD support by default on the Linux amd64 and arm64 container images, serving `.chd` files as virtual `.chd.iso` images and exposing virtual `.cue`/`.bin` views for supported raw CD tracks, with shared CHD decoder memory-budget and compression-cache limits (#388). Standalone CGO-free Edge downloads and router packages remain unchanged. Qualified on native amd64 and arm64 CI runners; earlier branch hardware-tested on a physical PS2 by treyturner.
- Docs: added cAIntroller to the shared project links (#385).
- Credits: [treyturner](https://github.com/treyturner) for the UDPFS partial-ACK fix, Edge container CHD support, and hardware testing (#379, #388).

### Earlier, in v1.0.4

- Desktop: fixed unreadable light-on-white rows and hovered column headers in the Game Library, Sessions, and RetroAchievements tables on the dark theme (#377, #378). Host-tested on Windows.
- Desktop: checks for updates at startup (can be disabled in settings), keeps explicit approval before installing, reports overlapping manual checks, and clarifies SMB port requirements (#373).
- RetroAchievements: engine now serves xeRAbora 2.4 game patches (`RAW1` and `RAX1` tails on `RAQ1` replies) using xeRAbora 2.4's built-in patch list (#372).
- Credits: Windows10User2 for hardware testing and feedback (#371).

### Earlier, in v1.0.3

- UDPBD server: a game image (`.iso`, `.cso`, `.zso` or `.chd`) picked as the UDPBD disk is now refused at start, with a message pointing to **Virtual exFAT folder** (#366, Launchstation issue 467). UDPBD serves a whole exFAT disk with `DVD/` and `CD/` on it; served on its own, a game `.iso` gave the PS2 an empty list with no hint why. exFAT disk images, raw drives and virtual folders are served as before. Tested on Linux; not yet run with a PS2 or from a packaged Windows build.
- Docs: the UDPBD page and the Disk image help no longer say to pick an `.iso`. They say the image must be an exFAT disk with `DVD/` and `CD/` on it, and point to Virtual exFAT folder for a games folder (#366).

### Earlier, in v1.0.2

- SMBv1 server: Neutrino can now load games from it (#364, Launchstation issue 467). Neutrino only speaks SMB 3.0, so the SMBv1 server used to answer it with an unfinished reply and the game went to a black screen. It now hands those clients to the SMBv3 server on the same port, with the same shares, read-only setting and users (or guest). Neutrino still needs port 445. Tested against the real Neutrino SMB client code on Linux; not yet run with a PS2 or on a real Windows, macOS or Android host.
- Docs: SMB and NFS pages explain what Neutrino needs: SMB 3.0 on port 445, and the cases where RiptOPL starts its own core instead (#363).

### Earlier, in v1.0.1

- Windows 64-bit portable folder: `PS2Servers-windows-x64-portable.zip` is part of the release again (#361). v1.0.0 shipped without it because a packaging check that waits for the RetroAchievements engine failed on a leftover reply, so that zip was skipped. Until now, Check for updates on the 64-bit portable folder found no download; it finds one in this release. The rest of the release is unchanged. Tested on Linux only; not yet run from a packaged Windows build.

### Earlier, in v1.0.0

- Desktop: the row of tabs is replaced by a side panel that runs the full height of the window. It lists the servers with a running or stopped dot, then Library, Terminal, Sessions and About, shows how many servers are running, and holds Stop all, Restart and Quit. The button at its top (or Ctrl+B) folds it to a narrow rail of dots; the choice is remembered. The pages themselves are unchanged. Host-tested under a virtual display only; not yet looked at on a real Windows or macOS desktop.
- Docker and Unraid: two images for Linux amd64 and arm64 are published with each tagged version release (not with the rolling `main-` builds). `ghcr.io/nathanneurotic/ps2-servers` is Core: UDPFS, SMBv1, SMBv2, SMBv3, HTTP, NFS, UDPBD and RetroAchievements with CHD, several servers in one container (`SERVERS=udpfs,smbv3,http`), every desktop setting a variable such as `SMBV3_PASSWORD`. `ghcr.io/nathanneurotic/ps2-servers-edge` is the small Edge image (UDPFS, guest SMBv1 or UDPBD). Read-only by default (`RO=1`). Setup notes are in packaging/docker/README.md. CI builds both and reads files back over UDPFS and HTTP; not yet run on an Unraid host or with a real PS2.
- Android: settings panels for UDPFS Modulo mode, block device, delay and peer timeout, and for the bind address; CHD games are served as `.iso`; an optional session summary; a read-only game library on the Storage page; and an experimental RetroAchievements bridge, off by default. Host-tested only; not yet run on an Android device or with a real PS2.
- RetroAchievements: caught up with xeRAbora 2.3.0, which adds an experimental network gamepad (the PAD tab on the account page) that sends a DualShock 2 state to a compatible loader (#347). Needs xeRAbora OPL 2.3.0 or a RiptOPL build with the matching loader. Not yet tested with a real PS2.
- Windows UDPFS: two servers can no longer share UDP port 62966 and split discovery packets; when the port is taken, the server names the endpoint and the Windows checks to run instead of a traceback (#348, #355).
- Windows SMBv1: "Take port 445" now also pauses the `srv`, `srv2` and `srvnet` drivers that keep the port bound, and starts them again on exit, as the SMBv2/v3 server already did (#357). Not tested on a real Windows machine.
- SMBv1: a password with non-ASCII letters no longer crashes every login; a valid folder is found by `CHECK_DIRECTORY`; a too-short request ends the connection cleanly (#355). Host-tested.
- SMBv2/v3: a share-list request with an oversized login trailer is refused; a new login ends the old signed session; the signing code falls back to the built-in one if the system library fails after start; starting with no games folder gives a plain message (#355). Host-tested.
- UDPFS: a link that leaves the share, or a read on a write-only handle, now gets an error reply instead of none; a short block write is refused; MKDIR keeps only permission bits (#355). Host-tested.
- UDPBD: a write past the end of an image is refused instead of growing the file; an image over 2 TiB answers the console; a refused seek no longer moves the read position (#355). HTTP: a file that shrinks mid-read closes the connection instead of writing a 500 into the file data (#355). Host-tested.
- Desktop: the SMBv2/v3 firewall rule uses port 1445; the UDPFS data-port rule is no longer made in Modulo mode; the "starting:" log line no longer shows the SMB password; achievement text on the account page is escaped; Library import accepts OPL-format `.zso` (#355). These have no tests of their own.
- Edge: the SMB write reply carries the full byte count; the web UI restarts without a logger; its UDPFS form now saves, keeps a fractional delay and no longer resets settings it has no field for (#355). Go tests pass; not tested beyond that.
- Wording: the launcher's pages are called pages, not tabs, in the app, the docs and the help.
- Docs: the website, README and wiki are rewritten for this release, with new Desktop and Troubleshooting pages. The wiki is now published from the `wiki/` folder.

### Earlier, in v0.9.9

- Check for updates now installs the update (#344). On the desktop it downloads the file that matches your package, checks its SHA-256 against the published `.sha256.txt`, closes, copies the new files over the old ones and opens again; settings and the portable `data` folder are kept, and no backup copies are made. On Android it downloads the APK, checks its SHA-256 and opens Android's installer. Before, the desktop button only opened the releases page and the Android app had none. Coming from v0.9.8 or older, update by hand once (download this release and replace the old files, or install the new APK); from then on Check for updates does it for you. Host-tested only; not yet run from a packaged build, on Windows or macOS, or on an Android device.

### Earlier, in v0.9.8

- Android 5.0+ app (`PS2Servers-android.apk`): serve UDPFS, SMBv1, SMBv2/v3, HTTP, NFSv4, and UDPBD (Virtual exFAT or raw image) from an Android phone or tablet over Wi-Fi, hotspot, or USB-Ethernet tethering, with Mobile Data internet sharing guidance and optional root TCP 445 / NAT helpers (#339). Host-tested only; not yet run on an Android device or with a real PS2.
- RetroAchievements: stopping the bridge with Ctrl+C or a stop signal on Linux and macOS no longer hangs (#341). Before, the stop could deadlock waiting on its own lock. Host-tested only; not yet tested with a real PS2.

### Earlier, in v0.9.7

- RetroAchievements: the PC now answers the console on port 18194 only after the account page and bridge are up (#337). Before, a console that connected in the first moments after start could find the account page missing. Not yet tested with a real PS2.

### Earlier, in v0.9.6

- Windows 7 and 8: the 32-bit package (`PS2Servers-windows-x86`) starts there now; it is built with Python 3.8, the last Python that runs on Windows 7. Before, it stopped at launch asking for api-ms-win-core-path-l1-1-0.dll, then PssQuerySnapshot (#330). The 64-bit packages still need Windows 10 or 11.
- SMBv1: the console can delete files and empty folders and rename them (#334). Not on read-only shares, outside the share or on the share root; a rename never replaces an existing name, and a file or folder that is open answers "in use".
- SMBv1: folder listings send many entries per reply (up to 2 KiB) instead of one per round trip (#335), so big folders list faster. RiptOPL builds from PR 540 on use it for faster Ember lists. A client that asks for one entry at a time gets the same reply as before.
- SMBv1 testing: delete and rename are host-tested; batched listings were checked in PCSX2 with RiptOPL. Neither has been run with a real PS2 yet.

### Earlier, in v0.9.5

- RetroAchievements: caught up with xeRAbora 2.1 and 2.2. When RiptOPL says which game is running, the PC loads its set by itself, even if you never ran "check game support" on that PC.
- RetroAchievements: achievements that read memory through Remember/Recall now work, and big sets can use up to 512 pointer chains (256 for PS1) in RAN2 mode. RANL mode keeps its 128.
- RetroAchievements: the first check of a new game no longer times out while the console downloads its list.
- RetroAchievements: optional RAN2 watch lists (xeRAbora v2). RANL stays the default.
- RetroAchievements: test mode, where nothing is sent to RetroAchievements (no unlocks, leaderboards or sessions), and a local diagnostics export for bug reports.
- Discord: optional game details and RetroAchievements profile link.
- macOS: the release no longer hangs on the RetroAchievements check (the account page did a slow network name lookup at startup).

### Earlier, in v0.9.4

- SMBv1 security fix: when a password is set, shares are refused until a login succeeds. Before, a client could skip the login and reach the shares. SMBv2/SMBv3 already checked it. Servers started without a password behave as before.
- SMBv1: a read right after a write now sees the new bytes (it could return the old ones), which matters for memory-card images and other files the console writes then reads back.
- SMBv1: optional "Decompress CHD/CSO" serves Game.chd and Game.cso as Game.iso, read-only, using the UDPFS decoders. Off by default; not yet tested on a console. Idea and first version by [snapsapnap2](https://github.com/snapsapnap2) (#308).
- CD CHD images now report their true disc length instead of a hunk-padded size (for example 1003 sectors, not 1008) on UDPFS, HTTP, SMBv1 and Edge. DVD CHDs are unchanged.

### Earlier, in v0.9.3

- NFS: a new NFS card serves a games folder over NFS 4.0 (TCP 2049) for Neutrino's NFS backing store and the nfs: driver, both built on [Ronnie Sahlberg](https://github.com/sahlberg)'s unfs4. Writes are off unless "Allow writes" is on. See docs/NFS.md.
- NFS testing: checked against unfs4 (the client Neutrino uses) in CI only. Not yet run with a real PS2.
- SMBv2/SMBv3: the cards take a Share name like the SMBv1 card, so the console can open a share not called "games". A blank name still means "games".
- SMBv2/SMBv3: Start refuses a card with a username but no password, and says what to set, instead of starting and exiting.
- Portable builds keep settings, library data and the RetroAchievements profile in a data folder next to the program (settings from the per-user folder are read once).
- Desktop: "Auto-start servers on launch" works again; quitting no longer forgets which servers were running.
- Desktop: firewall removal stops servers only after the last confirm; the Library tab opens the shared setup guide and reports a missing Pillow instead of failing; dropdowns ignore the mouse wheel; the Terminal tab fits the window with one scroll bar.
- Conformance: the Neutrino SMB check runs against usmb2 bf61d1d.
- Credits: Ronnie Sahlberg for unfs4, usmb2 and libsmb2.

### Earlier, in v0.9.2

- Desktop: Verbose logging is now on by default, and turned on once for existing settings (turn it off and it stays off). Terminal lines carry an HH:MM:SS time.
- Desktop: the last open tab is remembered between runs; the Minimize option is labelled "Minimize to tray (off = taskbar)".
- UDPFS: virtual CD CUE/BIN images from CHD files.
- UDPFS: concurrent clients, root-relative paths, and handle-preserving restart/rediscovery.
- Compression: collision-free aliases, raw containers, and optional Edge CHD decoding.
- Edge: block-device-only service and optional Linux UDP batching.
- Conformance: three-server differential host validation and expanded fault coverage.
