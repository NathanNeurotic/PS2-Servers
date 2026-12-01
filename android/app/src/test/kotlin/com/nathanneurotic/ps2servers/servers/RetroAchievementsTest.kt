package com.nathanneurotic.ps2servers.servers

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayOutputStream
import java.io.File
import java.net.HttpURLConnection
import java.net.Socket
import java.net.URL
import java.util.Collections

/**
 * The relay tests run everywhere. The engine tests start the real achievement
 * engine, built for this machine (PS2SERVERS_RA_HOST_ENGINE; CI builds it),
 * and never contact RetroAchievements: its HTTPS calls are answered here.
 */
class RetroAchievementsTest {
    @Rule
    @JvmField
    val tmp = TemporaryFolder()

    private val seen = Collections.synchronizedList(ArrayList<RaHttpRelay.Request>())

    private fun relay(status: Int = 200, body: String = "hello") = RaHttpRelay { request ->
        seen.add(request)
        RaHttpRelay.Response(status, body.toByteArray())
    }

    /** One request in the wire format of cpp/http_relay.c; returns the raw reply. */
    private fun ask(relay: RaHttpRelay, token: String, url: String, post: String? = null): String {
        Socket("127.0.0.1", relay.port).use { socket ->
            socket.soTimeout = 5000
            val out = socket.getOutputStream()
            out.write("$token\n$url\nagent/1\n${if (post != null) "text/plain" else ""}\n${post?.length ?: -1}\n".toByteArray())
            if (post != null) out.write(post.toByteArray())
            out.flush()
            val reply = ByteArrayOutputStream()
            socket.getInputStream().copyTo(reply)
            return reply.toString("UTF-8")
        }
    }

    @Test
    fun relayServesOnlyTheTokenHolderAndOnlyHttps() {
        val relay = relay()
        relay.start()
        try {
            assertEquals("200 5\nhello", ask(relay, relay.token, "https://example.invalid/a?b=c"))
            assertEquals("200 5\nhello", ask(relay, relay.token, "https://example.invalid/post", "r=login2&u=me"))
            assertEquals("-1 0\n", ask(relay, "0".repeat(relay.token.length), "https://example.invalid/"))
            assertEquals("-1 0\n", ask(relay, relay.token, "http://example.invalid/"))
            assertEquals("-1 0\n", ask(relay, relay.token, "file:///etc/hosts"))
            assertEquals(2, seen.size)
            assertNull(seen[0].post)
            assertEquals("agent/1", seen[0].userAgent)
            assertEquals("r=login2&u=me", String(seen[1].post!!))
            assertEquals("text/plain", seen[1].contentType)
        } finally {
            relay.stop()
        }
    }

    @Test
    fun relayReportsAFailedCallInsteadOfHanging() {
        val relay = RaHttpRelay { throw java.io.IOException("no network") }
        relay.start()
        try {
            assertEquals("-1 0\n", ask(relay, relay.token, "https://example.invalid/"))
        } finally {
            relay.stop()
        }
    }

    private fun hostEngine(): File? =
        System.getProperty("ps2servers.ra.engine").orEmpty().takeIf { it.isNotEmpty() }?.let(::File)

    private fun pid(): Int = File("/proc/self").canonicalFile.name.toInt()

    private fun freeUdpPort(): Int = java.net.DatagramSocket(0).use { it.localPort }

    @Test
    fun engineStartsServesItsAccountPageSignsInThroughTheRelayAndStops() {
        val binary = hostEngine()
        assumeTrue(binary != null && binary.canExecute() && File("/proc/self").exists())
        val log = Collections.synchronizedList(ArrayList<String>())
        val refusal = "{\"Success\":false,\"Status\":401,\"Code\":\"invalid_credentials\"," +
            "\"Error\":\"Invalid User/Password combination. Please try again\"}"
        val profile = tmp.newFolder("profile")
        val engine = RetroAchievementsEngine(
            binary = binary!!, profileDir = profile, parentPid = pid(), consolePort = freeUdpPort(),
            relay = relay(401, refusal), log = { log.add(it) })
        engine.start()
        try {
            assertTrue(engine.isRunning)
            val base = engine.accountUrl
            assertNotNull(base)
            var page = 0
            for (attempt in 0 until 50) { // the engine opens its page a moment after it starts
                page = runCatching { (URL(base).openConnection() as HttpURLConnection).responseCode }.getOrDefault(0)
                if (page == 200) break
                Thread.sleep(100)
            }
            assertEquals(200, page)

            val login = URL(base + "login").openConnection() as HttpURLConnection
            login.requestMethod = "POST"
            login.doOutput = true
            login.setRequestProperty("Content-Type", "application/x-www-form-urlencoded")
            login.outputStream.use { it.write("user=tester&password=not-a-real-password".toByteArray()) }
            val answer = (if (login.responseCode < 400) login.inputStream else login.errorStream).readBytes().toString(Charsets.UTF_8)
            assertTrue(answer, answer.contains("\"ok\":false"))

            val call = seen.first { it.post != null }
            assertTrue(call.url, call.url.startsWith("https://retroachievements.org/"))
            assertTrue(String(call.post!!).contains("u=tester"))
            // The sign-in was refused, so nothing may have been saved.
            assertFalse(profile.walkTopDown().any { it.isFile && it.readText().contains("not-a-real-password") })
        } finally {
            engine.stop()
        }
        assertFalse(engine.isRunning)
        assertNull(engine.accountUrl)
        assertTrue(log.toString(), log.any { it.contains("on this device only") })
    }

    @Test
    fun anEngineThatEndsByItselfSaysSo() {
        val binary = hostEngine()
        assumeTrue(binary != null && binary.canExecute() && File("/proc/self").exists())
        // The console port is already taken, so the engine gives up on its own.
        java.net.DatagramSocket(0).use { taken ->
            val ended = java.util.concurrent.CountDownLatch(1)
            val engine = RetroAchievementsEngine(
                binary = binary!!, profileDir = tmp.newFolder("ends"), parentPid = pid(),
                consolePort = taken.localPort, relay = relay(), onExit = { ended.countDown() })
            engine.start()
            try {
                assertTrue("the engine should end by itself",
                    ended.await(20, java.util.concurrent.TimeUnit.SECONDS))
                assertFalse(engine.isRunning)
                assertNull(engine.accountUrl)
            } finally {
                engine.stop()
            }
        }
    }

    @Test
    fun aMissingEngineIsAPlainError() {
        val engine = RetroAchievementsEngine(
            binary = File(tmp.root, "absent"), profileDir = tmp.newFolder("p"), parentPid = 1)
        try {
            engine.start()
            org.junit.Assert.fail("expected a refusal")
        } catch (e: java.io.IOException) {
            assertTrue(e.message!!.contains("missing"))
        }
        assertFalse(engine.isRunning)
    }
}
