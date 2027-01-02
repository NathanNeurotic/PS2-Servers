package com.nathanneurotic.ps2servers.net

import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.provider.Settings
import java.net.Inet4Address
import java.net.NetworkInterface

data class TetherSubnetInfo(
    val interfaceName: String,
    val kind: InterfaceKind,
    val phoneIp: String,
    val prefixLength: Int,
    val subnetMask: String,
    val suggestedPs2Ip: String
) {
    fun summary(): String = "$interfaceName (${kind.label}) · $phoneIp/$prefixLength"
}

data class CellularUpstreamInfo(
    val connected: Boolean,
    val interfaceName: String?
)

data class OwnedNatRule(
    val checkCmd: String,
    val deleteCmd: String
)

data class NatShareStatus(
    val active: Boolean,
    val lanIface: String = "",
    val cellularIface: String = "",
    val dnsOverride: String = "",
    val message: String = "Mobile Data NAT bridge idle",
    val ownedRules: List<OwnedNatRule> = emptyList(),
    val addedIpRule: Boolean = false,
    val cleanupPending: Boolean = false
)

/**
 * Helpers for sharing the phone's Mobile Data internet connection with a PS2
 * alongside local game serving:
 * - Unrooted Android: detects USB-Ethernet tethering / Wi-Fi hotspot / LAN interfaces
 *   and computes matching DHCP/static PS2 Network Config (NETCNF) settings, plus launches
 *   Android's Tethering settings screen.
 * - Rooted Android: configures iptables NAT + IP forwarding (+ optional TCP/UDP 53 DNS
 *   redirect) via [MobileDataNatController] for Android 5-10 OTG adapters or custom DNS.
 */
object MobileInternetHelper {
    private val IFACE_NAME_REGEX = Regex("^[a-zA-Z0-9_.-]{1,32}$")
    private val CELLULAR_IFACE_PREFIXES = listOf("rmnet", "ccmni", "pdp", "v4-rmnet", "clat")

    fun isValidInterfaceName(name: String): Boolean = IFACE_NAME_REGEX.matches(name)

    fun isValidIpv4(ip: String): Boolean {
        val parts = ip.trim().split(".")
        if (parts.size != 4) return false
        return parts.all { part ->
            val n = part.toIntOrNull() ?: return false
            n in 0..255 && n.toString() == part
        }
    }

    fun prefixLengthToMask(prefixLength: Int): String {
        val clamped = prefixLength.coerceIn(0, 32)
        val maskInt = if (clamped == 0) 0 else (-1 shl (32 - clamped))
        val a = (maskInt ushr 24) and 0xFF
        val b = (maskInt ushr 16) and 0xFF
        val c = (maskInt ushr 8) and 0xFF
        val d = maskInt and 0xFF
        return "$a.$b.$c.$d"
    }

    fun suggestPs2StaticIp(phoneIp: String, prefixLength: Int): String {
        val parts = phoneIp.trim().split(".")
        if (parts.size != 4) return "192.168.1.50"
        val octets = parts.map { it.toIntOrNull() ?: return "192.168.1.50" }
        if (octets.any { it !in 0..255 }) return "192.168.1.50"
        if (prefixLength == 32) return ""
        val ipInt = (octets[0] shl 24) or (octets[1] shl 16) or (octets[2] shl 8) or octets[3]
        if (prefixLength == 31) {
            val chosen = ipInt xor 1
            return "${(chosen ushr 24) and 0xFF}.${(chosen ushr 16) and 0xFF}.${(chosen ushr 8) and 0xFF}.${chosen and 0xFF}"
        }
        val hostMask = if (prefixLength in 1..30) (1 shl (32 - prefixLength)) - 1 else 0xFF
        val netInt = ipInt and hostMask.inv()
        val broadcastInt = netInt or hostMask
        val candidateA = netInt + 50
        val chosen = when {
            candidateA < broadcastInt && candidateA != ipInt -> candidateA
            netInt + 51 < broadcastInt && netInt + 51 != ipInt -> netInt + 51
            netInt + 2 < broadcastInt && netInt + 2 != ipInt -> netInt + 2
            else -> netInt + 1
        }
        return "${(chosen ushr 24) and 0xFF}.${(chosen ushr 16) and 0xFF}.${(chosen ushr 8) and 0xFF}.${chosen and 0xFF}"
    }

    fun detectTetherSubnets(): List<TetherSubnetInfo> {
        val out = ArrayList<TetherSubnetInfo>()
        val ifaces = try {
            NetworkInterface.getNetworkInterfaces()?.toList().orEmpty()
        } catch (_: Exception) {
            emptyList()
        }
        for (iface in ifaces) {
            try {
                if (!iface.isUp || iface.isLoopback) continue
                val name = iface.name ?: continue
                if (NetworkAddressHelper.isExcludedInterface(name)) continue
                val kind = NetworkAddressHelper.classifyInterface(name, iface.displayName ?: name)
                for (ifAddr in iface.interfaceAddresses) {
                    val addr = ifAddr.address as? Inet4Address ?: continue
                    if (addr.isLoopbackAddress) continue
                    val host = addr.hostAddress ?: continue
                    val prefix = ifAddr.networkPrefixLength.toInt().let { if (it in 1..32) it else 24 }
                    out.add(
                        TetherSubnetInfo(
                            interfaceName = name,
                            kind = kind,
                            phoneIp = host,
                            prefixLength = prefix,
                            subnetMask = prefixLengthToMask(prefix),
                            suggestedPs2Ip = suggestPs2StaticIp(host, prefix)
                        )
                    )
                }
            } catch (_: Exception) {
                // Ignore restricted interfaces
            }
        }
        return out
            .distinctBy { "${it.interfaceName}:${it.phoneIp}" }
            .sortedWith(
                compareBy<TetherSubnetInfo>(
                    { if (NetworkAddressHelper.isPrivateOrLinkLocalLan(it.phoneIp)) 0 else 1 },
                    { it.kind.priority },
                    { it.interfaceName },
                    { it.phoneIp }
                )
            )
    }

    @Suppress("DEPRECATION")
    fun detectCellularUpstream(context: Context): CellularUpstreamInfo {
        try {
            val cm = context.applicationContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            if (cm != null) {
                for (network in cm.allNetworks) {
                    val caps = cm.getNetworkCapabilities(network) ?: continue
                    if (caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) {
                        val lp = cm.getLinkProperties(network)
                        val iface = lp?.interfaceName?.trim()?.takeIf { it.isNotEmpty() }
                        return CellularUpstreamInfo(connected = true, interfaceName = iface)
                    }
                }
            }
        } catch (_: Exception) {
        }
        // Fallback scan for cellular interface names if ConnectivityManager omits LinkProperties
        try {
            for (iface in NetworkInterface.getNetworkInterfaces()?.toList().orEmpty()) {
                if (!iface.isUp || iface.isLoopback) continue
                val name = iface.name ?: continue
                val lower = name.lowercase()
                if (CELLULAR_IFACE_PREFIXES.any { lower.startsWith(it) } &&
                    iface.inetAddresses.toList().any { it is Inet4Address && !it.isLoopbackAddress }
                ) {
                    return CellularUpstreamInfo(connected = true, interfaceName = name)
                }
            }
        } catch (_: Exception) {
        }
        return CellularUpstreamInfo(connected = false, interfaceName = null)
    }

    fun tetherSettingsIntents(): List<Intent> = listOf(
        Intent().setClassName("com.android.settings", "com.android.settings.TetherSettings"),
        Intent("android.settings.TETHER_SETTINGS"),
        Intent(Settings.ACTION_WIRELESS_SETTINGS)
    )

    fun formatPs2NetcnfGuide(
        cellular: CellularUpstreamInfo,
        tether: TetherSubnetInfo?,
        customDns: String,
        natStatus: NatShareStatus?
    ): String {
        val sb = StringBuilder()
        val cellLabel = if (cellular.connected) {
            "Connected (${cellular.interfaceName ?: "cellular"})"
        } else {
            "Not detected (turn on Mobile Data)"
        }
        sb.append("Mobile Data: ").append(cellLabel)

        if (natStatus?.active == true) {
            sb.append("\nRoot NAT: Active (").append(natStatus.lanIface)
                .append(" -> ").append(natStatus.cellularIface).append(")")
            if (natStatus.dnsOverride.isNotBlank()) {
                sb.append(" · DNS DNAT -> ").append(natStatus.dnsOverride)
            }
        }

        if (tether != null) {
            val dnsLine = customDns.trim().takeIf { it.isNotEmpty() } ?: tether.phoneIp
            sb.append("\nBridge Interface: ").append(tether.summary())
            sb.append("\nPS2 NETCNF Auto: IP Auto (DHCP) · DNS ").append(
                if (customDns.trim().isNotEmpty()) "Manual ${customDns.trim()}" else "Auto (${tether.phoneIp})"
            )
            if (tether.prefixLength == 32 || tether.suggestedPs2Ip.isEmpty()) {
                sb.append("\nPS2 NETCNF Static: Unavailable (/32 interface has no distinct on-link host; use Auto DHCP)")
            } else {
                sb.append("\nPS2 NETCNF Static: IP ").append(tether.suggestedPs2Ip)
                    .append(" · Mask ").append(tether.subnetMask)
                    .append(" · Gateway ").append(tether.phoneIp)
                    .append(" · Primary DNS ").append(dnsLine)
            }
            if (NetworkAddressHelper.isUsbTetheringInterface(tether.interfaceName)) {
                sb.append("\nRiptOPL USB Tethering: Connect phone USB directly to PS2 USB port (no Ethernet adapter needed). ")
                    .append("In RiptOPL Network Settings set Network Adapter = USB Tethering, IP = DHCP, and enable Online Play for retail online games.")
            } else if (NetworkAddressHelper.isNcmTetheringInterface(tether.interfaceName)) {
                sb.append("\nRiptOPL USB Tethering: CDC-NCM (ncm*) is not supported by RiptOPL's RNDIS USB driver. ")
                    .append("Switch phone USB tethering to RNDIS or use a USB-C Ethernet adapter.")
            }
        } else {
            sb.append("\nNo USB-Ethernet or Hotspot interface active.")
            sb.append("\nConnect USB-Ethernet and enable Ethernet Tethering (Android 11+), ")
            sb.append("enable USB Tethering for direct Phone USB -> PS2 USB (RiptOPL), ")
            sb.append("use Wi-Fi Hotspot + bridge, or enable Root NAT Bridge on rooted Android 5-10.")
        }
        return sb.toString()
    }
}

class MobileDataNatController(
    private val runner: ShellRunner = ProcessShellRunner
) {
    fun hasRootAccess(): Boolean {
        val res = runner.run(listOf("su", "-c", "id -u"))
        return res.exitCode == 0 && res.stdout.trim() == "0"
    }

    private data class NatRuleSpec(
        val checkCmd: String,
        val addCmd: String,
        val deleteCmd: String
    )

    private fun ruleSpecs(lanIface: String, cellIface: String, dnsOverride: String): List<NatRuleSpec> {
        val specs = mutableListOf(
            NatRuleSpec(
                checkCmd = "iptables -t nat -C POSTROUTING -o $cellIface -j MASQUERADE",
                addCmd = "iptables -t nat -A POSTROUTING -o $cellIface -j MASQUERADE",
                deleteCmd = "iptables -t nat -D POSTROUTING -o $cellIface -j MASQUERADE"
            ),
            NatRuleSpec(
                checkCmd = "iptables -C FORWARD -i $lanIface -o $cellIface -j ACCEPT",
                addCmd = "iptables -I FORWARD 1 -i $lanIface -o $cellIface -j ACCEPT",
                deleteCmd = "iptables -D FORWARD -i $lanIface -o $cellIface -j ACCEPT"
            ),
            NatRuleSpec(
                checkCmd = "iptables -C FORWARD -i $cellIface -o $lanIface -m state --state RELATED,ESTABLISHED -j ACCEPT",
                addCmd = "iptables -I FORWARD 1 -i $cellIface -o $lanIface -m state --state RELATED,ESTABLISHED -j ACCEPT",
                deleteCmd = "iptables -D FORWARD -i $cellIface -o $lanIface -m state --state RELATED,ESTABLISHED -j ACCEPT"
            )
        )
        if (dnsOverride.isNotEmpty() && MobileInternetHelper.isValidIpv4(dnsOverride)) {
            specs.add(
                NatRuleSpec(
                    checkCmd = "iptables -t nat -C PREROUTING -i $lanIface -p udp --dport 53 -j DNAT --to-destination $dnsOverride:53",
                    addCmd = "iptables -t nat -A PREROUTING -i $lanIface -p udp --dport 53 -j DNAT --to-destination $dnsOverride:53",
                    deleteCmd = "iptables -t nat -D PREROUTING -i $lanIface -p udp --dport 53 -j DNAT --to-destination $dnsOverride:53"
                )
            )
            specs.add(
                NatRuleSpec(
                    checkCmd = "iptables -t nat -C PREROUTING -i $lanIface -p tcp --dport 53 -j DNAT --to-destination $dnsOverride:53",
                    addCmd = "iptables -t nat -A PREROUTING -i $lanIface -p tcp --dport 53 -j DNAT --to-destination $dnsOverride:53",
                    deleteCmd = "iptables -t nat -D PREROUTING -i $lanIface -p tcp --dport 53 -j DNAT --to-destination $dnsOverride:53"
                )
            )
        }
        return specs
    }

    private fun hasPolicyRule(lanIface: String, cellIface: String): Boolean? {
        val res = runner.run(listOf("su", "-c", "ip rule show"))
        if (res.exitCode != 0) return null
        return res.stdout.lineSequence().any { line ->
            line.contains("17500:") && line.contains("iif $lanIface") && line.contains("lookup $cellIface")
        }
    }

    fun enableNat(lanIface: String, cellIface: String, dnsOverride: String = ""): NatShareStatus {
        val cleanLan = lanIface.trim()
        val cleanCell = cellIface.trim()
        val cleanDns = dnsOverride.trim()
        require(MobileInternetHelper.isValidInterfaceName(cleanLan)) {
            "Invalid LAN interface name: '$cleanLan'"
        }
        require(MobileInternetHelper.isValidInterfaceName(cleanCell)) {
            "Invalid cellular interface name: '$cleanCell'"
        }
        if (cleanDns.isNotEmpty()) {
            require(MobileInternetHelper.isValidIpv4(cleanDns)) {
                "Invalid DNS IPv4 address: '$cleanDns'"
            }
        }
        if (!hasRootAccess()) {
            return NatShareStatus(
                active = false,
                lanIface = cleanLan,
                cellularIface = cleanCell,
                dnsOverride = cleanDns,
                message = "Root NAT bridge requires root (su unavailable); use Android Ethernet Tethering instead"
            )
        }

        val forwardRes = runner.run(listOf("su", "-c", "sysctl -w net.ipv4.ip_forward=1"))
        if (forwardRes.exitCode != 0) {
            val detail = forwardRes.stderr.ifBlank { forwardRes.stdout }.ifBlank { "exit ${forwardRes.exitCode}" }
            return NatShareStatus(false, cleanLan, cleanCell, cleanDns, "Failed to enable ip_forward: $detail")
        }

        val addedRules = ArrayList<OwnedNatRule>()
        for (spec in ruleSpecs(cleanLan, cleanCell, cleanDns)) {
            val check = runner.run(listOf("su", "-c", spec.checkCmd))
            if (check.exitCode != 0) {
                val add = runner.run(listOf("su", "-c", spec.addCmd))
                if (add.exitCode != 0) {
                    val detail = add.stderr.ifBlank { add.stdout }.ifBlank { "exit ${add.exitCode}" }
                    val rollback = removeOwnedRules(addedRules)
                    val pendingNote = if (rollback.isNotEmpty()) " (cleanup pending for ${rollback.size} rule(s))" else ""
                    return NatShareStatus(
                        active = false,
                        lanIface = cleanLan,
                        cellularIface = cleanCell,
                        dnsOverride = cleanDns,
                        ownedRules = rollback,
                        cleanupPending = rollback.isNotEmpty(),
                        message = "Failed to add NAT rule: $detail$pendingNote"
                    )
                }
                addedRules.add(OwnedNatRule(spec.checkCmd, spec.deleteCmd))
            }
        }

        var addedIpRule = false
        val ruleAlreadyPresent = hasPolicyRule(cleanLan, cleanCell) == true
        if (!ruleAlreadyPresent) {
            val ipRes = runner.run(
                listOf("su", "-c", "ip rule add iif $cleanLan lookup $cleanCell pref 17500 2>/dev/null")
            )
            if (ipRes.exitCode == 0) {
                addedIpRule = true
            }
        }

        val dnsNote = if (cleanDns.isNotEmpty()) " (DNS -> $cleanDns)" else ""
        return NatShareStatus(
            active = true,
            lanIface = cleanLan,
            cellularIface = cleanCell,
            dnsOverride = cleanDns,
            ownedRules = addedRules,
            addedIpRule = addedIpRule,
            cleanupPending = false,
            message = "Mobile Data NAT active: $cleanLan -> $cleanCell$dnsNote"
        )
    }

    private fun removeOwnedRules(rules: List<OwnedNatRule>): List<OwnedNatRule> {
        val remaining = ArrayList<OwnedNatRule>()
        for (rule in rules.asReversed()) {
            val del = runner.run(listOf("su", "-c", rule.deleteCmd))
            if (del.exitCode != 0) {
                val stillPresent = runner.run(listOf("su", "-c", rule.checkCmd)).exitCode == 0
                if (stillPresent) {
                    remaining.add(rule)
                }
            }
        }
        return remaining.asReversed()
    }

    fun disableNat(status: NatShareStatus): NatShareStatus {
        val cleanLan = status.lanIface.trim()
        val cleanCell = status.cellularIface.trim()
        if (status.ownedRules.isEmpty() && !status.addedIpRule) {
            return NatShareStatus(active = false, message = "Mobile Data NAT idle")
        }
        if (!MobileInternetHelper.isValidInterfaceName(cleanLan) ||
            !MobileInternetHelper.isValidInterfaceName(cleanCell)
        ) {
            return NatShareStatus(active = false, message = "Mobile Data NAT idle")
        }
        if (!hasRootAccess()) {
            return status.copy(
                active = false,
                cleanupPending = true,
                message = "Root unavailable; NAT cleanup pending retry"
            )
        }
        val remainingRules = removeOwnedRules(status.ownedRules)
        var remainingIpRule = false
        if (status.addedIpRule) {
            val delIp = runner.run(
                listOf("su", "-c", "ip rule del iif $cleanLan lookup $cleanCell pref 17500 2>/dev/null")
            )
            if (delIp.exitCode != 0) {
                remainingIpRule = hasPolicyRule(cleanLan, cleanCell) == true
            }
        }
        val pending = remainingRules.isNotEmpty() || remainingIpRule
        val msg = if (pending) {
            "Mobile Data NAT cleanup incomplete ($cleanLan -> $cleanCell); retry Stop All"
        } else {
            "Mobile Data NAT stopped ($cleanLan -> $cleanCell)"
        }
        return NatShareStatus(
            active = false,
            lanIface = cleanLan,
            cellularIface = cleanCell,
            dnsOverride = status.dnsOverride,
            ownedRules = remainingRules,
            addedIpRule = remainingIpRule,
            cleanupPending = pending,
            message = msg
        )
    }

    fun disableNat(lanIface: String, cellIface: String, dnsOverride: String = ""): NatShareStatus {
        val cleanLan = lanIface.trim()
        val cleanCell = cellIface.trim()
        val cleanDns = dnsOverride.trim()
        if (!MobileInternetHelper.isValidInterfaceName(cleanLan) ||
            !MobileInternetHelper.isValidInterfaceName(cleanCell)
        ) {
            return NatShareStatus(active = false, message = "Mobile Data NAT idle")
        }
        val rules = ruleSpecs(cleanLan, cleanCell, cleanDns).map { OwnedNatRule(it.checkCmd, it.deleteCmd) }
        return disableNat(
            NatShareStatus(
                active = false,
                lanIface = cleanLan,
                cellularIface = cleanCell,
                dnsOverride = cleanDns,
                ownedRules = rules,
                addedIpRule = true
            )
        )
    }
}
