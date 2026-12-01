package com.nathanneurotic.ps2servers.compression

import com.nathanneurotic.ps2servers.vfs.FileVfsRoot
import com.nathanneurotic.ps2servers.vfs.VfsRandomAccess
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import java.security.MessageDigest

/**
 * CHD on Android. The layout tests run everywhere. The decode tests need the
 * JNI library built for this machine (see android/README.md) and are skipped
 * without it; CI builds it first.
 */
class ChdTest {
    @Rule
    @JvmField
    val tmp = TemporaryFolder()

    private val fixtures = generateSequence(File("").absoluteFile) { it.parentFile }
        .map { File(it, "tests/fixtures") }.first { it.isDirectory }

    private fun open(file: File): VfsRandomAccess =
        FileVfsRoot(file.parentFile!!, isReadOnly = true).openRead(file.name)

    private fun readAll(access: VfsRandomAccess): ByteArray {
        val out = ByteArray(access.size().toInt())
        var done = 0
        while (done < out.size) {
            val got = access.readAt(done.toLong(), out, done, minOf(out.size - done, 5000))
            assertTrue("short read at $done", got > 0)
            done += got
        }
        return out
    }

    private fun cdSector(index: Int): ByteArray = ByteArray(2048) { (index ushr (8 * (it % 4))).toByte() }

    @Test
    fun layoutReadsDvdAndCdSizesWithoutTheDecoder() {
        open(File(fixtures, "ra_hash/synthetic-dvd.chd")).use {
            val layout = ChdLayout.read(it)
            assertFalse(layout.isCd)
            assertEquals(49152L, layout.isoSize)
            assertEquals(4096, layout.blockSize)
        }
        // chdman pads this CD to 1008 sectors; the track table says 1003.
        for (name in listOf("synthetic-cd-1003.chd", "synthetic-cd-cooked-1003.chd")) {
            open(File(fixtures, "cd_chd/$name")).use {
                val layout = ChdLayout.read(it)
                assertTrue(layout.isCd)
                assertEquals(1003L * 2048L, layout.isoSize)
            }
        }
    }

    @Test
    fun layoutRefusesFilesThatAreNotChd() {
        val junk = tmp.newFile("junk.chd")
        junk.writeBytes(ByteArray(4096) { 0x55 })
        open(junk).use {
            try {
                ChdLayout.read(it)
                fail("expected a refusal")
            } catch (_: IOException) {
            }
        }
    }

    @Test
    fun dvdDecodesToTheSameBytesAsChdman() {
        assumeTrue(ChdNative.available)
        CompressedIso.open("Game.chd", open(File(fixtures, "ra_hash/synthetic-dvd.chd"))).use { iso ->
            val sha = MessageDigest.getInstance("SHA-256").digest(readAll(iso))
            assertEquals(
                "edf85b028f04e2bdf1fba51ec018fe86d9a2e2508315819bae121561f4d20727",
                sha.joinToString("") { "%02x".format(it) })
        }
    }

    @Test
    fun cdDecodesToUserDataForRawAndCookedTracks() {
        assumeTrue(ChdNative.available)
        for (name in listOf("synthetic-cd-1003.chd", "synthetic-cd-cooked-1003.chd")) {
            CompressedIso.open(name, open(File(fixtures, "cd_chd/$name"))).use { iso ->
                assertEquals(1003L * 2048L, iso.size())
                val sector = ByteArray(2048)
                for (index in intArrayOf(0, 1, 7, 8, 500, 1002)) {
                    assertEquals(2048, iso.readAt(index * 2048L, sector, 0, 2048))
                    assertArrayEquals("$name sector $index", cdSector(index), sector)
                }
            }
        }
    }

    @Test
    fun chdIsListedAndProbedOnlyWithTheDecoder() {
        assertEquals(ChdNative.available, ".chd" in CompressedIso.SUPPORTED_EXTENSIONS)
        assumeTrue(ChdNative.available)
        open(File(fixtures, "ra_hash/synthetic-dvd.chd")).use {
            assertEquals(49152L, CompressedIso.probeInfo(it))
        }
    }

    @Test
    fun damagedChdIsAnErrorNotACrash() {
        assumeTrue(ChdNative.available)
        val good = File(fixtures, "ra_hash/synthetic-dvd.chd").readBytes()
        // Cut short, and with every byte after the header spoiled in turn.
        val cases = ArrayList<ByteArray>()
        cases.add(good.copyOf(200))
        cases.add(good.copyOf(good.size - 40))
        for (at in 124 until good.size step 7) {
            cases.add(good.copyOf().also { it[at] = (it[at].toInt() xor 0xFF).toByte() })
        }
        for ((number, bytes) in cases.withIndex()) {
            val file = File(tmp.root, "bad$number.chd")
            file.writeBytes(bytes)
            val raw = open(file)
            try {
                CompressedIso.open(file.name, raw).use { readAll(it) }
            } catch (_: IOException) {
                // refused cleanly
            } finally {
                runCatching { raw.close() }
            }
        }
    }
}
