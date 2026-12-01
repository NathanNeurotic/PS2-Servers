package com.nathanneurotic.ps2servers.servers

import java.io.File
import java.io.IOException
import java.net.InetAddress
import java.net.ServerSocket
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Runs the bundled xeRAbora/rcheevos achievement engine: the same native
 * program the desktop app starts (launcher/achievements.py), built for
 * Android, with the same arguments and environment.
 *
 * Sign-in is on the engine's own page, which only this device can open. The
 * sign-in token stays in [profileDir], inside the app's private storage.
 * xeRAbora console mode only; sounds, Caduceus, the OBS export and the LAN
 * viewer are desktop features.
 */
class RetroAchievementsEngine(
    private val binary: File,
    private val profileDir: File,
    private val parentPid: Int,
    private val testMode: Boolean = false,
    private val indexedReads: Boolean = false,
    private val consolePort: Int = DEFAULT_PORT,
    private val relay: RaHttpRelay = RaHttpRelay(),
    private val log: (String) -> Unit = {},
    private val onExit: () -> Unit = {} // the engine ended by itself, not through stop()
) : ServerEngine {
    override val key: String = "retroachievements"
    override val displayName: String = "RetroAchievements"

    private val running = AtomicBoolean(false)
    private var process: Process? = null

    @Volatile
    var accountPort: Int = 0
        private set

    val accountUrl: String?
        get() = if (isRunning && accountPort > 0) "http://127.0.0.1:$accountPort/" else null

    override val boundPort: Int
        get() = consolePort

    override val isRunning: Boolean
        get() = running.get()

    override fun start() {
        if (!running.compareAndSet(false, true)) return
        try {
            if (!binary.isFile) throw IOException("The achievement engine is missing from this build of the app.")
            if (!profileDir.isDirectory && !profileDir.mkdirs()) {
                throw IOException("Could not create the achievement profile folder.")
            }
            // The profile holds the sign-in token: owner only.
            profileDir.setReadable(false, false)
            profileDir.setWritable(false, false)
            profileDir.setExecutable(false, false)
            profileDir.setReadable(true, true)
            profileDir.setWritable(true, true)
            profileDir.setExecutable(true, true)

            accountPort = freeLoopbackPort()
            relay.start()
            val command = arrayListOf(
                binary.absolutePath, "--port", consolePort.toString(),
                "--ui-port", accountPort.toString(), "--no-sound")
            if (testMode) command.add("--test-mode")
            if (indexedReads) command.addAll(listOf("--watch-format", "ran2"))
            val builder = ProcessBuilder(command).redirectErrorStream(true).directory(profileDir)
            builder.environment().apply {
                put("PS2SERVERS_RA_PROFILE", profileDir.absolutePath)
                put("PS2SERVERS_RA_PARENT", parentPid.toString()) // it stops if the app goes away
                put("PS2SERVERS_RA_MODE", "xerabora")
                put("PS2SERVERS_RA_NO_BROWSER", "1")
                put("PS2SERVERS_RA_HTTP_RELAY", "${relay.port}:${relay.token}")
                put("HOME", profileDir.absolutePath)
            }
            val started = builder.start()
            process = started
            runCatching { started.outputStream.close() }
            Thread({ follow(started) }, "ps2servers-ra-log").apply { isDaemon = true }.start()
            log("RetroAchievements: xeRAbora console compatibility; softcore only.")
            log("Account, achievements and leaderboards: http://127.0.0.1:$accountPort/ (on this device only)")
        } catch (e: Exception) {
            stop()
            throw e
        }
    }

    private fun follow(started: Process) {
        try {
            started.inputStream.bufferedReader().useLines { lines ->
                for (line in lines) if (line.isNotBlank()) log("[RA] ${line.trimEnd()}")
            }
        } catch (_: Exception) {
        }
        val code = runCatching { started.waitFor() }.getOrDefault(-1)
        if (process === started && running.compareAndSet(true, false)) {
            relay.stop()
            log("RetroAchievements engine stopped on its own (exit code $code).")
            runCatching { onExit() }
        }
    }

    override fun stop() {
        running.set(false)
        val started = process
        process = null
        if (started != null) {
            // Android 7+: SIGTERM, and the engine retries queued unlocks for 2 s.
            // Android 5-6: SIGKILL, so no retry window (as the desktop on Windows).
            started.destroy()
            if (!exited(started, 5_000L)) {
                if (android.os.Build.VERSION.SDK_INT >= 26) started.destroyForcibly()
                exited(started, 2_000L)
            }
        }
        relay.stop()
    }

    private fun exited(started: Process, waitMs: Long): Boolean {
        val deadline = System.currentTimeMillis() + waitMs
        while (true) {
            try {
                started.exitValue()
                return true
            } catch (_: IllegalThreadStateException) {
            }
            if (System.currentTimeMillis() >= deadline) return false
            try {
                Thread.sleep(50L)
            } catch (_: InterruptedException) {
                Thread.currentThread().interrupt()
                return false
            }
        }
    }

    private fun freeLoopbackPort(): Int {
        val loopback = InetAddress.getByName("127.0.0.1")
        return try {
            ServerSocket(DEFAULT_ACCOUNT_PORT, 1, loopback).use { it.localPort }
        } catch (_: IOException) {
            ServerSocket(0, 1, loopback).use { it.localPort }
        }
    }

    companion object {
        const val DEFAULT_PORT = 18194
        const val DEFAULT_ACCOUNT_PORT = 18196
        const val BINARY_NAME = "libps2ra.so"
    }
}
