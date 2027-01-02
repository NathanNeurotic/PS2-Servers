package com.nathanneurotic.ps2servers.net

import com.nathanneurotic.ps2servers.config.LauncherConfig

/**
 * Pure-Kotlin RiptOPL config snippet generator mirroring launcher/riptopl_profile.py.
 * Read-only formatter: produces settings text the user can inspect or copy to console files.
 *
 * Base keys match RiptOPL rebuild/main at RIPTOPL_REF (4ec6c68). Optional usbTethering=true
 * additionally writes net_adapter=1 and ps2_ip_use_dhcp=1 for RiptOPL builds with USB Tethering
 * support (NathanNeurotic/RiptOPL#1032+).
 */
object RiptOplProfileFormatter {
    const val PROFILE_VERSION = 1
    const val RIPTOPL_REF = "4ec6c68"
    const val NETWORK_FILE = "conf_network.cfg"
    const val OPL_FILE = "settings_riptopl.cfg"

    const val NET_ADAPTER_ETH = 0
    const val NET_ADAPTER_USB_RNDIS = 1

    const val NET_PROTO_SMB = 1
    const val NET_PROTO_UDPFS = 2
    const val NET_PROTO_UDPFSBD = 3
    const val NET_PROTO_UDPBD = 4
    const val NET_PROTO_HTTP = 5
    const val START_MODE_MANUAL = 1

    const val UDPFS_CLIENT_PORT = 0xF5F6
    const val UDPBD_CLIENT_PORT = 0xBDBD
    const val RIPTOPL_DEFAULT_SMB_PORT = 1111
    const val VALUE_MAX = 255
    const val SMB_FIELD_MAX = 31

    data class Profile(
        val server: String,
        val protocolLabel: String,
        val network: MutableList<Pair<String, String>> = ArrayList(),
        val opl: MutableList<Pair<String, String>> = ArrayList(),
        val menu: MutableList<Pair<String, String>> = ArrayList(),
        val notes: MutableList<String> = ArrayList(),
        val warnings: MutableList<String> = ArrayList()
    )

    fun formatForServer(
        serverKey: String,
        settings: Map<String, Any?>,
        topCfg: Map<String, Any?>,
        deviceIp: String,
        usbTethering: Boolean = false,
        ncmTethering: Boolean = false
    ): String {
        return try {
            render(build(serverKey, settings, topCfg, deviceIp, usbTethering, ncmTethering))
        } catch (exc: IllegalArgumentException) {
            "Not exported: ${exc.message ?: "invalid configuration"}\n"
        }
    }

    fun build(
        serverKey: String,
        settings: Map<String, Any?>,
        topCfg: Map<String, Any?>,
        deviceIp: String,
        usbTethering: Boolean = false,
        ncmTethering: Boolean = false
    ): Profile {
        return when (serverKey) {
            "smbv2", "smbv3" -> throw IllegalArgumentException(
                "RiptOPL's network stack speaks SMBv1 only for now. Use the SMBv1 server card for RiptOPL."
            )
            "nfs" -> throw IllegalArgumentException(
                "NFSv4 is used by Neutrino / Linux clients; RiptOPL has no NFS network profile."
            )
            "smbv1" -> buildSmbv1(settings, validateReachableIp(deviceIp), usbTethering, ncmTethering)
            "udpfs" -> buildUdpfs(settings, usbTethering || ncmTethering)
            "udpbd" -> buildUdpbd(settings, topCfg, usbTethering || ncmTethering)
            "http" -> buildHttp(settings, validateReachableIp(deviceIp), usbTethering, ncmTethering)
            else -> throw IllegalArgumentException("This server card has no RiptOPL network profile to export.")
        }
    }

    private fun validateReachableIp(raw: String?): String {
        val text = raw?.trim().orEmpty()
        val parts = text.split(".")
        if (parts.size != 4) {
            throw IllegalArgumentException("Select the device LAN IP on the Network tab first.")
        }
        val octets = parts.map {
            val v = it.toIntOrNull()
            if (v == null || v !in 0..255) {
                throw IllegalArgumentException("Select the device LAN IP on the Network tab first.")
            }
            v
        }
        val a = octets[0]
        val b = octets[1]
        val isUnspecified = octets.all { it == 0 }
        val isLoopback = a == 127
        val isMulticast = a in 224..239
        val isLinkLocal = a == 169 && b == 254
        if (isUnspecified || isLoopback || isMulticast || isLinkLocal) {
            throw IllegalArgumentException("$text is not an address a PS2 can reach. Select a LAN IP on the Network tab.")
        }
        return text
    }

    private fun portValue(settings: Map<String, Any?>, defaultPort: Int): Int {
        val raw = settings["port"]
        if (raw == null || raw.toString().trim().isEmpty()) return defaultPort
        val text = raw.toString().trim()
        val parsed = if (text.startsWith("0x", ignoreCase = true)) {
            text.substring(2).toIntOrNull(16)
        } else {
            text.toIntOrNull()
        } ?: throw IllegalArgumentException("The card's port '$text' is not a valid number.")
        if (parsed !in 1..65535) {
            throw IllegalArgumentException("The card's port $parsed is out of range (1..65535).")
        }
        return parsed
    }

    private fun bindHost(settings: Map<String, Any?>): String {
        val bind = LauncherConfig.asString(settings["bind"]).trim()
        val colonIdx = bind.indexOf(':')
        val host = if (colonIdx >= 0 && bind.indexOf(':', colonIdx + 1) < 0) {
            bind.substring(0, colonIdx).trim()
        } else {
            bind
        }
        return if (host.isEmpty() || host == "0.0.0.0") "" else host
    }

    fun effectiveServerIp(settings: Map<String, Any?>, deviceIp: String): String {
        val bind = bindHost(settings)
        return if (bind.isNotEmpty()) bind else deviceIp.trim()
    }

    fun tetheringFlagsForServer(
        settings: Map<String, Any?>,
        deviceIp: String,
        candidates: List<NetworkAddressCandidate>
    ): Pair<Boolean, Boolean> {
        val effectiveIp = effectiveServerIp(settings, deviceIp)
        val matched = candidates.firstOrNull { it.ipv4 == effectiveIp } ?: return false to false
        return NetworkAddressHelper.isUsbTetheringInterface(matched.interfaceName) to
            NetworkAddressHelper.isNcmTetheringInterface(matched.interfaceName)
    }

    private fun resolveAddress(settings: Map<String, Any?>, deviceIp: String, profile: Profile): String {
        val bind = bindHost(settings)
        if (bind.isNotEmpty() && bind != deviceIp) {
            profile.warnings.add(
                "This card binds to $bind while Network selects $deviceIp. The export uses $bind."
            )
            return validateReachableIp(bind)
        }
        return deviceIp
    }

    private fun checkValue(key: String, value: String, byteLimit: Int = VALUE_MAX): String {
        if (value.contains('\r') || value.contains('\n') || value.contains('\u0000')) {
            throw IllegalArgumentException("$key cannot contain a line break.")
        }
        if (value.toByteArray(Charsets.UTF_8).size > byteLimit) {
            throw IllegalArgumentException("$key is longer than RiptOPL's $byteLimit bytes.")
        }
        return value
    }

    private fun addProtocolKeys(profile: Profile, protocol: Int) {
        profile.opl.add("network_protocol" to protocol.toString())
        profile.opl.add("net_protocol_pick" to protocol.toString())
        profile.opl.add("net_start_mode" to START_MODE_MANUAL.toString())
        profile.notes.add(
            "Network start is set to Manual. Change it to Auto on the console if you want RiptOPL to connect at boot."
        )
    }

    private fun addUsbTetheringConfig(profile: Profile) {
        profile.network.add("net_adapter" to NET_ADAPTER_USB_RNDIS.toString())
        profile.network.add("ps2_ip_use_dhcp" to "1")
        profile.menu.add("Network Adapter" to "USB Tethering")
        profile.menu.add("IP Address Type" to "DHCP")
        profile.notes.add(
            "Direct USB Tethering mode (requires RiptOPL with USB Tethering support, NathanNeurotic/RiptOPL#1032+): plug the phone USB cable directly into a PS2 USB port and enable Android USB Tethering. Enable Online Play in RiptOPL Network settings for retail PS2 online games."
        )
    }

    private fun addNcmWarning(profile: Profile) {
        profile.warnings.add(
            "CDC-NCM USB tethering (ncm*) is not supported by RiptOPL's RNDIS USB driver. Switch phone USB tethering to RNDIS or use a USB-C Ethernet adapter with Ethernet Tethering."
        )
    }

    private fun buildSmbv1(
        settings: Map<String, Any?>,
        deviceIp: String,
        usbTethering: Boolean,
        ncmTethering: Boolean
    ): Profile {
        val profile = Profile("smbv1", "SMB")
        val address = resolveAddress(settings, deviceIp, profile)
        val port = if (LauncherConfig.asBool(settings["port_445_redirect"], false)) {
            445
        } else {
            portValue(settings, 1025)
        }
        val share = checkValue(
            "Share",
            LauncherConfig.asString(settings["share_name"], "games").trim().ifEmpty { "games" },
            SMB_FIELD_MAX
        )
        val user = checkValue(
            "User",
            LauncherConfig.asString(settings["username"], "guest").trim().ifEmpty { "guest" },
            SMB_FIELD_MAX
        )
        val rawPass = LauncherConfig.asString(settings["password"])

        if (ncmTethering) {
            addNcmWarning(profile)
        } else if (usbTethering) {
            addUsbTetheringConfig(profile)
        }
        profile.network.add("smb_share_use_nbns" to "0")
        profile.network.add("smb_ip" to address)
        profile.network.add("smb_port" to port.toString())
        profile.network.add("smb_share" to share)
        profile.network.add("smb_user" to user)
        val displayPass = if (rawPass.isNotEmpty()) {
            profile.notes.add("The card has a password. It is not exported: type it in RiptOPL's Network settings on the console.")
            "(type it on the console)"
        } else {
            profile.network.add("smb_pass" to "")
            "(blank)"
        }
        addProtocolKeys(profile, NET_PROTO_SMB)
        profile.menu.add("Protocol" to "SMB")
        profile.menu.add("Address type" to "IP")
        profile.menu.add("Server IP" to address)
        profile.menu.add("Port" to port.toString())
        profile.menu.add("Share" to share)
        profile.menu.add("User" to user)
        profile.menu.add("Password" to displayPass)
        if (port != RIPTOPL_DEFAULT_SMB_PORT) {
            profile.notes.add(
                "RiptOPL tries port $RIPTOPL_DEFAULT_SMB_PORT until told otherwise; this server uses $port, so set Port = $port on the PS2."
            )
        }
        return profile
    }

    private fun buildUdpfs(settings: Map<String, Any?>, usbTethering: Boolean): Profile {
        val profile = Profile("udpfs", "UDPFS")
        if (usbTethering) {
            profile.warnings.add(
                "UDPFS requires a PS2 Ethernet adapter and does not run over USB Tethering. Switch to HTTP or SMBv1 for direct USB Tethering, or use a USB-C Ethernet adapter with Ethernet Tethering and set Network Adapter back to Ethernet (net_adapter=0)."
            )
        }
        val port = portValue(settings, UDPFS_CLIENT_PORT)
        if (port != UDPFS_CLIENT_PORT) {
            profile.warnings.add(
                String.format(
                    "The server listens on 0x%04X (%d), but RiptOPL discovers UDPFS on 0x%04X (%d).",
                    port, port, UDPFS_CLIENT_PORT, UDPFS_CLIENT_PORT
                )
            )
        }
        val imageOnly = LauncherConfig.asString(settings["block_device"]).trim().isNotEmpty() &&
            LauncherConfig.asString(settings["root_dir"]).trim().isEmpty()
        val proto = if (imageOnly) NET_PROTO_UDPFSBD else NET_PROTO_UDPFS
        val access = if (imageOnly) 1 else 0
        val label = if (imageOnly) "Image" else "Files"
        addProtocolKeys(profile, proto)
        profile.opl.add("udpfs_access" to access.toString())
        profile.menu.add("Protocol" to "UDPFS")
        profile.menu.add("UDPFS Access" to label)
        profile.menu.add("Server IP" to "none needed (found by broadcast)")
        profile.notes.add("The PS2's own IP must be on the same subnet as this Android device.")
        return profile
    }

    private fun buildUdpbd(settings: Map<String, Any?>, topCfg: Map<String, Any?>, usbTethering: Boolean): Profile {
        val profile = Profile("udpbd", "UDPBD")
        if (usbTethering) {
            profile.warnings.add(
                "UDPBD requires a PS2 Ethernet adapter and does not run over USB Tethering. Switch to HTTP or SMBv1 for direct USB Tethering, or use a USB-C Ethernet adapter with Ethernet Tethering and set Network Adapter back to Ethernet (net_adapter=0)."
            )
        }
        val port = portValue(settings, UDPBD_CLIENT_PORT)
        if (port != UDPBD_CLIENT_PORT) {
            profile.warnings.add(
                String.format(
                    "The server uses 0x%04X (%d), but RiptOPL's UDPBD client uses 0x%04X (%d).",
                    port, port, UDPBD_CLIENT_PORT, UDPBD_CLIENT_PORT
                )
            )
        }
        val mode = LauncherConfig.asString(topCfg["android_udpbd_mode"], "virtual_exfat")
        addProtocolKeys(profile, NET_PROTO_UDPBD)
        profile.menu.add("Protocol" to "UDPBD")
        profile.menu.add("Mode" to if (mode == "image_file") "Raw Disk Image" else "Virtual exFAT Folder")
        profile.menu.add("Server IP" to "none needed (found by broadcast)")
        profile.notes.add("The PS2's own IP must be on the same subnet as this Android device.")
        return profile
    }

    private fun buildHttp(
        settings: Map<String, Any?>,
        deviceIp: String,
        usbTethering: Boolean,
        ncmTethering: Boolean
    ): Profile {
        val profile = Profile("http", "HTTP")
        val address = resolveAddress(settings, deviceIp, profile)
        val port = portValue(settings, 1100)
        if (ncmTethering) {
            addNcmWarning(profile)
        } else if (usbTethering) {
            addUsbTetheringConfig(profile)
        }
        profile.network.add("http_ip" to address)
        profile.network.add("http_port" to port.toString())
        profile.network.add("http_base_path" to "/")
        addProtocolKeys(profile, NET_PROTO_HTTP)
        profile.menu.add("Protocol" to "HTTP")
        profile.menu.add("Server IP" to address)
        profile.menu.add("Port" to port.toString())
        profile.menu.add("Base path" to "/")
        profile.notes.add("Set OPL HTTP Port to $port (do not leave it at 0).")
        val profileChoice = LauncherConfig.asString(settings["catalog_profile"]).lowercase()
        if (LauncherConfig.asBool(settings["recursive"], false) && !profileChoice.contains("path-aware")) {
            profile.notes.add("Nested folders are listed only with the RiptOPL path-aware game list profile.")
        }
        return profile
    }

    private fun renderLegacy(pairs: List<Pair<String, String>>): String {
        return pairs.joinToString("\n") { (k, v) -> "$k=$v" }
    }

    private fun renderLibconfig(pairs: List<Pair<String, String>>): String {
        return pairs.joinToString("\n") { (k, v) ->
            val numeric = v.removePrefix("-").let { it.isNotEmpty() && it.all(Char::isDigit) }
            val formatted = if (numeric) {
                v
            } else {
                "\"" + v.replace("\\", "\\\\").replace("\"", "\\\"") + "\""
            }
            "$k = $formatted;"
        }
    }

    fun render(profile: Profile): String {
        val out = ArrayList<String>()
        out.add("PS2-Servers -> RiptOPL settings, profile v$PROFILE_VERSION (ref $RIPTOPL_REF)")
        out.add("Server: ${profile.protocolLabel}")
        out.add("")
        if (profile.warnings.isNotEmpty()) {
            out.add("FIX FIRST:")
            profile.warnings.forEach { out.add("  - $it") }
            out.add("")
        }
        out.add("Console Network Settings:")
        profile.menu.forEach { (label, value) ->
            out.add(String.format("  %-14s %s", "$label:", value))
        }
        val notes = ArrayList(profile.notes)
        if (profile.network.none { it.first == "net_adapter" }) {
            notes.add("If this console was previously set to USB Tethering, switch Network Adapter back to Ethernet (net_adapter=0).")
        }
        if (notes.isNotEmpty()) {
            out.add("")
            out.add("Notes:")
            notes.forEach { out.add("  - $it") }
        }
        val files = listOf(NETWORK_FILE to profile.network, OPL_FILE to profile.opl)
        for ((name, pairs) in files) {
            if (pairs.isEmpty()) continue
            out.add("")
            out.add("$name (A: key=value)")
            out.add(renderLegacy(pairs))
            out.add("")
            out.add("$name (B: key = value;)")
            out.add(renderLibconfig(pairs))
        }
        return out.joinToString("\n") + "\n"
    }
}
