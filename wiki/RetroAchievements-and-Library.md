# RetroAchievements & Desktop Game Library

Available in **PS2 Servers Desktop** (Windows, macOS, Linux).

## Desktop LIBRARY Page

* **SQLite Game Catalogue:** Scans `CD/` and `DVD/` (plus optional root/nested scanning) without altering existing ISOs, artworks, or VMC files.
* **Disc ID Inspection:** Reads `SYSTEM.CNF` and boot ELF signatures from ISO, CSO, ZSO, and CHD images in the background (`Inspected ID` alongside editable `Manual ID`), flagging conflicts and collisions cleanly.
* **Artwork Tools (`ART/`):** Converts JPEG, WebP, and BMP covers (`_COV`, `_ICO`, `_LAB`, `_COV3`) into 8-bit indexed PNGs using Pillow without overwriting existing PNG artwork. Optional **Download missing art** previews an explicit user-supplied HTTPS `{serial}` template before fetching.
* **RiptOPL Settings Helper (`ABOUT` page):** Prints the selected server card's exact `conf_network.cfg` / `settings_riptopl.cfg` lines ready to enter on the console.

## RetroAchievements Bridge (Port `18194`)

Supports both **xeRAbora** (`RANL` and `RAN2` pointer-chain modes up to 512 PS2 / 256 PS1 chains) and **Caduceus** console protocols:

* Answers the PS2 on port `18194` only once both the account page and bridge listener are ready (#337).
* Automatically resolves game sets from the Desktop Library when RiptOPL identifies the active game, while preserving hash verification.
* Includes an offline **Test mode** (blocks outbound unlocks, leaderboards, and sessions) and local diagnostics export.
* Optional Discord Rich Presence integration displays active game metadata.
* **Network gamepad (experimental):** the account page has a **PAD** tab (from xeRAbora 2.3.0). Buttons pressed there are pressed on the console's controller port 1. The console needs a loader with its own network gamepad switch turned on: xeRAbora's OPL fork 2.3.0 or later, or a RiptOPL RetroAchievements build with **RA network gamepad (experimental)**. The account page is reachable from this PC only. Not yet tested with a real PS2.

> **Scope note:** Android APK, Edge, and Core CLI focus purely on game/file serving (plus Mobile Data sharing on Android) and exclude the Desktop SQLite library and RetroAchievements bridge.
