# HTTP & NFSv4 Game Servers

Both HTTP and NFSv4 run in **Desktop**, **Core CLI**, and the **Android APK** (`Edge` omits both).

## HTTP Game Streaming (TCP `1100`)

Serves `games.csv` and ISO/CSO/ZSO disc images (plus CHD on Desktop/Core) over HTTP/1.1 `206 Partial Content` byte ranges with compact response headers under 512 bytes for the PS2 IOP driver.

### Catalog Profiles

* **Legacy flat (`OPL-HTTP`):** Flat catalog layout expected by Docmine17's OPL-HTTP fork.
* **RiptOPL path-aware:** Preserves relative subfolder paths for RiptOPL HTTP clients.

### Console Setup

* Set protocol to **HTTP**, Server IP to your host/phone LAN IP, and Port explicitly to **`1100`** (do not leave port set to `0`).
* HTTP is read-only.

```sh
# Core CLI example for Docmine17's OPL-HTTP (the default catalog)
python ps2servers.py serve http --root-dir /srv/ps2 --port 1100

# Core CLI example for RiptOPL
python ps2servers.py serve http --root-dir /srv/ps2 --port 1100 --catalog-profile riptopl-path-aware
```

## NFSv4 Server (TCP `2049`)

Experimental ONC RPC + **NFSv4.0** (`COMPOUND`) server built for PS2 clients using Ronnie Sahlberg's **`unfs4`**:

* **Neutrino** NFS backing store mode (`unfs4`)
* **RiptOPL** NFS protocol
* **Launchstation** `nfs:` driver

### Configuration

* **Export path:** `/`
* **Port:** `2049` (TCP, fixed default; works unrooted on Android as `2049 >= 1024`)
* **Authentication:** `AUTH_NONE` (no username or password)
* **Writes:** Disabled (read-only) by default; enable **Allow writes** / `--allow-writes` only if needed on a trusted LAN.

```sh
# Core CLI example
python ps2servers.py serve nfs --root-dir /srv/ps2
```

> **Validation Status:** Verified in host CI against upstream `unfs4` test clients and custom Kotlin loopback suites. Physical PS2 hardware testing is still pending.
