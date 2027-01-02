package com.nathanneurotic.ps2servers.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MobileInternetHelperTest {
    @Test
    fun cidrMaskAndPs2StaticIpSuggestionAvoidCollisions() {
        assertEquals("255.255.255.0", MobileInternetHelper.prefixLengthToMask(24))
        assertEquals("255.255.0.0", MobileInternetHelper.prefixLengthToMask(16))
        assertEquals("255.255.255.128", MobileInternetHelper.prefixLengthToMask(25))

        assertEquals(
            "192.168.42.50",
            MobileInternetHelper.suggestPs2StaticIp("192.168.42.129", 24)
        )
        assertEquals(
            "192.168.42.51",
            MobileInternetHelper.suggestPs2StaticIp("192.168.42.50", 24)
        )
    }

    @Test
    fun validatorsRejectShellInjectionAndMalformedIps() {
        assertTrue(MobileInternetHelper.isValidInterfaceName("eth0"))
        assertTrue(MobileInternetHelper.isValidInterfaceName("rmnet_data0"))
        assertFalse(MobileInternetHelper.isValidInterfaceName("eth0; id"))
        assertFalse(MobileInternetHelper.isValidInterfaceName(""))

        assertTrue(MobileInternetHelper.isValidIpv4("45.7.228.197"))
        assertFalse(MobileInternetHelper.isValidIpv4("45.7.228.999"))
        assertFalse(MobileInternetHelper.isValidIpv4("045.7.228.197"))
        assertFalse(MobileInternetHelper.isValidIpv4("1.2.3;reboot"))
    }

    @Test
    fun formatNetcnfGuideIncludesDhcpAndStaticGatewayWithCustomDns() {
        val tether = TetherSubnetInfo(
            interfaceName = "eth0",
            kind = InterfaceKind.USB_ETHERNET,
            phoneIp = "192.168.42.129",
            prefixLength = 24,
            subnetMask = "255.255.255.0",
            suggestedPs2Ip = "192.168.42.50"
        )
        val guide = MobileInternetHelper.formatPs2NetcnfGuide(
            cellular = CellularUpstreamInfo(connected = true, interfaceName = "rmnet_data0"),
            tether = tether,
            customDns = "45.7.228.197",
            natStatus = null
        )
        assertTrue(guide.contains("Connected (rmnet_data0)"))
        assertTrue(guide.contains("IP 192.168.42.50"))
        assertTrue(guide.contains("Mask 255.255.255.0"))
        assertTrue(guide.contains("Gateway 192.168.42.129"))
        assertTrue(guide.contains("Primary DNS 45.7.228.197"))
        assertFalse(guide.contains("RiptOPL USB Tethering:"))
    }

    @Test
    fun formatNetcnfGuideIncludesRiptOplUsbTetheringNoteForRndisAndUsbInterfaces() {
        for (iface in listOf("rndis0", "usb0")) {
            val tether = TetherSubnetInfo(
                interfaceName = iface,
                kind = InterfaceKind.USB_ETHERNET,
                phoneIp = "192.168.42.129",
                prefixLength = 24,
                subnetMask = "255.255.255.0",
                suggestedPs2Ip = "192.168.42.50"
            )
            val guide = MobileInternetHelper.formatPs2NetcnfGuide(
                cellular = CellularUpstreamInfo(connected = true, interfaceName = "rmnet_data0"),
                tether = tether,
                customDns = "",
                natStatus = null
            )
            assertTrue(guide.contains("RiptOPL USB Tethering:"))
            assertTrue(guide.contains("Network Adapter = USB Tethering"))
            assertTrue(guide.contains("Online Play"))
        }

        val ncm = TetherSubnetInfo(
            interfaceName = "ncm0",
            kind = InterfaceKind.USB_ETHERNET,
            phoneIp = "192.168.42.129",
            prefixLength = 24,
            subnetMask = "255.255.255.0",
            suggestedPs2Ip = "192.168.42.50"
        )
        val ncmGuide = MobileInternetHelper.formatPs2NetcnfGuide(
            cellular = CellularUpstreamInfo(connected = true, interfaceName = "rmnet_data0"),
            tether = ncm,
            customDns = "",
            natStatus = null
        )
        assertTrue(ncmGuide.contains("CDC-NCM"))
        assertTrue(ncmGuide.contains("not supported"))
        assertFalse(ncmGuide.contains("Network Adapter = USB Tethering"))
    }

    @Test
    fun rootNatControllerConfiguresMasqueradeForwardAndDnsRedirectAndCleansUp() {
        val ran = mutableListOf<String>()
        val controller = MobileDataNatController(object : ShellRunner {
            override fun run(command: List<String>): ShellResult {
                val joined = command.joinToString(" ")
                ran.add(joined)
                return when {
                    joined.contains("id -u") -> ShellResult(0, "0\n", "")
                    joined.contains("iptables -t nat -C") -> ShellResult(1, "", "")
                    joined.contains("iptables -C") -> ShellResult(1, "", "")
                    else -> ShellResult(0, "", "")
                }
            }
        })

        val enabled = controller.enableNat("eth0", "rmnet_data0", "45.7.228.197")
        assertTrue(enabled.active)
        assertTrue(ran.any { it.contains("sysctl -w net.ipv4.ip_forward=1") })
        assertTrue(ran.any { it.contains("iptables -t nat -A POSTROUTING -o rmnet_data0 -j MASQUERADE") })
        assertTrue(ran.any { it.contains("iptables -I FORWARD 1 -i eth0 -o rmnet_data0 -j ACCEPT") })
        assertTrue(ran.any { it.contains("-p udp --dport 53 -j DNAT --to-destination 45.7.228.197:53") })
        assertTrue(ran.any { it.contains("-p tcp --dport 53 -j DNAT --to-destination 45.7.228.197:53") })

        val disabled = controller.disableNat("eth0", "rmnet_data0", "45.7.228.197")
        assertFalse(disabled.active)
        assertTrue(ran.any { it.contains("iptables -t nat -D POSTROUTING -o rmnet_data0 -j MASQUERADE") })
        assertTrue(ran.any { it.contains("iptables -D FORWARD -i eth0 -o rmnet_data0 -j ACCEPT") })
        assertTrue(ran.any { it.contains("-D PREROUTING -i eth0 -p udp --dport 53 -j DNAT") })
    }

    @Test
    fun slash31AndSlash32PrefixesAreHandledCleanly() {
        assertEquals("192.168.42.129", MobileInternetHelper.suggestPs2StaticIp("192.168.42.128", 31))
        assertEquals("192.168.42.128", MobileInternetHelper.suggestPs2StaticIp("192.168.42.129", 31))
        assertEquals("", MobileInternetHelper.suggestPs2StaticIp("192.168.42.128", 32))

        val p2p = TetherSubnetInfo(
            interfaceName = "usb0",
            kind = InterfaceKind.USB_ETHERNET,
            phoneIp = "192.168.42.128",
            prefixLength = 32,
            subnetMask = "255.255.255.255",
            suggestedPs2Ip = ""
        )
        val guide = MobileInternetHelper.formatPs2NetcnfGuide(
            cellular = CellularUpstreamInfo(true, "rmnet0"),
            tether = p2p,
            customDns = "",
            natStatus = null
        )
        assertTrue(guide.contains("Unavailable (/32"))
    }

    @Test
    fun natOwnershipRollbackAndRetryTrackOnlyOwnedRules() {
        val ran = mutableListOf<String>()
        var failDeleteOnce = true
        var forwardEth0Added = false
        val controller = MobileDataNatController(object : ShellRunner {
            override fun run(command: List<String>): ShellResult {
                val joined = command.joinToString(" ")
                ran.add(joined)
                return when {
                    joined.contains("id -u") -> ShellResult(0, "0\n", "")
                    // Pre-existing MASQUERADE stays owned elsewhere
                    joined.contains("iptables -t nat -C POSTROUTING") -> ShellResult(0, "", "")
                    joined.contains("iptables -I FORWARD 1 -i eth0") -> {
                        forwardEth0Added = true
                        ShellResult(0, "", "")
                    }
                    joined.contains("iptables -C FORWARD -i eth0") ->
                        ShellResult(if (forwardEth0Added) 0 else 1, "", "")
                    joined.contains("iptables -C FORWARD") -> ShellResult(1, "", "")
                    joined.contains("iptables -t nat -C PREROUTING") && joined.contains("udp") -> ShellResult(1, "", "")
                    joined.contains("iptables -t nat -C PREROUTING") && joined.contains("tcp") -> ShellResult(1, "", "")
                    joined.contains("iptables -t nat -A PREROUTING") && joined.contains("tcp") ->
                        ShellResult(1, "", "dnat tcp unsupported")
                    joined.contains("iptables -D FORWARD -i eth0") && failDeleteOnce -> {
                        failDeleteOnce = false
                        ShellResult(1, "", "ebusy")
                    }
                    joined.contains("iptables -D FORWARD -i eth0") -> {
                        forwardEth0Added = false
                        ShellResult(0, "", "")
                    }
                    else -> ShellResult(0, "", "")
                }
            }
        })

        // Failed TCP DNAT start rolls back added FORWARD + UDP DNAT, keeping failed delete for retry,
        // and never tries to delete pre-existing MASQUERADE.
        val failed = controller.enableNat("eth0", "rmnet0", "1.1.1.1")
        assertFalse(failed.active)
        assertTrue(failed.cleanupPending)
        assertEquals(1, failed.ownedRules.size)
        assertFalse(ran.any { it.contains("iptables -t nat -D POSTROUTING") })

        val retried = controller.disableNat(failed)
        assertFalse(retried.active)
        assertFalse(retried.cleanupPending)
        assertTrue(retried.ownedRules.isEmpty())
    }
}
