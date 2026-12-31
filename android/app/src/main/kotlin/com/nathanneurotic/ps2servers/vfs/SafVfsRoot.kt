package com.nathanneurotic.ps2servers.vfs

import android.content.ContentResolver
import android.content.Context
import android.database.Cursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.os.StatFs
import android.provider.DocumentsContract
import android.system.ErrnoException
import android.system.Os
import androidx.documentfile.provider.DocumentFile
import java.io.FileNotFoundException
import java.io.IOException

/**
 * Storage Access Framework [VfsRoot] backed by a persisted tree URI.
 *
 * Uses [DocumentsContract.queryChildDocuments] for fast single-IPC directory
 * scans and API 21+ [Os.pread]/[Os.pwrite] over [ParcelFileDescriptor] for
 * thread-safe positional reads and writes without holding seek state.
 */
class SafVfsRoot(
    context: Context,
    private val treeUri: Uri,
    override val isReadOnly: Boolean = false,
    private val strictWindowsNames: Boolean = false
) : VfsRoot {
    private val appContext: Context = context.applicationContext
    private val resolver: ContentResolver = appContext.contentResolver
    private val rootDoc: DocumentFile = DocumentFile.fromTreeUri(appContext, treeUri)
        ?: throw IOException("Cannot open SAF tree URI: $treeUri")

    private data class SafNode(
        val entry: VfsEntry,
        val documentId: String,
        val uri: Uri
    )

    private val cache = SnapshotCache<SafNode>(ttlMs = 2000L)
    private val projection = arrayOf(
        DocumentsContract.Document.COLUMN_DOCUMENT_ID,
        DocumentsContract.Document.COLUMN_DISPLAY_NAME,
        DocumentsContract.Document.COLUMN_MIME_TYPE,
        DocumentsContract.Document.COLUMN_SIZE,
        DocumentsContract.Document.COLUMN_LAST_MODIFIED
    )

    override val displayPath: String
        get() = "SAF: ${rootDoc.name ?: treeUri.lastPathSegment ?: treeUri.toString()}"

    private fun rootDocId(): String = DocumentsContract.getTreeDocumentId(treeUri)

    private fun rootNode(): SafNode {
        val rootId = rootDocId()
        return SafNode(
            entry = VfsEntry("", "", true, 0L, rootDoc.lastModified().coerceAtLeast(0L)),
            documentId = rootId,
            uri = DocumentsContract.buildDocumentUriUsingTree(treeUri, rootId)
        )
    }

    private fun invalidateCache(relDir: String? = null) {
        cache.invalidate(relDir)
    }

    private fun queryChildren(parentDocId: String, relDir: String): List<SafNode> =
        queryChildrenOrNull(parentDocId, relDir) ?: emptyList()

    private fun fetchChildrenUncached(parentDocId: String, relDir: String): List<SafNode>? {
        val childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(treeUri, parentDocId)
        val fetched = queryWithFallback(
            primary = {
                resolver.query(childrenUri, projection, null, null, null)?.use { c ->
                    readCursorNodes(c, relDir)
                }
            },
            fallback = {
                // Retry with null projection so providers expose default columns without TreeDocumentFile swallowing query errors.
                resolver.query(childrenUri, null, null, null, null)?.use { c ->
                    readCursorNodes(c, relDir)
                }
            }
        ) ?: return null
        return fetched.sortedBy { it.entry.name }
    }

    private fun queryChildrenOrNull(parentDocId: String, relDir: String): List<SafNode>? {
        val (cached, gen) = cache.getDir(relDir)
        if (cached != null) return cached
        val sorted = fetchChildrenUncached(parentDocId, relDir) ?: return null
        cache.putDirIfCurrent(relDir, gen, sorted)
        return sorted
    }

    private fun readCursorNodes(c: Cursor, relDir: String): List<SafNode> {
        val idIdx = c.getColumnIndex(DocumentsContract.Document.COLUMN_DOCUMENT_ID)
        if (idIdx < 0) throw IOException("SAF cursor missing COLUMN_DOCUMENT_ID")
        val nameIdx = c.getColumnIndex(DocumentsContract.Document.COLUMN_DISPLAY_NAME)
        val mimeIdx = c.getColumnIndex(DocumentsContract.Document.COLUMN_MIME_TYPE)
        val sizeIdx = c.getColumnIndex(DocumentsContract.Document.COLUMN_SIZE)
        val modIdx = c.getColumnIndex(DocumentsContract.Document.COLUMN_LAST_MODIFIED)
        val out = ArrayList<SafNode>()
        while (c.moveToNext()) {
            val docId = if (!c.isNull(idIdx)) c.getString(idIdx) else null
            if (docId.isNullOrEmpty()) throw IOException("SAF cursor row missing document ID")
            val uri = DocumentsContract.buildDocumentUriUsingTree(treeUri, docId)
            val rawName = if (nameIdx >= 0 && !c.isNull(nameIdx)) c.getString(nameIdx) else null
            val name = if (!rawName.isNullOrEmpty()) {
                rawName
            } else {
                DocumentFile.fromSingleUri(appContext, uri)?.name
                    ?: docId.substringAfterLast('/').substringAfterLast(':')
            }
            if (name.isEmpty()) throw IOException("SAF cursor row missing display name for $docId")
            val mime = if (mimeIdx >= 0 && !c.isNull(mimeIdx)) c.getString(mimeIdx) else ""
            val isDir = mime == DocumentsContract.Document.MIME_TYPE_DIR
            val size = if (isDir || sizeIdx < 0 || c.isNull(sizeIdx)) 0L else c.getLong(sizeIdx)
            val mod = if (modIdx < 0 || c.isNull(modIdx)) 0L else c.getLong(modIdx)
            val childRel = if (relDir.isEmpty()) name else "$relDir/$name"
            out.add(
                SafNode(
                    entry = VfsEntry(name, childRel, isDir, size.coerceAtLeast(0L), mod.coerceAtLeast(0L)),
                    documentId = docId,
                    uri = uri
                )
            )
        }
        return out
    }

    /** One document by its ID, without listing its folder. A fresh listing or the last answer saves the query. */
    private fun queryDocument(documentId: String, relPath: String): SafNode? {
        val relDir = relPath.substringBeforeLast('/', "")
        val (cached, gen) = cache.findCachedItem(relDir) { it.entry.relativePath == relPath }
        if (cached != null) return cached
        val uri = DocumentsContract.buildDocumentUriUsingTree(treeUri, documentId)
        val node = try {
            resolver.query(uri, projection, null, null, null)?.use { c ->
                readCursorNodes(c, relDir).firstOrNull()
            }
        } catch (_: Exception) {
            null // the provider throws for a document that is not there
        }
        if (node != null) {
            cache.putLastSingleIfCurrent(gen, node)
        }
        return node
    }

    private fun resolveNode(relPath: String): SafNode? {
        val norm = PathGuard.normalizeRelative(relPath, strictWindowsNames)
        if (norm.isEmpty()) return rootNode()
        return findDocument(
            treeUri.authority, rootDocId(), norm,
            byId = { queryDocument(it, norm) },
            byListing = { findByListing(norm) }
        )
    }

    private fun findByListing(norm: String): SafNode? {
        if (norm.isEmpty()) return rootNode()
        val segments = norm.split('/')
        var currentId = rootDocId()
        var currentRel = ""
        var currentNode: SafNode? = null
        for (i in segments.indices) {
            val seg = segments[i]
            val children = queryChildren(currentId, currentRel)
            val match = children.firstOrNull { it.entry.name == seg }
                ?: children.firstOrNull { it.entry.name.equals(seg, ignoreCase = true) }
                ?: return null
            if (i < segments.lastIndex && !match.entry.isDirectory) {
                return null
            }
            currentNode = match
            currentId = match.documentId
            currentRel = match.entry.relativePath
        }
        return currentNode
    }

    private fun findByListingOrThrow(norm: String): SafNode? {
        if (norm.isEmpty()) return rootNode()
        val segments = norm.split('/')
        var currentId = rootDocId()
        var currentRel = ""
        var currentNode: SafNode? = null
        for (i in segments.indices) {
            val seg = segments[i]
            val children = queryChildrenOrNull(currentId, currentRel)
                ?: throw IOException("Failed to list SAF directory: $currentRel")
            val match = children.firstOrNull { it.entry.name == seg }
                ?: children.firstOrNull { it.entry.name.equals(seg, ignoreCase = true) }
                ?: return null
            if (i < segments.lastIndex && !match.entry.isDirectory) {
                return null
            }
            currentNode = match
            currentId = match.documentId
            currentRel = match.entry.relativePath
        }
        return currentNode
    }

    override fun stat(relPath: String): VfsEntry? = resolveNode(relPath)?.entry

    override fun statForMutation(relPath: String): VfsEntry? {
        val norm = PathGuard.normalizeRelative(relPath, strictWindowsNames)
        return findByListing(norm)?.entry
    }

    override fun list(relDir: String): List<VfsEntry> {
        val norm = PathGuard.normalizeRelative(relDir, strictWindowsNames)
        val node = resolveNode(norm) ?: return emptyList()
        if (!node.entry.isDirectory) return emptyList()
        return queryChildren(node.documentId, norm).mapNotNull { child ->
            if (strictWindowsNames) {
                try {
                    PathGuard.validateWindowsComponent(child.entry.name)
                } catch (_: VfsPathException) {
                    return@mapNotNull null
                }
            }
            child.entry
        }
    }

    override fun openRead(relPath: String): VfsRandomAccess {
        val node = resolveNode(relPath) ?: throw FileNotFoundException("File not found: $relPath")
        if (node.entry.isDirectory) throw IOException("Cannot open directory for read: $relPath")
        return SafRandomAccess(resolver, node.uri, writable = false, reportedSize = node.entry.size)
    }

    override fun openWrite(
        relPath: String,
        create: Boolean,
        truncate: Boolean,
        createOnly: Boolean
    ): VfsRandomAccess {
        if (isReadOnly) throw VfsPathException("STATUS_MEDIA_WRITE_PROTECTED", "Share is read-only")
        val norm = PathGuard.normalizeRelative(relPath, strictWindowsNames)
        if (norm.isEmpty()) throw IOException("Cannot open share root as file")
        val targetUri: Uri
        if (createOnly) {
            val parentRel = norm.substringBeforeLast('/', "")
            val leafName = norm.substringAfterLast('/')
            val parentNode = findByListingOrThrow(parentRel)
                ?: throw VfsPathException("STATUS_OBJECT_PATH_NOT_FOUND", "Parent directory missing: $parentRel")
            if (!parentNode.entry.isDirectory) {
                throw VfsPathException("STATUS_NOT_A_DIRECTORY", "Parent is not a directory: $parentRel")
            }
            invalidateCache(parentRel)
            val children = fetchChildrenUncached(parentNode.documentId, parentRel)
                ?: throw IOException("Failed to verify directory before create: $parentRel")
            if (children.any { it.entry.name == leafName || it.entry.name.equals(leafName, ignoreCase = true) } ||
                resolveNode(norm) != null
            ) {
                throw VfsPathException("STATUS_OBJECT_NAME_COLLISION", "File already exists: $relPath")
            }
            targetUri = DocumentsContract.createDocument(
                resolver,
                parentNode.uri,
                "application/octet-stream",
                leafName
            ) ?: throw IOException("Failed to create SAF document: $relPath")
            invalidateCache(parentRel)
        } else {
            val existing = resolveNode(norm)
            if (existing != null) {
                if (existing.entry.isDirectory) {
                    throw VfsPathException("STATUS_FILE_IS_A_DIRECTORY", "Target is a directory: $relPath")
                }
                targetUri = existing.uri
                if (truncate) {
                    invalidateCache(norm.substringBeforeLast('/', ""))
                }
            } else {
                if (!create) throw VfsPathException("STATUS_OBJECT_NAME_NOT_FOUND", "File not found: $relPath")
                val parentRel = norm.substringBeforeLast('/', "")
                val leafName = norm.substringAfterLast('/')
                val parentNode = resolveNode(parentRel)
                    ?: throw VfsPathException("STATUS_OBJECT_PATH_NOT_FOUND", "Parent directory missing: $parentRel")
                if (!parentNode.entry.isDirectory) {
                    throw VfsPathException("STATUS_NOT_A_DIRECTORY", "Parent is not a directory: $parentRel")
                }
                targetUri = DocumentsContract.createDocument(
                    resolver,
                    parentNode.uri,
                    "application/octet-stream",
                    leafName
                ) ?: throw IOException("Failed to create SAF document: $relPath")
                invalidateCache(parentRel)
            }
        }
        val shouldTruncate = truncate && !createOnly
        val mode = if (shouldTruncate) "rwt" else "rw"
        return try {
            SafRandomAccess(resolver, targetUri, writable = true, openMode = mode)
        } catch (e: Exception) {
            if (shouldTruncate) {
                SafRandomAccess(resolver, targetUri, writable = true, openMode = "rw").also {
                    it.setLength(0L)
                }
            } else {
                throw e
            }
        }
    }

    override fun mkdir(relPath: String): Boolean {
        if (isReadOnly) throw VfsPathException("STATUS_MEDIA_WRITE_PROTECTED", "Share is read-only")
        val norm = PathGuard.normalizeRelative(relPath, strictWindowsNames)
        if (norm.isEmpty()) return false
        val parentRel = norm.substringBeforeLast('/', "")
        val leafName = norm.substringAfterLast('/')
        val parentNode = try {
            findByListingOrThrow(parentRel)
        } catch (_: IOException) {
            return false
        } ?: return false
        if (!parentNode.entry.isDirectory) return false
        invalidateCache(parentRel)
        val children = fetchChildrenUncached(parentNode.documentId, parentRel) ?: return false
        if (children.any { it.entry.name == leafName || it.entry.name.equals(leafName, ignoreCase = true) } ||
            resolveNode(norm) != null
        ) {
            return false
        }
        val created = DocumentsContract.createDocument(
            resolver,
            parentNode.uri,
            DocumentsContract.Document.MIME_TYPE_DIR,
            leafName
        )
        invalidateCache(parentRel)
        return created != null
    }

    override fun deleteFile(relPath: String): Boolean {
        if (isReadOnly) throw VfsPathException("STATUS_MEDIA_WRITE_PROTECTED", "Share is read-only")
        val norm = PathGuard.normalizeRelative(relPath, strictWindowsNames)
        val node = resolveNode(norm) ?: return false
        if (node.entry.isDirectory) return false
        val ok = try {
            DocumentsContract.deleteDocument(resolver, node.uri)
        } catch (_: Exception) {
            false
        }
        invalidateCache(norm.substringBeforeLast('/', ""))
        return ok
    }

    override fun deleteDirectory(relPath: String): Boolean {
        if (isReadOnly) throw VfsPathException("STATUS_MEDIA_WRITE_PROTECTED", "Share is read-only")
        val norm = PathGuard.normalizeRelative(relPath, strictWindowsNames)
        if (norm.isEmpty()) return false
        val node = resolveNode(norm) ?: return false
        if (!node.entry.isDirectory) return false
        invalidateCache(norm)
        val children = fetchChildrenUncached(node.documentId, norm) ?: return false
        if (children.isNotEmpty()) return false
        val ok = try {
            DocumentsContract.deleteDocument(resolver, node.uri)
        } catch (_: Exception) {
            false
        }
        invalidateCache(norm.substringBeforeLast('/', ""))
        invalidateCache(norm)
        return ok
    }

    override fun rename(
        oldRelPath: String,
        newRelPath: String,
        replaceIfExists: Boolean,
        canReplaceExisting: (VfsEntry) -> Boolean
    ): Boolean {
        if (isReadOnly) throw VfsPathException("STATUS_MEDIA_WRITE_PROTECTED", "Share is read-only")
        val oldNorm = PathGuard.normalizeRelative(oldRelPath, strictWindowsNames)
        val newNorm = PathGuard.normalizeRelative(newRelPath, strictWindowsNames)
        if (oldNorm.isEmpty() || newNorm.isEmpty()) return false
        // Listed, because the IDs are compared below: a lookup answers with the letter case it was asked for, and the
        // source under another spelling would pass for a second file and be deleted.
        val srcNode = findByListing(oldNorm) ?: return false
        if (oldNorm == newNorm) return true
        if (srcNode.entry.isDirectory && newNorm.startsWith("$oldNorm/")) return false
        val oldParent = oldNorm.substringBeforeLast('/', "")
        val newParent = newNorm.substringBeforeLast('/', "")
        val newName = newNorm.substringAfterLast('/')
        var srcParentNode: SafNode? = null
        var dstParentNode: SafNode? = null
        if (oldParent != newParent) {
            if (android.os.Build.VERSION.SDK_INT < android.os.Build.VERSION_CODES.N) {
                return false
            }
            srcParentNode = resolveNode(oldParent) ?: return false
            dstParentNode = resolveNode(newParent) ?: return false
            if (!dstParentNode.entry.isDirectory) return false
        }
        val existingDst = findByListing(newNorm)
        if (existingDst != null && existingDst.documentId != srcNode.documentId) {
            val allowed = canReplaceDestination(
                replaceIfExists = replaceIfExists,
                srcIsDir = srcNode.entry.isDirectory,
                dstIsDir = existingDst.entry.isDirectory
            ) {
                invalidateCache(newNorm)
                val children = fetchChildrenUncached(existingDst.documentId, newNorm)
                children != null && children.isEmpty()
            } && canReplaceExisting(existingDst.entry)
            if (!allowed) return false
            try {
                DocumentsContract.deleteDocument(resolver, existingDst.uri)
            } catch (_: Exception) {
                return false
            }
        }
        val renamedUri = try {
            if (oldParent == newParent) {
                DocumentsContract.renameDocument(resolver, srcNode.uri, newName)
            } else {
                val moved = if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.N) {
                    DocumentsContract.moveDocument(resolver, srcNode.uri, srcParentNode!!.uri, dstParentNode!!.uri)
                } else {
                    null
                }
                if (moved != null && newName != oldNorm.substringAfterLast('/')) {
                    DocumentsContract.renameDocument(resolver, moved, newName)
                } else {
                    moved
                }
            }
        } catch (_: Exception) {
            null
        }
        invalidateCache()
        return renamedUri != null
    }

    internal class SnapshotCache<T>(
        private val ttlMs: Long = 2000L,
        private val clockMs: () -> Long = System::currentTimeMillis
    ) {
        private data class Entry<T>(val timestampMs: Long, val value: T)

        private val lock = Any()
        private val dirEntries = HashMap<String, Entry<List<T>>>()
        private var lastSingle: Entry<T>? = null
        private var generation: Long = 0L

        fun getDir(relDir: String): Pair<List<T>?, Long> = synchronized(lock) {
            val now = clockMs()
            val cached = dirEntries[relDir]
            if (cached != null && now - cached.timestampMs < ttlMs) {
                cached.value to generation
            } else {
                null to generation
            }
        }

        fun putDirIfCurrent(relDir: String, expectedGen: Long, entries: List<T>): Boolean = synchronized(lock) {
            if (generation != expectedGen) return false
            // Counted from here: a large folder can take longer to list than the cache lasts.
            dirEntries[relDir] = Entry(clockMs(), entries)
            true
        }

        fun findCachedItem(relDir: String, match: (T) -> Boolean): Pair<T?, Long> = synchronized(lock) {
            val now = clockMs()
            val dir = dirEntries[relDir]
            if (dir != null && now - dir.timestampMs < ttlMs) {
                dir.value.firstOrNull(match)?.let { return it to generation }
            }
            val single = lastSingle
            if (single != null && now - single.timestampMs < ttlMs && match(single.value)) {
                return single.value to generation
            }
            null to generation
        }

        fun putLastSingleIfCurrent(expectedGen: Long, item: T): Boolean = synchronized(lock) {
            if (generation != expectedGen) return false
            lastSingle = Entry(clockMs(), item)
            true
        }

        fun invalidate(relDir: String? = null) {
            synchronized(lock) {
                generation++
                lastSingle = null
                if (relDir == null) {
                    dirEntries.clear()
                } else {
                    dirEntries.remove(relDir)
                }
            }
        }
    }

    companion object {
        /**
         * Finds the document at [relPath] below [rootId]. Android's own storage (internal, card, USB drive) names
         * documents by their path, so [byId] finds one whatever the size of its folder. IDs from other providers
         * don't show the path, so there each folder on the way is listed.
         */
        internal fun <T> findDocument(
            authority: String?,
            rootId: String,
            relPath: String,
            byId: (String) -> T?,
            byListing: () -> T?
        ): T? {
            if (authority != "com.android.externalstorage.documents") return byListing()
            val colon = rootId.indexOf(':')
            if (colon <= 0) return byListing()
            val volumePrefix = rootId.substring(0, colon + 1)
            val rootSubPath = rootId.substring(colon + 1).trim('/')
            val fullSubPath = if (rootSubPath.isEmpty()) relPath else "$rootSubPath/$relPath"
            // Other apps' folders, which Android leaves out of its listings, stay out of reach whether the
            // whole drive or Android/ itself was shared.
            if (fullSubPath.equals("Android", ignoreCase = true) ||
                fullSubPath.startsWith("Android/", ignoreCase = true)
            ) {
                return byListing()
            }
            return byId("$volumePrefix$fullSubPath")
        }

        internal fun <T> queryWithFallback(
            primary: () -> List<T>?,
            fallback: () -> List<T>?
        ): List<T>? {
            try {
                val res = primary()
                if (res != null) return res
            } catch (_: Exception) {
            }
            return try {
                fallback()
            } catch (_: Exception) {
                null
            }
        }

        internal fun canReplaceDestination(
            replaceIfExists: Boolean,
            srcIsDir: Boolean,
            dstIsDir: Boolean,
            dstConfirmedEmpty: () -> Boolean
        ): Boolean {
            if (!replaceIfExists || srcIsDir != dstIsDir) return false
            return !dstIsDir || dstConfirmedEmpty()
        }
    }

    override fun statFs(): VfsFsStats {
        // Attempt statvfs on the root PFD when available; otherwise fall back to safe defaults.
        return try {
            resolver.openFileDescriptor(
                DocumentsContract.buildDocumentUriUsingTree(treeUri, rootDocId()),
                "r"
            )?.use { pfd ->
                val st = Os.fstatvfs(pfd.fileDescriptor)
                val total = st.f_blocks * st.f_frsize
                val free = st.f_bavail * st.f_frsize
                VfsFsStats(total, free)
            } ?: VfsFsStats(0L, 0L)
        } catch (_: Exception) {
            try {
                val sf = StatFs("/storage/emulated/0")
                VfsFsStats(sf.totalBytes, sf.availableBytes)
            } catch (_: Exception) {
                VfsFsStats(64L * 1024 * 1024 * 1024, 16L * 1024 * 1024 * 1024)
            }
        }
    }
}

/**
 * Positional random-access wrapper over an Android SAF [ParcelFileDescriptor].
 */
class SafRandomAccess(
    resolver: ContentResolver,
    uri: Uri,
    private val writable: Boolean,
    openMode: String = if (writable) "rw" else "r",
    private val reportedSize: Long = -1L
) : VfsRandomAccess {
    private val pfd: ParcelFileDescriptor = resolver.openFileDescriptor(uri, openMode)
        ?: throw IOException("Cannot open SAF file descriptor for $uri")

    override fun size(): Long {
        val statSize = pfd.statSize
        if (statSize >= 0L) return statSize
        return try {
            Os.fstat(pfd.fileDescriptor).st_size
        } catch (_: Exception) {
            if (reportedSize >= 0L) reportedSize else 0L
        }
    }

    override fun readAt(offset: Long, buffer: ByteArray, bufferOffset: Int, length: Int): Int {
        if (offset < 0 || length < 0 || bufferOffset < 0 || bufferOffset + length > buffer.size) {
            throw IndexOutOfBoundsException("Invalid read bounds")
        }
        if (length == 0) return 0
        var total = 0
        while (total < length) {
            val n = try {
                Os.pread(pfd.fileDescriptor, buffer, bufferOffset + total, length - total, offset + total)
            } catch (e: ErrnoException) {
                throw IOException("pread failed: ${e.message}", e)
            }
            if (n <= 0) break
            total += n
        }
        return total
    }

    override fun writeAt(offset: Long, data: ByteArray, dataOffset: Int, length: Int): Int {
        if (!writable) throw IOException("File is opened read-only")
        if (offset < 0 || length < 0 || dataOffset < 0 || dataOffset + length > data.size) {
            throw IndexOutOfBoundsException("Invalid write bounds")
        }
        if (length == 0) return 0
        var total = 0
        while (total < length) {
            val n = try {
                Os.pwrite(pfd.fileDescriptor, data, dataOffset + total, length - total, offset + total)
            } catch (e: ErrnoException) {
                throw IOException("pwrite failed: ${e.message}", e)
            }
            if (n <= 0) break
            total += n
        }
        return total
    }

    override fun setLength(newSize: Long) {
        if (!writable) throw IOException("File is opened read-only")
        try {
            Os.ftruncate(pfd.fileDescriptor, newSize)
        } catch (e: ErrnoException) {
            throw IOException("ftruncate failed: ${e.message}", e)
        }
    }

    override fun flush() {
        if (writable) {
            try {
                Os.fsync(pfd.fileDescriptor)
            } catch (_: Exception) {
                // Some virtual SAF providers do not support fsync; ignore cleanly.
            }
        }
    }

    override fun close() {
        pfd.close()
    }
}
