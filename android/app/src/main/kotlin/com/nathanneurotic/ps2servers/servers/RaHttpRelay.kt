package com.nathanneurotic.ps2servers.servers

import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URL
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit

/**
 * Makes the achievement engine's HTTPS calls for it (see cpp/http_relay.c for
 * the wire format). The engine is a separate native program with no TLS of
 * its own; the app has the platform's TLS and certificate store.
 *
 * It listens on loopback only, serves only a caller that knows this run's
 * random token, and only fetches https:// addresses.
 */
class RaHttpRelay(private val fetch: (Request) -> Response = ::httpsFetch) {
    class Request(val url: String, val userAgent: String, val contentType: String, val post: ByteArray?)
    class Response(val status: Int, val body: ByteArray)

    val token: String = ByteArray(24).also { SecureRandom().nextBytes(it) }
        .joinToString("") { "%02x".format(it) }

    @Volatile
    var port: Int = 0
        private set

    private var server: ServerSocket? = null
    private var pool: ThreadPoolExecutor? = null

    /** One accepted connection, so a queued one can still be closed on stop. */
    private inner class Job(val client: Socket) : Runnable {
        override fun run() = serve(client)
    }

    @Synchronized
    fun start() {
        if (server != null) return
        val socket = ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"))
        // A few workers and a short queue; a caller past that is refused (closed).
        val workers = ThreadPoolExecutor(MAX_WORKERS, MAX_WORKERS, 0L, TimeUnit.MILLISECONDS,
            ArrayBlockingQueue<Runnable>(MAX_QUEUED)) { r ->
            Thread(r, "ps2servers-ra-http").apply { isDaemon = true }
        }
        server = socket
        pool = workers
        port = socket.localPort
        Thread({
            while (true) {
                val client = try {
                    socket.accept()
                } catch (_: Exception) {
                    break
                }
                try {
                    workers.execute(Job(client))
                } catch (_: Exception) {
                    runCatching { client.close() }
                }
            }
        }, "ps2servers-ra-http-accept").apply { isDaemon = true }.start()
    }

    @Synchronized
    fun stop() {
        runCatching { server?.close() }
        pool?.shutdownNow()?.forEach { (it as? Job)?.let { job -> runCatching { job.client.close() } } }
        server = null
        pool = null
    }

    private fun serve(client: Socket) {
        client.use { socket ->
            try {
                socket.soTimeout = 15_000
                val input = socket.getInputStream()
                val given = readLine(input, 128)
                val url = readLine(input, MAX_URL)
                val userAgent = readLine(input, 512)
                val contentType = readLine(input, 256)
                val postLength = readLine(input, 16).toInt()
                val ok = MessageDigest.isEqual(given.toByteArray(Charsets.US_ASCII), token.toByteArray(Charsets.US_ASCII))
                if (!ok || !url.startsWith("https://") || postLength < -1 || postLength > MAX_POST) {
                    reply(socket, Response(-1, ByteArray(0)))
                    return
                }
                val post = if (postLength < 0) null else ByteArray(postLength).also { readFully(input, it) }
                val answer = try {
                    fetch(Request(url, userAgent, contentType, post))
                } catch (_: Exception) {
                    Response(-1, ByteArray(0))
                }
                reply(socket, answer)
            } catch (_: Exception) {
                // A broken request gets no answer; the engine treats that as a failed call.
            }
        }
    }

    private fun reply(socket: Socket, response: Response) {
        val out = socket.getOutputStream()
        out.write("${response.status} ${response.body.size}\n".toByteArray(Charsets.US_ASCII))
        out.write(response.body)
        out.flush()
    }

    private fun readLine(input: InputStream, limit: Int): String {
        val line = ByteArrayOutputStream(64)
        while (true) {
            val b = input.read()
            if (b < 0) throw java.io.EOFException()
            if (b == '\n'.code) return line.toString("UTF-8")
            if (line.size() >= limit) throw java.io.IOException("line too long")
            line.write(b)
        }
    }

    private fun readFully(input: InputStream, into: ByteArray) {
        var done = 0
        while (done < into.size) {
            val got = input.read(into, done, into.size - done)
            if (got < 0) throw java.io.EOFException()
            done += got
        }
    }

    companion object {
        private const val MAX_WORKERS = 4
        private const val MAX_QUEUED = 16
        private const val MAX_URL = 8192
        private const val MAX_POST = 4 * 1024 * 1024
        private const val MAX_BODY = 64 * 1024 * 1024

        /** One HTTPS request with the platform's TLS, like the desktop's libcurl call. */
        fun httpsFetch(request: Request): Response {
            val connection = URL(request.url).openConnection() as HttpURLConnection
            try {
                connection.connectTimeout = 15_000
                connection.readTimeout = 30_000
                connection.instanceFollowRedirects = true
                connection.setRequestProperty("User-Agent", request.userAgent)
                if (request.post != null) {
                    connection.requestMethod = "POST"
                    connection.doOutput = true
                    if (request.contentType.isNotEmpty()) {
                        connection.setRequestProperty("Content-Type", request.contentType)
                    }
                    connection.setFixedLengthStreamingMode(request.post.size)
                    connection.outputStream.use { it.write(request.post) }
                }
                val status = connection.responseCode
                val stream = (if (status >= 400) connection.errorStream else connection.inputStream)
                    ?: return Response(status, ByteArray(0))
                val body = ByteArrayOutputStream()
                stream.use { source ->
                    val buffer = ByteArray(16384)
                    while (true) {
                        val got = source.read(buffer)
                        if (got < 0) break
                        if (body.size() + got > MAX_BODY) return Response(-1, ByteArray(0))
                        body.write(buffer, 0, got)
                    }
                }
                return Response(status, body.toByteArray())
            } finally {
                connection.disconnect()
            }
        }
    }
}
