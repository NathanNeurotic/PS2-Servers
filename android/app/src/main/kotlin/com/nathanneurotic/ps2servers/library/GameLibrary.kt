package com.nathanneurotic.ps2servers.library

import com.nathanneurotic.ps2servers.compression.CompressedIso
import com.nathanneurotic.ps2servers.vfs.VfsRandomAccess
import com.nathanneurotic.ps2servers.vfs.VfsRoot
import java.util.Locale

/** One disc image found in the games folder. */
data class LibraryGame(
    val folder: String,
    val fileName: String,
    val relativePath: String,
    val title: String,
    /** The serial the file name starts with, or "" (a name is a label, not a check). */
    val filenameId: String,
    val sizeBytes: Long,
    val format: String
)

/** What reading the disc's own boot files found. Mirrors launcher/disc_identity.py. */
data class DiscIdentity(
    val status: String, // verified | unknown | invalid | unsupported | unavailable
    val discId: String = "",
    val bootPath: String = "",
    val detail: String = ""
)

/**
 * A read-only list of the games in the folder the servers share, and a bounded
 * look inside one image for its real disc ID. Nothing is written or cached; the
 * desktop LIBRARY page's import, artwork and editing tools are not here.
 */
object GameLibrary {
    const val MAX_GAMES = 5000
    val FOLDERS = listOf("DVD", "CD")
    private val FILENAME_SERIAL = Regex("^([A-Za-z]{4})[_-](\\d{3})\\.(\\d{2})(?=[. _-]|$)")
    private val SERIAL_PREFIX = Regex("^[A-Za-z]{4}[_-]\\d{3}\\.\\d{2}[. _-]*")

    fun imageExtensions(): List<String> = listOf(".iso") + CompressedIso.SUPPORTED_EXTENSIONS

    fun filenameSerial(fileName: String): String {
        val m = FILENAME_SERIAL.find(stem(fileName)) ?: return ""
        return "${m.groupValues[1]}_${m.groupValues[2]}.${m.groupValues[3]}".uppercase(Locale.US)
    }

    fun visibleTitle(fileName: String): String {
        val stem = stem(fileName)
        return SERIAL_PREFIX.replace(stem, "").replace('_', ' ').trim().ifEmpty { stem }
    }

    private fun stem(fileName: String): String {
        val dot = fileName.lastIndexOf('.')
        return if (dot > 0) fileName.substring(0, dot) else fileName
    }

    /** Every image in DVD/ and CD/ (any letter case), sorted by title. */
    fun scan(vfs: VfsRoot): List<LibraryGame> {
        val extensions = imageExtensions()
        val games = ArrayList<LibraryGame>()
        val top = runCatching { vfs.list("") }.getOrDefault(emptyList())
        for (wanted in FOLDERS) {
            val dir = top.firstOrNull { it.isDirectory && it.name.equals(wanted, ignoreCase = true) } ?: continue
            for (entry in runCatching { vfs.list(dir.relativePath) }.getOrDefault(emptyList())) {
                if (entry.isDirectory) continue
                val lower = entry.name.lowercase(Locale.US)
                val ext = extensions.firstOrNull { lower.endsWith(it) } ?: continue
                if (games.size >= MAX_GAMES) break
                games.add(LibraryGame(
                    folder = wanted,
                    fileName = entry.name,
                    relativePath = entry.relativePath,
                    title = visibleTitle(entry.name),
                    filenameId = filenameSerial(entry.name),
                    sizeBytes = entry.size,
                    format = ext.substring(1).uppercase(Locale.US)))
            }
        }
        games.sortWith(compareBy({ it.title.lowercase(Locale.US) }, { it.fileName }))
        return games
    }

    fun filter(games: List<LibraryGame>, query: String): List<LibraryGame> {
        val words = query.lowercase(Locale.US).split(' ').filter { it.isNotBlank() }
        if (words.isEmpty()) return games
        return games.filter { game ->
            val text = "${game.title} ${game.fileName} ${game.filenameId}".lowercase(Locale.US)
            words.all { it in text }
        }
    }

    /** Read SYSTEM.CNF and the program it names from inside the image. Never throws. */
    fun inspect(vfs: VfsRoot, game: LibraryGame): DiscIdentity {
        var raw: VfsRandomAccess? = null
        var logical: VfsRandomAccess? = null
        return try {
            raw = vfs.openRead(game.relativePath)
            logical = if (game.format == "ISO") raw else CompressedIso.open(game.fileName, raw)
            val size = logical.size()
            if (size > IsoInspector.MAX_DISC_BYTES) {
                DiscIdentity("unsupported", detail = "Image size exceeds the inspection limit.")
            } else {
                IsoInspector(logical, size).inspect()
            }
        } catch (e: IsoInspector.Unsupported) {
            DiscIdentity("unsupported", detail = e.message.orEmpty())
        } catch (e: IsoInspector.Invalid) {
            DiscIdentity("invalid", detail = e.message.orEmpty())
        } catch (e: Exception) {
            DiscIdentity("unavailable", detail = e.message ?: e.javaClass.simpleName)
        } finally {
            runCatching { logical?.close() }
            if (logical !== raw) runCatching { raw?.close() }
        }
    }
}

/** Bounded ISO9660 reader: root directory, SYSTEM.CNF, BOOT2, the ELF it names. */
class IsoInspector(private val source: VfsRandomAccess, private val size: Long) {
    class Unsupported(message: String) : Exception(message)
    class Invalid(message: String) : Exception(message)

    private var remaining = MAX_READ_BYTES
    private var records = 0
    private var volumeBytes = size

    private fun read(offset: Long, length: Int): ByteArray {
        if (offset < 0 || length < 0 || offset + length > volumeBytes) {
            throw Invalid("ISO9660 extent lies outside the image/volume.")
        }
        if (length > remaining) throw Unsupported("Disc metadata exceeds the inspection read budget.")
        remaining -= length
        val out = ByteArray(length)
        var done = 0
        while (done < length) {
            val got = source.readAt(offset + done, out, done, length - done)
            if (got <= 0) throw Invalid("Truncated ISO9660 data.")
            done += got
        }
        return out
    }

    /** A both-endian ISO9660 number; the two halves must agree. */
    private fun both(data: ByteArray, at: Int, half: Int): Long {
        var little = 0L
        var big = 0L
        for (i in 0 until half) {
            little = little or ((data[at + i].toLong() and 0xFF) shl (8 * i))
            big = (big shl 8) or (data[at + half + i].toLong() and 0xFF)
        }
        if (little != big) throw Invalid("ISO9660 byte-order fields disagree.")
        return little
    }

    private fun extent(record: ByteArray, directory: Boolean): Pair<Long, Int> {
        val nameLength = if (record.size > 32) record[32].toInt() and 0xFF else 0
        if (record.size < 34 || (record[0].toInt() and 0xFF) != record.size || 33 + nameLength > record.size) {
            throw Invalid("Malformed ISO9660 directory record.")
        }
        val flags = record[25].toInt() and 0xFF
        if (((flags and 2) != 0) != directory) throw Invalid("ISO9660 path has an unexpected file/directory type.")
        if (record[1].toInt() != 0 || record[26].toInt() != 0 || record[27].toInt() != 0 || (flags and 0x80) != 0) {
            throw Unsupported("Extended, interleaved or multi-extent boot metadata is unsupported.")
        }
        val lba = both(record, 2, 4)
        val length = both(record, 10, 4)
        if (lba == 0L || length == 0L || lba * SECTOR + length > volumeBytes) {
            throw Invalid("Invalid or truncated ISO9660 extent.")
        }
        if (directory && length > MAX_DIRECTORY_BYTES) throw Unsupported("ISO9660 directory exceeds the inspection limit.")
        if (length > Int.MAX_VALUE) throw Unsupported("ISO9660 extent exceeds the inspection limit.")
        return lba * SECTOR to length.toInt()
    }

    private fun root(): Pair<Long, Int> {
        if (size < 17L * SECTOR) throw Invalid("Truncated ISO image.")
        for (sector in 16 until 48) { // a boot record may come before the primary descriptor
            val d = read(sector.toLong() * SECTOR, SECTOR)
            if (String(d, 1, 6, Charsets.ISO_8859_1) != "CD001\u0001") throw Invalid("No valid ISO9660 volume descriptor.")
            val type = d[0].toInt() and 0xFF
            if (type == 255) throw Invalid("No ISO9660 primary volume descriptor.")
            if (type != 1) continue
            if (both(d, 128, 2) != SECTOR.toLong()) throw Unsupported("Only 2048-byte ISO9660 logical blocks are inspected.")
            val volume = both(d, 80, 4) * SECTOR
            if (volume < 17L * SECTOR || volume > size) throw Invalid("Invalid or truncated ISO9660 volume size.")
            volumeBytes = volume
            val length = d[156].toInt() and 0xFF
            if (156 + length > d.size) throw Invalid("Malformed ISO9660 directory record.")
            return extent(d.copyOfRange(156, 156 + length), directory = true)
        }
        throw Unsupported("No primary volume descriptor within the inspection limit.")
    }

    private fun find(directory: Pair<Long, Int>, name: String, isDirectory: Boolean = false): Pair<Long, Int>? {
        val (origin, total) = directory
        val wanted = name.uppercase(Locale.US)
        var found: Pair<Long, Int>? = null
        var offset = 0
        while (offset < total) {
            val data = read(origin + offset, minOf(SECTOR, total - offset))
            var pos = 0
            while (pos < data.size) {
                val length = data[pos].toInt() and 0xFF
                if (length == 0) break
                if (++records > MAX_RECORDS) throw Unsupported("Too many ISO9660 records for one inspection.")
                if (length < 34 || pos + length > data.size) throw Invalid("Malformed ISO9660 directory record.")
                val record = data.copyOfRange(pos, pos + length)
                val nameLength = record[32].toInt() and 0xFF
                if (nameLength == 0 || 33 + nameLength > length) throw Invalid("Malformed ISO9660 filename.")
                val rawName = record.copyOfRange(33, 33 + nameLength)
                val entryName = if (rawName.all { it >= 0 }) String(rawName, Charsets.US_ASCII).uppercase(Locale.US) else ""
                // Only no version or ;1; never the first of two look-alike entries.
                if (entryName == wanted || entryName == "$wanted;1") {
                    if (found != null) throw Invalid("Ambiguous ISO9660 boot path (duplicate names/versions).")
                    found = extent(record, isDirectory)
                }
                pos += length
            }
            offset += SECTOR
        }
        return found
    }

    fun inspect(): DiscIdentity {
        val root = root()
        val cnf = find(root, "SYSTEM.CNF")
            ?: return DiscIdentity("unknown", detail = "No SYSTEM.CNF in the ISO9660 root.")
        if (cnf.second > MAX_CNF_BYTES) throw Unsupported("SYSTEM.CNF exceeds the inspection limit.")
        val bytes = read(cnf.first, cnf.second)
        if (bytes.any { it < 0 }) throw Invalid("SYSTEM.CNF is not plain text.")
        val settings = BOOT2.findAll(String(bytes, Charsets.US_ASCII)).map { it.groupValues[1] }.toList()
        if (settings.size != 1) {
            return DiscIdentity("unknown", detail = "Expected exactly one BOOT2 setting in SYSTEM.CNF.")
        }
        val match = BOOT_TARGET.matchEntire(settings[0].trim())
            ?: return DiscIdentity("unknown", detail = "BOOT2 uses an unsupported device, path or version.")
        val pieces = match.groupValues[1].replace('\\', '/').split('/')
        if (pieces.size > MAX_PATH_DEPTH ||
            pieces.any { it.isEmpty() || it == "." || it == ".." || it.length > 64 || ':' in it }) {
            return DiscIdentity("unknown", detail = "BOOT2 path is invalid or exceeds the inspection depth.")
        }
        val bootPath = pieces.joinToString("/")
        var current = root
        for ((index, part) in pieces.withIndex()) {
            current = find(current, part, isDirectory = index < pieces.size - 1)
                ?: return DiscIdentity("invalid", bootPath = bootPath, detail = "BOOT2 executable/path is missing.")
        }
        if (current.second < 4 || !read(current.first, 4).contentEquals(ELF)) {
            return DiscIdentity("invalid", bootPath = bootPath, detail = "BOOT2 target has no ELF signature.")
        }
        if (!SERIAL.matches(pieces.last())) {
            return DiscIdentity("unknown", bootPath = bootPath,
                detail = "BOOT2 references an ELF without a canonical PS2 serial.")
        }
        return DiscIdentity("verified", pieces.last().uppercase(Locale.US), bootPath,
            "SYSTEM.CNF BOOT2 serial and referenced ELF signature inspected.")
    }

    companion object {
        const val SECTOR = 2048
        const val MAX_DISC_BYTES = 16L * 1024 * 1024 * 1024
        const val MAX_READ_BYTES = 4 * 1024 * 1024
        const val MAX_DIRECTORY_BYTES = 1024 * 1024
        const val MAX_CNF_BYTES = 16 * 1024
        const val MAX_RECORDS = 8192
        const val MAX_PATH_DEPTH = 8
        private val ELF = byteArrayOf(0x7F, 'E'.code.toByte(), 'L'.code.toByte(), 'F'.code.toByte())
        private val SERIAL = Regex("[A-Za-z]{4}_\\d{3}\\.\\d{2}")
        private val BOOT2 = Regex("(?im)^[ \\t]*BOOT2[ \\t]*=[ \\t]*([^\\r\\n]*)")
        private val BOOT_TARGET = Regex("cdrom0:[\\\\/]*([^;\\s]+)(?:;1)?", RegexOption.IGNORE_CASE)
    }
}
