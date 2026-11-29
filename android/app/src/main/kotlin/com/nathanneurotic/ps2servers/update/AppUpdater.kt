package com.nathanneurotic.ps2servers.update

import com.nathanneurotic.ps2servers.config.MinimalJson
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/**
 * Finds, downloads and checks the latest stable APK. Installing it is the
 * system package installer's job (MainActivity hands it the verified file),
 * which also enforces that the new APK carries the same signing key.
 */
object AppUpdater {
    const val LATEST_API = "https://api.github.com/repos/NathanNeurotic/PS2-Servers/releases/latest"
    const val RELEASES_PAGE = "https://github.com/NathanNeurotic/PS2-Servers/releases"
    const val APK_ASSET = "PS2Servers-android.apk"
    const val SHA_ASSET = "$APK_ASSET.sha256.txt"

    class UpdateException(message: String) : Exception(message)

    data class Release(val tag: String, val page: String, val apkUrl: String?, val shaUrl: String?)

    /** "v0.9.8" -> [0, 9, 8]; null when it is not a plain dotted number. */
    fun parseVersion(text: String?): List<Int>? {
        val match = Regex("""v?(\d+(?:\.\d+)*)""").matchEntire(text?.trim().orEmpty()) ?: return null
        return match.groupValues[1].split(".").map { it.toIntOrNull() ?: return null }
    }

    /**
     * True when stable [latest] is newer than the installed [current]. The
     * installed versionName may carry a qualifier ("0.9.8-rc1"); a test build
     * is older than the stable release of the same number.
     */
    fun isNewer(latest: String?, current: String?): Boolean {
        val new = parseVersion(latest) ?: return false
        val match = Regex("""v?(\d+(?:\.\d+)*)(.*)""").matchEntire(current?.trim().orEmpty()) ?: return false
        val old = match.groupValues[1].split(".").map { it.toIntOrNull() ?: return false }
        for (i in 0 until maxOf(new.size, old.size)) {
            val a = new.getOrElse(i) { 0 }
            val b = old.getOrElse(i) { 0 }
            if (a != b) return a > b
        }
        return match.groupValues[2].isNotEmpty()
    }

    fun parseRelease(json: String): Release {
        val root = try {
            MinimalJson.parseObject(json)
        } catch (e: IllegalArgumentException) {
            throw UpdateException("GitHub sent an unexpected answer about the latest release.")
        }
        val tag = root["tag_name"] as? String
            ?: throw UpdateException("GitHub sent an unexpected answer about the latest release.")
        // /releases/latest never returns these; a stable app must never take one.
        if (root["prerelease"] == true || root["draft"] == true) {
            throw UpdateException("The latest release is marked as a pre-release; not updating.")
        }
        var apk: String? = null
        var sha: String? = null
        (root["assets"] as? List<*>)?.forEach { item ->
            val asset = item as? Map<*, *> ?: return@forEach
            val url = asset["browser_download_url"] as? String ?: return@forEach
            when (asset["name"]) {
                APK_ASSET -> apk = url
                SHA_ASSET -> sha = url
            }
        }
        return Release(tag, root["html_url"] as? String ?: RELEASES_PAGE, apk, sha)
    }

    /** The sha256 hex from a "<hash>  <name>" line (or a bare hash). */
    fun parseChecksum(text: String, assetName: String = APK_ASSET): String {
        for (line in text.lineSequence()) {
            val parts = line.trim().split(Regex("""\s+""")).filter { it.isNotEmpty() }
            if (parts.isEmpty()) continue
            val digest = parts[0].lowercase()
            if (!Regex("[0-9a-f]{64}").matches(digest)) continue
            if (parts.size == 1 || parts.last().trimStart('*') == assetName) return digest
        }
        throw UpdateException("The checksum file for $assetName has no usable SHA-256.")
    }

    fun fetchLatest(): Release = parseRelease(readText(LATEST_API, 1 shl 20))

    /**
     * Downloads the APK into [dest] and returns it only when its SHA-256
     * matches the published one; otherwise deletes it and throws.
     */
    fun download(release: Release, dest: File, progress: (Long, Long) -> Unit): File {
        val apkUrl = release.apkUrl
        val shaUrl = release.shaUrl
        if (apkUrl == null || shaUrl == null) {
            throw UpdateException("Release ${release.tag} has no $APK_ASSET download (or its checksum).")
        }
        val expected = parseChecksum(readText(shaUrl, 4096))
        dest.parentFile?.mkdirs()
        val digest = MessageDigest.getInstance("SHA-256")
        try {
            open(apkUrl).let { conn ->
                try {
                    val total = conn.contentLength.toLong()
                    conn.inputStream.use { input ->
                        dest.outputStream().use { out ->
                            val buf = ByteArray(64 * 1024)
                            var done = 0L
                            while (true) {
                                val n = input.read(buf)
                                if (n < 0) break
                                out.write(buf, 0, n)
                                digest.update(buf, 0, n)
                                done += n
                                progress(done, total)
                            }
                        }
                    }
                } finally {
                    conn.disconnect()
                }
            }
        } catch (e: IOException) {
            dest.delete()
            throw UpdateException("Download failed: ${e.message ?: e.javaClass.simpleName}")
        }
        val actual = digest.digest().joinToString("") { "%02x".format(it) }
        if (actual != expected) {
            dest.delete()
            throw UpdateException(
                "The download does not match its published SHA-256, so it was not installed.\n\n" +
                    "expected $expected\ngot      $actual"
            )
        }
        return dest
    }

    private fun open(url: String): HttpURLConnection {
        // HttpURLConnection follows https->https redirects (GitHub sends asset
        // downloads to its CDN), but never a downgrade to http.
        val conn = URL(url).openConnection() as HttpURLConnection
        conn.connectTimeout = 20_000
        conn.readTimeout = 60_000
        conn.instanceFollowRedirects = true
        conn.setRequestProperty("User-Agent", "PS2-Servers-Android-updater")
        conn.setRequestProperty("Accept", "application/vnd.github+json, application/octet-stream")
        val code = conn.responseCode
        if (code != HttpURLConnection.HTTP_OK) {
            conn.disconnect()
            throw IOException("HTTP $code from ${URL(url).host}")
        }
        return conn
    }

    private fun readText(url: String, limit: Int): String {
        try {
            val conn = open(url)
            try {
                return conn.inputStream.use { readLimited(it, limit) }
            } finally {
                conn.disconnect()
            }
        } catch (e: IOException) {
            throw UpdateException("Could not reach GitHub: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    private fun readLimited(input: InputStream, limit: Int): String {
        val out = java.io.ByteArrayOutputStream()
        val buf = ByteArray(8192)
        while (out.size() < limit) {
            val n = input.read(buf, 0, minOf(buf.size, limit - out.size()))
            if (n < 0) break
            out.write(buf, 0, n)
        }
        return out.toString("UTF-8")
    }
}
