package com.nathanneurotic.ps2servers.compression

import com.nathanneurotic.ps2servers.vfs.VfsRandomAccess
import java.io.IOException

/**
 * CHD v5 images served as plain .iso, matching udpfs_server/compressed_iso/chd.py.
 *
 * The header and CD track table are read here in Kotlin; hunks are decoded by
 * libchdr (the decoder the desktop build uses) through [ChdNative]. Without the
 * native library CHD is simply not offered, as on a desktop without libchdr.
 */
object ChdNative {
    /** Path of a host build of the library, for unit tests on a desktop JVM. */
    const val HOST_LIBRARY_PROPERTY = "ps2servers.chd.lib"

    val available: Boolean by lazy {
        try {
            val hostLibrary = System.getProperty(HOST_LIBRARY_PROPERTY).orEmpty()
            if (hostLibrary.isNotEmpty()) System.load(hostLibrary) else System.loadLibrary("ps2chd")
            true
        } catch (_: Throwable) {
            false
        }
    }

    /** A handle, or 0 with the reason in status[0]. A handle may be negative (tagged pointer). */
    external fun nativeOpen(source: VfsRandomAccess, status: IntArray): Long
    external fun nativeReadHunk(handle: Long, hunk: Int, out: ByteArray): Int
    external fun nativeClose(handle: Long)
}

/** What the fixed 124-byte CHD v5 header and the CD track table say about an image. */
class ChdLayout private constructor(
    val hunkBytes: Int,
    val hunkCount: Int,
    val framesPerHunk: Int,
    val isoSize: Long
) {
    val isCd: Boolean get() = framesPerHunk > 0
    val blockSize: Int get() = if (isCd) framesPerHunk * USER_DATA else hunkBytes

    companion object {
        const val HEADER_BYTES = 124
        const val CD_FRAME_BYTES = 2448 // 2352-byte sector + 96-byte subcode
        const val CD_SECTOR_BYTES = 2352
        const val USER_DATA = 2048
        private const val MAX_HUNK_BYTES = 16 * 1024 * 1024
        private const val MAX_METADATA_ENTRIES = 4096
        private const val MAX_TRACK_METADATA_BYTES = 4096
        private const val MAX_TRACKS = 99
        private const val PADDING_FRAMES = 4
        private val MAGIC = "MComprHD".toByteArray(Charsets.US_ASCII)
        private val CD_CODECS = setOf(0x63646c7aL, 0x63647a6cL, 0x6364666cL) // cdlz cdzl cdfl
        private val CD_TRACK_TAGS = setOf("CHT2", "CHTR")

        fun isChd(header: ByteArray, length: Int): Boolean =
            length >= MAGIC.size && MAGIC.indices.all { header[it] == MAGIC[it] }

        /** Reads the layout, or throws IOException when this is not a servable CHD v5. */
        fun read(access: VfsRandomAccess): ChdLayout {
            val header = ByteArray(HEADER_BYTES)
            if (readFully(access, 0L, header) != HEADER_BYTES || !isChd(header, HEADER_BYTES)) {
                throw IOException("Not a complete CHD header")
            }
            if (u32(header, 8) != HEADER_BYTES.toLong() || u32(header, 12) != 5L) {
                throw IOException("Only CHD version 5 is supported")
            }
            val logicalBytes = u64(header, 32)
            val hunkBytes = u32(header, 56)
            val unitBytes = u32(header, 60)
            if (hunkBytes <= 0L || hunkBytes > MAX_HUNK_BYTES || logicalBytes <= 0L) {
                throw IOException("Unsupported CHD geometry")
            }
            val hunkCount = (logicalBytes + hunkBytes - 1) / hunkBytes
            if (hunkCount > Int.MAX_VALUE) throw IOException("CHD has too many hunks")
            // The same rule as the desktop: a CD unit size or any CD codec, and a
            // hunk that is a whole number of 2448-byte frames.
            val cdCodec = (0 until 4).any { u32(header, 16 + it * 4) in CD_CODECS }
            val isCd = (unitBytes == CD_FRAME_BYTES.toLong() || cdCodec) &&
                hunkBytes % CD_FRAME_BYTES == 0L
            if (!isCd) {
                return ChdLayout(hunkBytes.toInt(), hunkCount.toInt(), 0, logicalBytes)
            }
            val framesPerHunk = (hunkBytes / CD_FRAME_BYTES).toInt()
            val roundedFrames = hunkCount * framesPerHunk
            // chdman pads a CD to whole hunks; the track table says where it ends.
            val frames = trackFrames(access, u64(header, 48))
                ?.takeIf { it in 1..roundedFrames } ?: roundedFrames
            return ChdLayout(hunkBytes.toInt(), hunkCount.toInt(), framesPerHunk, frames * USER_DATA)
        }

        /** Frames up to the end of the last track, or null without a usable table. */
        private fun trackFrames(access: VfsRandomAccess, metadataOffset: Long): Long? {
            val fileSize = access.size()
            val frames = HashMap<Int, Long>()
            val visited = HashSet<Long>()
            var offset = metadataOffset
            val entry = ByteArray(16)
            while (offset != 0L) {
                if (visited.size >= MAX_METADATA_ENTRIES || !visited.add(offset) ||
                    offset < HEADER_BYTES || offset > fileSize - 16 ||
                    readFully(access, offset, entry) != 16
                ) return null
                val tag = String(entry, 0, 4, Charsets.ISO_8859_1)
                val length = ((entry[5].toInt() and 0xFF) shl 16) or
                    ((entry[6].toInt() and 0xFF) shl 8) or (entry[7].toInt() and 0xFF)
                if (tag in CD_TRACK_TAGS) {
                    if (length !in 1..MAX_TRACK_METADATA_BYTES) return null
                    val data = ByteArray(length)
                    if (readFully(access, offset + 16, data) != length) return null
                    val fields = HashMap<String, String>()
                    for (token in String(data, Charsets.ISO_8859_1).trimEnd('\u0000').split(' ', '\t', '\n', '\r')) {
                        val colon = token.indexOf(':')
                        if (colon > 0) fields[token.substring(0, colon)] = token.substring(colon + 1)
                    }
                    val number = fields["TRACK"]?.toIntOrNull() ?: return null
                    val count = fields["FRAMES"]?.toLongOrNull() ?: return null
                    if (number !in 1..MAX_TRACKS || count <= 0L) return null
                    frames[number] = count
                }
                offset = u64(entry, 8)
            }
            if (frames.isEmpty()) return null
            val last = frames.keys.max()
            var total = 0L
            for (number in frames.keys.sorted()) {
                val count = frames.getValue(number)
                total += if (number == last) count else count + (PADDING_FRAMES - count % PADDING_FRAMES) % PADDING_FRAMES
            }
            return total
        }

        /** 2048 bytes of ISO data from one raw 2352-byte CD sector. */
        fun extractUserData(hunk: ByteArray, sectorStart: Int, out: ByteArray, outStart: Int) {
            var sync = hunk[sectorStart] == 0.toByte() && hunk[sectorStart + 11] == 0.toByte()
            var i = 1
            while (sync && i <= 10) {
                sync = hunk[sectorStart + i] == 0xFF.toByte()
                i++
            }
            // Mode 2 Form 1 keeps its data after an 8-byte subheader; Mode 1 does not.
            val offset = if (!sync) 0 else if (hunk[sectorStart + 15] == 2.toByte()) 24 else 16
            System.arraycopy(hunk, sectorStart + offset, out, outStart, USER_DATA)
        }

        private fun readFully(access: VfsRandomAccess, offset: Long, out: ByteArray): Int {
            var total = 0
            while (total < out.size) {
                val n = access.readAt(offset + total, out, total, out.size - total)
                if (n <= 0) break
                total += n
            }
            return total
        }

        private fun u32(b: ByteArray, at: Int): Long =
            ((b[at].toLong() and 0xFF) shl 24) or ((b[at + 1].toLong() and 0xFF) shl 16) or
                ((b[at + 2].toLong() and 0xFF) shl 8) or (b[at + 3].toLong() and 0xFF)

        private fun u64(b: ByteArray, at: Int): Long {
            val value = (u32(b, at) shl 32) or u32(b, at + 4)
            if (value < 0L) throw IOException("CHD field out of range")
            return value
        }
    }
}

class ChdRandomAccess(
    raw: VfsRandomAccess,
    cacheCapacity: Int = 32
) : BlockCachedRandomAccess(raw, cacheCapacity) {
    private val layout: ChdLayout
    private var handle: Long = 0L
    private val hunk: ByteArray

    init {
        if (!ChdNative.available) throw IOException("CHD support is not available in this build")
        layout = ChdLayout.read(raw)
        val status = IntArray(1)
        handle = ChdNative.nativeOpen(raw, status)
        if (handle == 0L) throw IOException("CHD could not be opened (code ${status[0]})")
        hunk = ByteArray(layout.hunkBytes)
        uncompressedSize = layout.isoSize
        blockSize = layout.blockSize
        numBlocks = layout.hunkCount
    }

    // Called with the block cache's lock held, so one hunk is decoded at a time.
    override fun decompressBlock(blockIndex: Int): ByteArray {
        val open = handle
        if (open == 0L) throw IOException("CHD is closed")
        if (blockIndex < 0 || blockIndex >= numBlocks) throw IOException("CHD hunk $blockIndex is out of range")
        val code = ChdNative.nativeReadHunk(open, blockIndex, hunk)
        if (code != 0) throw IOException("CHD hunk $blockIndex could not be read (code $code)")
        if (!layout.isCd) return hunk.copyOf()
        val out = ByteArray(blockSize)
        for (frame in 0 until layout.framesPerHunk) {
            ChdLayout.extractUserData(hunk, frame * ChdLayout.CD_FRAME_BYTES, out, frame * ChdLayout.USER_DATA)
        }
        return out
    }

    @Synchronized
    override fun close() {
        val open = handle
        handle = 0L
        if (open != 0L) ChdNative.nativeClose(open)
        super.close()
    }
}
