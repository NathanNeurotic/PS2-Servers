package com.nathanneurotic.ps2servers.library

import com.nathanneurotic.ps2servers.compression.ChdNative
import com.nathanneurotic.ps2servers.vfs.FileVfsRoot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/** The same made-up disc as tests/test_disc_identity.py builds; no retail data. */
class GameLibraryTest {
    @Rule
    @JvmField
    val tmp = TemporaryFolder()

    private val sector = 2048

    private fun both(value: Int, width: Int = 4): ByteArray {
        val out = ByteArray(width * 2)
        for (i in 0 until width) {
            out[i] = (value ushr (8 * i)).toByte()
            out[width * 2 - 1 - i] = (value ushr (8 * i)).toByte()
        }
        return out
    }

    private fun record(name: ByteArray, at: Int, size: Int, directory: Boolean = false): ByteArray {
        var length = 33 + name.size
        length += length % 2
        val data = ByteArray(length)
        data[0] = length.toByte()
        both(at).copyInto(data, 2)
        both(size).copyInto(data, 10)
        data[25] = if (directory) 2 else 0
        both(1, 2).copyInto(data, 28)
        data[32] = name.size.toByte()
        name.copyInto(data, 33)
        return data
    }

    private fun iso(
        boot: String = "SLUS_123.45",
        cnf: String? = null,
        elf: ByteArray = byteArrayOf(0x7F, 'E'.code.toByte(), 'L'.code.toByte(), 'F'.code.toByte()) + ByteArray(140),
        nested: Boolean = false,
        duplicate: Boolean = false
    ): ByteArray {
        val image = ByteArray(32 * sector)
        val bootPath = (if (nested) "GAME\\" else "") + boot
        val text = (cnf ?: "BOOT2 = cdrom0:\\$bootPath;1\r\nVER = 1.00\r\n").toByteArray(Charsets.US_ASCII)
        val pvd = 16 * sector
        "\u0001CD001\u0001".toByteArray(Charsets.ISO_8859_1).copyInto(image, pvd)
        both(image.size / sector).copyInto(image, pvd + 80)
        both(sector, 2).copyInto(image, pvd + 128)
        val root = record(byteArrayOf(0), 20, sector, true)
        root.copyInto(image, pvd + 156)
        var directory = root + record(byteArrayOf(1), 20, sector, true) +
            record("SYSTEM.CNF;1".toByteArray(), 21, text.size)
        val bootEntry = record("$boot;1".toByteArray(), 23, elf.size)
        if (nested) {
            directory += record("GAME".toByteArray(), 22, sector, true)
            (record(byteArrayOf(0), 22, sector, true) + record(byteArrayOf(1), 20, sector, true) + bootEntry)
                .copyInto(image, 22 * sector)
        } else {
            directory += bootEntry
            if (duplicate) {
                directory += record("${boot.lowercase()};1".toByteArray(), 24, elf.size)
                elf.copyInto(image, 24 * sector)
            }
        }
        directory.copyInto(image, 20 * sector)
        text.copyInto(image, 21 * sector)
        elf.copyInto(image, 23 * sector)
        return image
    }

    private fun put(folder: String, name: String, bytes: ByteArray): File {
        val dir = File(tmp.root, folder).apply { mkdirs() }
        return File(dir, name).apply { writeBytes(bytes) }
    }

    private fun inspect(bytes: ByteArray, name: String = "Game.iso"): DiscIdentity {
        File(tmp.root, "DVD").deleteRecursively()
        put("DVD", name, bytes)
        val vfs = FileVfsRoot(tmp.root, isReadOnly = true)
        return GameLibrary.inspect(vfs, GameLibrary.scan(vfs).single())
    }

    @Test
    fun scanListsImagesInDvdAndCdWithTitlesAndFilenameIds() {
        put("DVD", "SLUS_200.01.Some Game.iso", ByteArray(10))
        put("dvd", "notes.txt", ByteArray(1))
        put("CD", "SLES-123.45 Other_Game.cso", ByteArray(7))
        put("CD", "No Serial Here.zso", ByteArray(3))
        put("ART", "SLUS_200.01_COV.png", ByteArray(3))
        val games = GameLibrary.scan(FileVfsRoot(tmp.root, isReadOnly = true))
        assertEquals(listOf("No Serial Here", "Other Game", "Some Game"), games.map { it.title })
        assertEquals(listOf("", "SLES_123.45", "SLUS_200.01"), games.map { it.filenameId })
        assertEquals(listOf("ZSO", "CSO", "ISO"), games.map { it.format })
        assertEquals(listOf("CD", "CD", "DVD"), games.map { it.folder })
        assertEquals(listOf("Other Game"), GameLibrary.filter(games, "sles other").map { it.title })
        assertEquals(3, GameLibrary.filter(games, "  ").size)
    }

    @Test
    fun inspectReadsTheSerialFromTheDiscItself() {
        assertEquals(DiscIdentity("verified", "SLUS_123.45", "SLUS_123.45",
            "SYSTEM.CNF BOOT2 serial and referenced ELF signature inspected."), inspect(iso()))
        val nested = inspect(iso(nested = true), "SLES_999.99.Wrong Name.iso")
        assertEquals("verified", nested.status)
        assertEquals("SLUS_123.45", nested.discId)
        assertEquals("GAME/SLUS_123.45", nested.bootPath)
    }

    @Test
    fun inspectSaysWhyWhenItCannotVouchForADisc() {
        assertEquals("unknown", inspect(iso(cnf = "VER = 1.00\r\n")).status)
        assertEquals("unknown", inspect(iso(cnf = "BOOT2 = cdrom0:\\A;1\r\nBOOT2 = cdrom0:\\B;1\r\n")).status)
        assertEquals("unknown", inspect(iso(boot = "MAIN.ELF")).status)
        assertEquals("invalid", inspect(iso(elf = ByteArray(64))).status)
        assertEquals("invalid", inspect(iso(cnf = "BOOT2 = cdrom0:\\SLUS_000.00;1\r\n")).status)
        assertEquals("invalid", inspect(iso(duplicate = true)).status)
        assertEquals("invalid", inspect(ByteArray(40 * sector)).status)
        assertEquals("invalid", inspect(ByteArray(100)).status)
        val cut = iso().copyOf(21 * sector)
        assertEquals("invalid", inspect(cut).status)
        // Every byte of the directory and descriptor spoiled in turn: an answer, never a crash.
        val good = iso()
        for (at in (16 * sector until 16 * sector + 200) + (20 * sector until 20 * sector + 160)) {
            val bad = good.copyOf().also { it[at] = (it[at].toInt() xor 0xFF).toByte() }
            assertTrue(inspect(bad).status in setOf("verified", "unknown", "invalid", "unsupported"))
        }
    }

    @Test
    fun inspectReadsACompressedDiscThroughItsDecoder() {
        assumeTrue(ChdNative.available)
        val fixtures = generateSequence(File("").absoluteFile) { it.parentFile }
            .map { File(it, "tests/fixtures") }.first { it.isDirectory }
        val result = inspect(File(fixtures, "ra_hash/synthetic-identity.chd").readBytes(), "Game.chd")
        assertEquals("verified", result.status)
        assertEquals("SLUS_123.45", result.discId)
        assertEquals("GAME/SLUS_123.45", result.bootPath)
    }
}
