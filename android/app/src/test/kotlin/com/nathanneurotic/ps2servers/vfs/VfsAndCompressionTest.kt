package com.nathanneurotic.ps2servers.vfs

import com.nathanneurotic.ps2servers.compression.CompressedIso
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.zip.Deflater

class VfsAndCompressionTest {
    @Rule
    @JvmField
    val tmp = TemporaryFolder()

    @Test
    fun pathGuardBlocksTraversalAndReservedWindowsNames() {
        assertEquals("", PathGuard.normalizeRelative("/"))
        assertEquals("DVD/GAME.ISO", PathGuard.normalizeRelative("\\DVD//GAME.ISO"))
        try {
            PathGuard.normalizeRelative("../secret.txt")
            fail("Expected traversal rejection")
        } catch (_: VfsPathException) {
        }
        try {
            PathGuard.normalizeRelative("DVD/CON.txt", strictWindowsNames = true)
            fail("Expected Windows reserved device name rejection")
        } catch (_: VfsPathException) {
        }
    }

    @Test
    fun fileVfsSupportsCrudAndCursor() {
        val root = FileVfsRoot(tmp.root, isReadOnly = false)
        assertTrue(root.mkdir("DVD"))
        root.openWrite("DVD/SLUS_200.01.ISO", create = true, truncate = true).use { ra ->
            val payload = "PS2-DISC-HEADER".toByteArray(Charsets.US_ASCII)
            ra.writeAt(0L, payload, 0, payload.size)
            assertEquals(payload.size.toLong(), ra.size())
        }
        assertEquals(listOf("SLUS_200.01.ISO"), root.list("DVD").map { it.name })
        assertTrue(root.rename("DVD/SLUS_200.01.ISO", "DVD/RENAMED.ISO", replaceIfExists = true))
        assertNull(root.stat("DVD/SLUS_200.01.ISO"))
        assertNotNull(root.stat("DVD/RENAMED.ISO"))

        root.openRead("DVD/RENAMED.ISO").use { ra ->
            val cursor = VfsCursorHandle(ra, writable = false)
            cursor.seek(4L, 0)
            assertEquals("DISC", cursor.read(4).toString(Charsets.US_ASCII))
        }
        assertTrue(root.deleteFile("DVD/RENAMED.ISO"))
        assertTrue(root.deleteDirectory("DVD"))
        assertFalse(File(tmp.root, "DVD").exists())
    }

    @Test
    fun replaceRenameGuardsEnforceTypeAndNonEmptyDirectoryChecks() {
        assertFalse(SafVfsRoot.canReplaceDestination(false, srcIsDir = false, dstIsDir = false) { true })
        assertFalse(SafVfsRoot.canReplaceDestination(true, srcIsDir = false, dstIsDir = true) { true })
        assertFalse(SafVfsRoot.canReplaceDestination(true, srcIsDir = true, dstIsDir = false) { true })
        assertFalse(SafVfsRoot.canReplaceDestination(true, srcIsDir = true, dstIsDir = true) { false })
        assertTrue(SafVfsRoot.canReplaceDestination(true, srcIsDir = true, dstIsDir = true) { true })
        assertTrue(SafVfsRoot.canReplaceDestination(true, srcIsDir = false, dstIsDir = false) { false })
        assertNull(
            SafVfsRoot.queryWithFallback<String>(
                primary = { throw SecurityException("denied") },
                fallback = { throw IllegalStateException("provider down") }
            )
        )
        assertNull(
            SafVfsRoot.queryWithFallback<String>(
                primary = { null },
                fallback = { null }
            )
        )
        assertFalse(
            SafVfsRoot.canReplaceDestination(true, srcIsDir = true, dstIsDir = true) {
                val children = SafVfsRoot.queryWithFallback<String>(
                    primary = { throw RuntimeException("projection failed") },
                    fallback = { null }
                )
                children != null && children.isEmpty()
            }
        )
        assertEquals(
            listOf("GAME.ISO"),
            SafVfsRoot.queryWithFallback(
                primary = { throw IllegalArgumentException("unsupported projection") },
                fallback = { listOf("GAME.ISO") }
            )
        )

        val root = FileVfsRoot(tmp.root, isReadOnly = false)
        assertTrue(root.mkdir("SRC_DIR"))
        assertTrue(root.mkdir("NONEMPTY_DIR"))
        assertTrue(root.mkdir("EMPTY_DIR"))
        root.openWrite("SRC_FILE.ISO", create = true, truncate = true).close()
        root.openWrite("NONEMPTY_DIR/CHILD.ISO", create = true, truncate = true).close()

        assertFalse(root.rename("SRC_FILE.ISO", "EMPTY_DIR", replaceIfExists = true))
        assertFalse(root.rename("SRC_DIR", "NONEMPTY_DIR", replaceIfExists = true))
        assertFalse(root.rename("SRC_DIR", "SRC_DIR/SUB", replaceIfExists = true))
        assertTrue(File(tmp.root, "NONEMPTY_DIR/CHILD.ISO").isFile)
        assertTrue(root.rename("SRC_DIR", "EMPTY_DIR", replaceIfExists = true))
        assertNull(root.stat("SRC_DIR"))
        assertNotNull(root.stat("EMPTY_DIR"))

        // Truncated/oversized CSO and ZSO headers claiming 512 GiB must throw IOException, not OOM.
        val bogusCso = File(tmp.root, "BOGUS.CSO")
        bogusCso.writeBytes(
            ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN).apply {
                put("CISO".toByteArray(Charsets.US_ASCII))
                putInt(24)
                putLong(512L * 1024 * 1024 * 1024)
                putInt(2048)
                put(1.toByte()); put(0.toByte()); putShort(0)
            }.array()
        )
        try {
            CompressedIso.open("BOGUS.CSO", root.openRead("BOGUS.CSO")).close()
            fail("Expected truncated CSO offset table rejection")
        } catch (_: java.io.IOException) {
        }

        val bogusZso = File(tmp.root, "BOGUS.ZSO")
        bogusZso.writeBytes(
            ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN).apply {
                put("ZISO".toByteArray(Charsets.US_ASCII))
                putInt(24)
                putLong(512L * 1024 * 1024 * 1024)
                putInt(2048)
                put(1.toByte()); put(0.toByte()); putShort(0)
            }.array()
        )
        try {
            CompressedIso.open("BOGUS.ZSO", root.openRead("BOGUS.ZSO")).close()
            fail("Expected truncated ZSO offset table rejection")
        } catch (_: java.io.IOException) {
        }

        // Valid 32-byte header+table claiming a 1 GiB block span must throw IOException on read, not OOM.
        val bogusBlockCso = File(tmp.root, "BOGUS_BLK.CSO")
        bogusBlockCso.writeBytes(
            ByteBuffer.allocate(32).order(ByteOrder.LITTLE_ENDIAN).apply {
                put("CISO".toByteArray(Charsets.US_ASCII))
                putInt(24)
                putLong(2048L)
                putInt(2048)
                put(1.toByte()); put(0.toByte()); putShort(0)
                putInt(32)
                putInt(0x40000020)
            }.array()
        )
        CompressedIso.open("BOGUS_BLK.CSO", root.openRead("BOGUS_BLK.CSO")).use { ra ->
            try {
                ra.readAt(0L, ByteArray(2048), 0, 2048)
                fail("Expected corrupt CSO block length rejection")
            } catch (_: java.io.IOException) {
            }
        }

        val bogusBlockZso = File(tmp.root, "BOGUS_BLK.ZSO")
        bogusBlockZso.writeBytes(
            ByteBuffer.allocate(32).order(ByteOrder.LITTLE_ENDIAN).apply {
                put("ZISO".toByteArray(Charsets.US_ASCII))
                putInt(24)
                putLong(2048L)
                putInt(2048)
                put(1.toByte()); put(0.toByte()); putShort(0)
                putInt(32)
                putInt(0x40000020)
            }.array()
        )
        CompressedIso.open("BOGUS_BLK.ZSO", root.openRead("BOGUS_BLK.ZSO")).use { ra ->
            try {
                ra.readAt(0L, ByteArray(2048), 0, 2048)
                fail("Expected corrupt ZSO block length rejection")
            } catch (_: java.io.IOException) {
            }
        }
    }

    @Test
    fun androidStorageFindsOneFileWithoutListingItsFolder() {
        val storage = "com.android.externalstorage.documents"
        val names = listOf("SLUS_200.01_COV.png", "a b: 100% (\u00e9) #1?.png")
        val documents = names.map { "primary:PS2/ART/$it" }.toSet() +
            setOf("1234-5678:ART", "primary:PS2/Android/x")
        var listings = 0
        fun find(authority: String?, rootId: String, relPath: String): String? = SafVfsRoot.findDocument(
            authority, rootId, relPath,
            byId = { id -> id.takeIf { it in documents } },
            byListing = { listings++; "listed" }
        )

        for (name in names) {
            assertEquals("primary:PS2/ART/$name", find(storage, "primary:PS2", "ART/$name"))
        }
        assertEquals("primary:PS2/ART/${names[0]}", find(storage, "primary:PS2/", "ART/${names[0]}"))
        assertEquals("1234-5678:ART", find(storage, "1234-5678:", "ART"))
        // A nested folder named Android under a shared subfolder is not the volume's Android/ tree.
        assertEquals("primary:PS2/Android/x", find(storage, "primary:PS2", "Android/x"))
        // Loaders ask for a lot of art that is not there; that must not list the folder either.
        assertNull(find(storage, "primary:PS2", "ART/SLUS_200.01_LGO.png"))
        assertEquals(0, listings)

        assertEquals("listed", find("com.example.documents", "primary:PS2", "ART/${names[0]}"))
        assertEquals("listed", find(null, "primary:PS2", "ART/${names[0]}"))
        assertEquals("listed", find(storage, "no-colon-id", "ART/${names[0]}"))
        // Other apps' folders, which Android leaves out of its listings, whether a whole drive or Android/ is shared.
        assertEquals("listed", find(storage, "primary:", "android/data/com.example/files/x"))
        assertEquals("listed", find(storage, "primary:", "Android"))
        assertEquals("listed", find(storage, "primary:Android", "data/com.example/files/x"))
        assertEquals(6, listings)
    }

    @Test
    fun snapshotCacheRejectsPreInvalidationRefillAndKeepsPostFetchTtl() {
        var now = 0L
        val cache = SafVfsRoot.SnapshotCache<String>(ttlMs = 2000L, clockMs = { now })

        // Slow fetch starts before invalidation and finishes afterward; stale empty snapshot must not populate cache.
        val (initial, gen0) = cache.getDir("DIR")
        assertNull(initial)
        now = 1000L
        cache.invalidate("DIR")
        now = 3000L
        assertFalse(cache.putDirIfCurrent("DIR", gen0, emptyList()))
        assertFalse(cache.putLastSingleIfCurrent(gen0, "stale"))
        assertNull(cache.getDir("DIR").first)
        assertNull(cache.findCachedItem("DIR") { it == "stale" }.first)

        // Fresh fetch started after invalidation taking longer than TTL is still valid for TTL after completion.
        val (_, gen1) = cache.getDir("DIR")
        now = 6000L
        assertTrue(cache.putDirIfCurrent("DIR", gen1, listOf("a")))
        now = 7500L
        assertEquals(listOf("a"), cache.getDir("DIR").first)
        now = 8000L
        assertNull(cache.getDir("DIR").first)
    }

    @Test
    fun fileVfsCreateOnlyRefusesOverwriteAndRenamePredicateGuardsReplacement() {
        val root = FileVfsRoot(tmp.root, isReadOnly = false)
        val original = "ORIGINAL-SAVE-DATA".toByteArray(Charsets.US_ASCII)
        val srcData = "NEW-SAVE-DATA".toByteArray(Charsets.US_ASCII)
        File(tmp.root, "SAVE.PSU").writeBytes(original)
        File(tmp.root, "SRC.PSU").writeBytes(srcData)

        try {
            root.openWrite("SAVE.PSU", create = true, truncate = true, createOnly = true).close()
            fail("Expected STATUS_OBJECT_NAME_COLLISION for createOnly on existing file")
        } catch (e: VfsPathException) {
            assertEquals("STATUS_OBJECT_NAME_COLLISION", e.code)
        }
        assertArrayEquals(original, File(tmp.root, "SAVE.PSU").readBytes())

        assertFalse(root.rename("SRC.PSU", "SAVE.PSU", replaceIfExists = true) { false })
        assertArrayEquals(srcData, File(tmp.root, "SRC.PSU").readBytes())
        assertArrayEquals(original, File(tmp.root, "SAVE.PSU").readBytes())
    }

    @Test
    fun csoAndZsoDecompressExactBytesAcrossBlockBoundaries() {
        val blockSize = 2048
        val raw = ByteArray(blockSize * 3) { i -> ((i * 31 + 7) and 0xFF).toByte() }
        // Make block 1 highly compressible so it uses compressed storage.
        for (i in blockSize until blockSize * 2) {
            raw[i] = (0x41 + (i % 4)).toByte()
        }

        // Build CSO v1
        val csoBlocks = ArrayList<Pair<Boolean, ByteArray>>()
        val deflater = Deflater(Deflater.DEFAULT_COMPRESSION, true)
        for (b in 0 until 3) {
            val slice = raw.copyOfRange(b * blockSize, (b + 1) * blockSize)
            if (b == 1) {
                deflater.reset()
                deflater.setInput(slice)
                deflater.finish()
                val buf = ByteArray(blockSize * 2)
                val n = deflater.deflate(buf)
                csoBlocks.add(false to buf.copyOf(n))
            } else {
                csoBlocks.add(true to slice)
            }
        }
        deflater.end()

        val csoHeaderSize = 24
        val indexSize = 4 * 4
        var offset = csoHeaderSize + indexSize
        val index = IntArray(4)
        for (b in 0 until 3) {
            val (rawFlag, payload) = csoBlocks[b]
            index[b] = offset or (if (rawFlag) 0x80000000.toInt() else 0)
            offset += payload.size
        }
        index[3] = offset

        val csoFile = File(tmp.root, "TEST.CSO")
        csoFile.outputStream().use { out ->
            val hdr = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
            hdr.put("CISO".toByteArray(Charsets.US_ASCII))
            hdr.putInt(24)
            hdr.putLong(raw.size.toLong())
            hdr.putInt(blockSize)
            hdr.put(1.toByte())
            hdr.put(0.toByte())
            hdr.putShort(0)
            out.write(hdr.array())
            val idxBuf = ByteBuffer.allocate(index.size * 4).order(ByteOrder.LITTLE_ENDIAN)
            for (v in index) idxBuf.putInt(v)
            out.write(idxBuf.array())
            for ((_, payload) in csoBlocks) out.write(payload)
        }

        // Also build ZSO using raw block + LZ4 token literal-only block for block 1
        val zsoFile = File(tmp.root, "TEST2.ZSO")
        val block1 = raw.copyOfRange(blockSize, blockSize * 2)
        // Encode literal length 2048 = 15 + 255*7 + 248
        val lz4Block = ByteArray(1 + 8 + blockSize)
        lz4Block[0] = 0xF0.toByte()
        for (k in 1..7) lz4Block[k] = 255.toByte()
        lz4Block[8] = (2048 - 15 - 7 * 255).toByte()
        System.arraycopy(block1, 0, lz4Block, 9, blockSize)

        var zOff = 24 + 4 * 4
        val zIdx = IntArray(4)
        val zPayloads = listOf(
            true to raw.copyOfRange(0, blockSize),
            false to lz4Block,
            true to raw.copyOfRange(blockSize * 2, blockSize * 3)
        )
        for (b in 0 until 3) {
            val (rawFlag, payload) = zPayloads[b]
            zIdx[b] = zOff or (if (rawFlag) 0x80000000.toInt() else 0)
            zOff += payload.size
        }
        zIdx[3] = zOff
        zsoFile.outputStream().use { out ->
            val hdr = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
            hdr.put("ZISO".toByteArray(Charsets.US_ASCII))
            hdr.putInt(24)
            hdr.putLong(raw.size.toLong())
            hdr.putInt(blockSize)
            hdr.put(1.toByte())
            hdr.put(0.toByte())
            hdr.putShort(0)
            out.write(hdr.array())
            val idxBuf = ByteBuffer.allocate(zIdx.size * 4).order(ByteOrder.LITTLE_ENDIAN)
            for (v in zIdx) idxBuf.putInt(v)
            out.write(idxBuf.array())
            for ((_, p) in zPayloads) out.write(p)
        }

        val vfs = FileVfsRoot(tmp.root)
        CompressedIso.open("TEST.CSO", vfs.openRead("TEST.CSO")).use { ra ->
            assertEquals(raw.size.toLong(), ra.size())
            val read = ByteArray(3000)
            var got = 0
            while (got < read.size) {
                val n = ra.readAt(1500L + got, read, got, read.size - got)
                if (n <= 0) break
                got += n
            }
            assertEquals(3000, got)
            assertArrayEquals(raw.copyOfRange(1500, 4500), read)
        }
        CompressedIso.open("TEST2.ZSO", vfs.openRead("TEST2.ZSO")).use { ra ->
            val read = ByteArray(2500)
            var got = 0
            while (got < read.size) {
                val n = ra.readAt(1800L + got, read, got, read.size - got)
                if (n <= 0) break
                got += n
            }
            assertEquals(2500, got)
            assertArrayEquals(raw.copyOfRange(1800, 4300), read)
        }
        val sibling = CompressedIso.resolveVirtualSibling(vfs, "TEST.ISO")
        assertNotNull(sibling)
        sibling!!.second.use {
            assertEquals("TEST.CSO", sibling.first)
        }
    }

    @Test
    fun virtualExfatGeneratesValidMbrBootAndReadsHostedFilePayload() {
        val folder = tmp.newFolder("games")
        val dvd = File(folder, "DVD")
        assertTrue(dvd.mkdirs())
        val payload = ByteArray(4096) { i -> ((i * 13 + 5) and 0xFF).toByte() }
        File(dvd, "DEMO.ISO").writeBytes(payload)

        val vfs = FileVfsRoot(folder, isReadOnly = true)
        VirtualExfatDevice(vfs).use { disk ->
            assertTrue(disk.sectorCount() > 2048L)

            // MBR at sector 0
            disk.seek(0L, 1L)
            val mbr = disk.readSequential(512)
            assertEquals(0x55, mbr[510].toInt() and 0xFF)
            assertEquals(0xAA, mbr[511].toInt() and 0xFF)
            assertEquals(0x07, mbr[446 + 4].toInt() and 0xFF)

            // VBR at partition start (sector 2048)
            disk.seek(VirtualExfatDevice.PARTITION_OFFSET_SECTORS, 1L)
            val vbr = disk.readSequential(512)
            assertEquals("EXFAT   ", String(vbr, 3, 8, Charsets.US_ASCII))
            val bb = ByteBuffer.wrap(vbr).order(ByteOrder.LITTLE_ENDIAN)
            val heapOffset = bb.getInt(88).toLong()
            val rootCluster = bb.getInt(96).toLong()

            // Root directory holds 0x81 bitmap, 0x82 upcase, 0x83 PS2SERVER label, and DVD dir (0x85)
            val rootByteOffset = (VirtualExfatDevice.PARTITION_OFFSET_SECTORS + heapOffset) * 512L +
                (rootCluster - 2L) * VirtualExfatDevice.CLUSTER_SIZE
            val rootDir = ByteArray(512)
            disk.readAt(rootByteOffset, rootDir, 0, 512)
            assertEquals(0x81, rootDir[0].toInt() and 0xFF)
            assertEquals(0x82, rootDir[32].toInt() and 0xFF)
            assertEquals(0x83, rootDir[64].toInt() and 0xFF)
            assertEquals(0x85, rootDir[96].toInt() and 0xFF)

            val dvdCluster = ByteBuffer.wrap(rootDir, 96 + 32 + 20, 4).order(ByteOrder.LITTLE_ENDIAN).int.toLong()
            val dvdByteOffset = (VirtualExfatDevice.PARTITION_OFFSET_SECTORS + heapOffset) * 512L +
                (dvdCluster - 2L) * VirtualExfatDevice.CLUSTER_SIZE
            val dvdDir = ByteArray(256)
            disk.readAt(dvdByteOffset, dvdDir, 0, 256)
            assertEquals(0x85, dvdDir[0].toInt() and 0xFF)
            val fileCluster = ByteBuffer.wrap(dvdDir, 32 + 20, 4).order(ByteOrder.LITTLE_ENDIAN).int.toLong()
            val fileLen = ByteBuffer.wrap(dvdDir, 32 + 24, 8).order(ByteOrder.LITTLE_ENDIAN).long
            assertEquals(payload.size.toLong(), fileLen)

            val fileByteOffset = (VirtualExfatDevice.PARTITION_OFFSET_SECTORS + heapOffset) * 512L +
                (fileCluster - 2L) * VirtualExfatDevice.CLUSTER_SIZE
            val readBack = ByteArray(payload.size)
            val got = disk.readAt(fileByteOffset, readBack, 0, readBack.size)
            assertEquals(payload.size, got)
            assertArrayEquals(payload, readBack)
        }
    }
}
