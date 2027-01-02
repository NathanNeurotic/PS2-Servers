package com.nathanneurotic.ps2servers.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RiptOplProfileFormatterTest {

    @Test
    fun formatsSmbv1DefaultAndRedirect445WithPasswordRedaction() {
        val cfg = emptyMap<String, Any?>()
        val settings = mapOf(
            "share_name" to "PS2SMB",
            "port" to 1025,
            "username" to "ps2user",
            "password" to "secret123",
            "port_445_redirect" to false
        )
        val out = RiptOplProfileFormatter.formatForServer("smbv1", settings, cfg, "192.168.42.50")
        assertTrue(out.contains("smb_ip=192.168.42.50"))
        assertTrue(out.contains("smb_port=1025"))
        assertTrue(out.contains("smb_share=PS2SMB"))
        assertTrue(out.contains("smb_user=ps2user"))
        assertTrue(out.contains("smb_port = 1025;"))
        assertTrue(out.contains("(type it on the console)"))
        assertFalse(out.contains("secret123"))

        val redirected = RiptOplProfileFormatter.formatForServer(
            "smbv1",
            settings + mapOf("port_445_redirect" to true, "password" to ""),
            cfg,
            "192.168.42.50"
        )
        assertTrue(redirected.contains("smb_port=445"))
        assertTrue(redirected.contains("smb_pass="))
    }

    @Test
    fun formatsUdpfsAndWarnsOnNonStandardPort() {
        val standard = RiptOplProfileFormatter.formatForServer(
            "udpfs",
            mapOf("port" to 0xF5F6),
            emptyMap(),
            "0.0.0.0"
        )
        assertTrue(standard.contains("network_protocol=2"))
        assertTrue(standard.contains("udpfs_access=0"))
        assertFalse(standard.contains("FIX FIRST:"))

        val custom = RiptOplProfileFormatter.formatForServer(
            "udpfs",
            mapOf("port" to 55555),
            emptyMap(),
            "192.168.1.20"
        )
        assertTrue(custom.contains("FIX FIRST:"))
        assertTrue(custom.contains("0xF5F6"))
    }

    @Test
    fun formatsHttpAndUdpbd() {
        val httpOut = RiptOplProfileFormatter.formatForServer(
            "http",
            mapOf("port" to 1100, "recursive" to true, "catalog_profile" to "Legacy flat (OPL-HTTP)"),
            emptyMap(),
            "192.168.1.88"
        )
        assertTrue(httpOut.contains("http_ip=192.168.1.88"))
        assertTrue(httpOut.contains("http_port=1100"))
        assertTrue(httpOut.contains("path-aware"))

        val udpbdOut = RiptOplProfileFormatter.formatForServer(
            "udpbd",
            mapOf("port" to 0xBDBD),
            mapOf("android_udpbd_mode" to "virtual_exfat"),
            "0.0.0.0"
        )
        assertTrue(udpbdOut.contains("network_protocol=4"))
        assertTrue(udpbdOut.contains("Virtual exFAT"))
    }

    @Test
    fun explainsUnsupportedOrUnreachableStates() {
        val smb2Out = RiptOplProfileFormatter.formatForServer("smbv2", emptyMap(), emptyMap(), "192.168.1.50")
        assertTrue(smb2Out.startsWith("Not exported:"))
        assertTrue(smb2Out.contains("SMBv1"))

        val badIp = RiptOplProfileFormatter.formatForServer("smbv1", emptyMap(), emptyMap(), "127.0.0.1")
        assertTrue(badIp.startsWith("Not exported:"))
        assertTrue(badIp.contains("not an address a PS2 can reach"))
    }

    @Test
    fun usbTetheringExportsAdapterAndDhcpForHttpAndSmbAndWarnsForUdp() {
        val defaultHttp = RiptOplProfileFormatter.formatForServer(
            "http",
            mapOf("port" to 1100),
            emptyMap(),
            "192.168.42.129",
            usbTethering = false
        )
        assertFalse(defaultHttp.contains("net_adapter=1"))
        assertTrue(defaultHttp.contains("net_adapter=0"))

        for (server in listOf("http", "smbv1")) {
            val out = RiptOplProfileFormatter.formatForServer(
                server,
                emptyMap(),
                emptyMap(),
                "192.168.42.129",
                usbTethering = true
            )
            assertTrue(out.contains("net_adapter=1"))
            assertTrue(out.contains("net_adapter = 1;"))
            assertTrue(out.contains("ps2_ip_use_dhcp=1"))
            assertTrue(out.contains("USB Tethering"))
            assertTrue(out.contains("#1040"))
            assertTrue(out.contains("#1042"))
            assertTrue(out.contains("CDC-NCM"))
            assertTrue(out.contains("Online Play"))

            val ncmOut = RiptOplProfileFormatter.formatForServer(
                server,
                emptyMap(),
                emptyMap(),
                "192.168.42.129",
                usbTethering = false,
                ncmTethering = true
            )
            assertFalse(ncmOut.contains("FIX FIRST:"))
            assertTrue(ncmOut.contains("net_adapter=1"))
            assertTrue(ncmOut.contains("ps2_ip_use_dhcp=1"))
            assertTrue(ncmOut.contains("CDC-NCM"))
        }

        for (server in listOf("udpfs", "udpbd")) {
            for ((usb, ncm) in listOf(true to false, false to true)) {
                val out = RiptOplProfileFormatter.formatForServer(
                    server,
                    emptyMap(),
                    emptyMap(),
                    "192.168.42.129",
                    usbTethering = usb,
                    ncmTethering = ncm
                )
                assertTrue(out.contains("FIX FIRST:"))
                assertTrue(out.contains("Ethernet"))
                assertTrue(out.contains("USB Tethering"))
                assertTrue(out.contains("net_adapter=0"))
            }
        }
    }

    @Test
    fun tetheringFlagsFollowEffectiveBindAddressAcrossInterfaces() {
        val candidates = listOf(
            NetworkAddressCandidate("wlan0", "wlan0", "192.168.1.50", InterfaceKind.WIFI),
            NetworkAddressCandidate("rndis0", "rndis0", "192.168.42.129", InterfaceKind.USB_ETHERNET),
            NetworkAddressCandidate("ncm0", "ncm0", "192.168.43.129", InterfaceKind.USB_ETHERNET)
        )

        val wifiToRndisSettings = mapOf<String, Any?>("bind" to "192.168.42.129", "port" to 1100)
        val (usbBind, ncmBind) = RiptOplProfileFormatter.tetheringFlagsForServer(
            wifiToRndisSettings, "192.168.1.50", candidates
        )
        assertTrue(usbBind)
        assertFalse(ncmBind)
        val wifiToRndisOut = RiptOplProfileFormatter.formatForServer(
            "http", wifiToRndisSettings, emptyMap(), "192.168.1.50",
            usbTethering = usbBind, ncmTethering = ncmBind
        )
        assertTrue(wifiToRndisOut.contains("http_ip=192.168.42.129"))
        assertTrue(wifiToRndisOut.contains("net_adapter=1"))
        assertTrue(wifiToRndisOut.contains("ps2_ip_use_dhcp=1"))

        val rndisToWifiSettings = mapOf<String, Any?>("bind" to "192.168.1.50", "port" to 1100)
        val (usbWifi, ncmWifi) = RiptOplProfileFormatter.tetheringFlagsForServer(
            rndisToWifiSettings, "192.168.42.129", candidates
        )
        assertFalse(usbWifi)
        assertFalse(ncmWifi)
        val rndisToWifiOut = RiptOplProfileFormatter.formatForServer(
            "http", rndisToWifiSettings, emptyMap(), "192.168.42.129",
            usbTethering = usbWifi, ncmTethering = ncmWifi
        )
        assertTrue(rndisToWifiOut.contains("http_ip=192.168.1.50"))
        assertFalse(rndisToWifiOut.contains("net_adapter=1"))
        assertFalse(rndisToWifiOut.contains("ps2_ip_use_dhcp=1"))

        val wifiToNcmSettings = mapOf<String, Any?>("bind" to "192.168.43.129")
        val (usbNcm, isNcm) = RiptOplProfileFormatter.tetheringFlagsForServer(
            wifiToNcmSettings, "192.168.1.50", candidates
        )
        assertTrue(usbNcm)
        assertTrue(isNcm)
        val wifiToNcmOut = RiptOplProfileFormatter.formatForServer(
            "smbv1", wifiToNcmSettings, emptyMap(), "192.168.1.50",
            usbTethering = usbNcm, ncmTethering = isNcm
        )
        assertTrue(wifiToNcmOut.contains("smb_ip=192.168.43.129"))
        assertTrue(wifiToNcmOut.contains("net_adapter=1"))
        assertTrue(wifiToNcmOut.contains("ps2_ip_use_dhcp=1"))
        assertFalse(wifiToNcmOut.contains("not supported"))

        val udpfsBindWithPort = mapOf<String, Any?>("bind" to "192.168.1.50:62967")
        assertEquals(
            false to false,
            RiptOplProfileFormatter.tetheringFlagsForServer(udpfsBindWithPort, "192.168.42.129", candidates)
        )

        assertEquals(
            true to false,
            RiptOplProfileFormatter.tetheringFlagsForServer(mapOf("bind" to ""), "192.168.42.129", candidates)
        )
        assertEquals(
            true to false,
            RiptOplProfileFormatter.tetheringFlagsForServer(mapOf("bind" to "0.0.0.0"), "192.168.42.129", candidates)
        )
    }
}
