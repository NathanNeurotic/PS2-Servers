package com.nathanneurotic.ps2servers.net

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
}
