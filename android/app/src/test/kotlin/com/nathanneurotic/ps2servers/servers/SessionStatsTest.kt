package com.nathanneurotic.ps2servers.servers

import com.nathanneurotic.ps2servers.vfs.FileVfsRoot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.net.HttpURLConnection
import java.net.URL

class SessionStatsTest {
    @Rule
    @JvmField
    val tmp = TemporaryFolder()

    private val lines = ArrayList<String>()
    private var now = 0L
    private fun stats(maxClients: Int = 64) = SessionStats(
        "http", maxClients = maxClients, idleSeconds = 60.0,
        clock = { now }, ticker = false, emit = { synchronized(lines) { lines.add(it) } })

    @Test
    fun lineMatchesTheDesktopContract() {
        val s = stats()
        s.record("192.168.1.50", SessionStats.Kind.CONNECTIONS)
        s.record("192.168.1.50", SessionStats.Kind.OPEN)
        s.record("192.168.1.50", SessionStats.Kind.READ, 3)
        now = 5_000_000_000L
        s.record("192.168.1.50", SessionStats.Kind.BYTES, 6144)
        assertEquals(
            listOf("SESSION http client=192.168.1.50 seconds=5 connections=1 list=0 open=1 " +
                "read=3 bytes=6144 write=0 close=0 errors=0 ended=stopped"),
            s.stop())
        assertEquals(1, lines.size)
        s.record("192.168.1.50", SessionStats.Kind.READ) // after stop: ignored
        assertEquals(0, s.active())
    }

    @Test
    fun idleConsolesAreSummarisedAndBusyOnesKept() {
        val s = stats()
        s.record("a", SessionStats.Kind.READ)
        now = 30_000_000_000L
        s.record("b", SessionStats.Kind.READ)
        now = 59_000_000_000L
        assertTrue(s.expire().isEmpty())
        assertTrue(s.touch("a"))
        assertFalse(s.touch("nobody"))
        now = 95_000_000_000L // b idle 65 s, a idle 36 s
        val done = s.expire()
        assertEquals(1, done.size)
        assertTrue(done[0].contains("client=b ") && done[0].endsWith("ended=idle"))
        assertEquals(1, s.active())
    }

    @Test
    fun theOldestConsoleMakesRoomForANewOne() {
        val s = stats(maxClients = 2)
        s.record("a", SessionStats.Kind.READ)
        now = 1
        s.record("b", SessionStats.Kind.READ)
        now = 2
        s.record("a", SessionStats.Kind.READ)
        now = 3
        s.record("c", SessionStats.Kind.READ)
        assertEquals(1, lines.size)
        assertTrue(lines[0].contains("client=b ") && lines[0].endsWith("ended=evicted"))
        assertEquals(2, s.active())
    }

    @Test
    fun httpServerCountsWhatItServed() {
        File(tmp.root, "DVD").mkdirs()
        File(tmp.root, "DVD/SLUS_200.01.Game.iso").writeBytes(ByteArray(4096) { it.toByte() })
        val s = SessionStats("http", ticker = false, emit = { synchronized(lines) { lines.add(it) } })
        val engine = HttpServerEngine(
            vfs = FileVfsRoot(tmp.root, isReadOnly = true), port = 0, bindIp = "127.0.0.1", sessionStats = s)
        engine.start()
        try {
            fun get(path: String, range: String? = null): Int {
                val c = URL("http://127.0.0.1:${engine.boundPort}$path").openConnection() as HttpURLConnection
                c.setRequestProperty("Connection", "close")
                if (range != null) c.setRequestProperty("Range", range)
                val code = c.responseCode
                (if (code < 400) c.inputStream else c.errorStream)?.use { it.readBytes() }
                return code
            }
            assertEquals(200, get("/games.csv"))
            assertEquals(206, get("/DVD/SLUS_200.01.Game.iso", "bytes=0-1023"))
            assertEquals(404, get("/DVD/missing.iso"))
        } finally {
            engine.stop()
        }
        val line = synchronized(lines) { lines.single() }
        assertTrue(line, line.startsWith("SESSION http client=127.0.0.1 "))
        for (part in listOf("connections=3", "list=1", "open=1", "read=1", "bytes=1024", "close=1", "errors=1")) {
            assertTrue("$part in $line", line.contains(" $part "))
        }
        assertTrue(line.endsWith("ended=stopped"))
    }
}
