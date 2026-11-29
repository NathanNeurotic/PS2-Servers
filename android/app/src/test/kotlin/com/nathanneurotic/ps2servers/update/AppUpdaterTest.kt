package com.nathanneurotic.ps2servers.update

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class AppUpdaterTest {
    @Test
    fun versions() {
        assertEquals(listOf(0, 9, 8), AppUpdater.parseVersion("v0.9.8"))
        assertNull(AppUpdater.parseVersion("v1.0.0-rc1"))
        assertTrue(AppUpdater.isNewer("v0.9.9", "0.9.8"))
        assertTrue(AppUpdater.isNewer("v0.10.0", "0.9.8"))
        assertFalse(AppUpdater.isNewer("v0.9.8", "0.9.8"))
        assertFalse(AppUpdater.isNewer("v0.9.8.0", "0.9.8"))
        assertFalse(AppUpdater.isNewer("v0.9.7", "0.9.8"))
        assertFalse(AppUpdater.isNewer("v1.0.0-rc1", "0.9.8"))
        assertFalse(AppUpdater.isNewer("v1.0.0", ""))
        assertTrue(AppUpdater.isNewer("v0.9.8", "0.9.8-rc1"))
        assertTrue(AppUpdater.isNewer("v0.9.9", "0.9.8-rc1"))
        assertFalse(AppUpdater.isNewer("v0.9.7", "0.9.8-rc1"))
    }

    @Test
    fun parsesReleaseAssets() {
        val release = AppUpdater.parseRelease(
            """{"tag_name":"v0.9.9","prerelease":false,"draft":false,"html_url":"https://h",
               "assets":[{"name":"PS2Servers-android.apk","browser_download_url":"https://a"},
                         {"name":"PS2Servers-android.apk.sha256.txt","browser_download_url":"https://s"},
                         {"name":"other.zip","browser_download_url":"https://o"}]}"""
        )
        assertEquals("v0.9.9", release.tag)
        assertEquals("https://a", release.apkUrl)
        assertEquals("https://s", release.shaUrl)
        assertEquals("https://h", release.page)
    }

    @Test
    fun refusesPrerelease() {
        try {
            AppUpdater.parseRelease("""{"tag_name":"v1.0.0","prerelease":true,"assets":[]}""")
            fail("prerelease accepted")
        } catch (_: AppUpdater.UpdateException) {
        }
        try {
            AppUpdater.parseRelease("""{"message":"Not Found"}""")
            fail("bad answer accepted")
        } catch (_: AppUpdater.UpdateException) {
        }
    }

    @Test
    fun checksums() {
        val digest = "b".repeat(64)
        assertEquals(digest, AppUpdater.parseChecksum("$digest  PS2Servers-android.apk\n"))
        assertEquals(digest, AppUpdater.parseChecksum(digest.uppercase()))
        try {
            AppUpdater.parseChecksum("$digest  something-else.apk")
            fail("wrong file name accepted")
        } catch (_: AppUpdater.UpdateException) {
        }
    }
}
