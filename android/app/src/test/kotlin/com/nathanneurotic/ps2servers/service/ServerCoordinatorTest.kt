package com.nathanneurotic.ps2servers.service

import com.nathanneurotic.ps2servers.config.LauncherConfig
import com.nathanneurotic.ps2servers.net.MobileDataNatController
import com.nathanneurotic.ps2servers.net.Port445RedirectHelper
import com.nathanneurotic.ps2servers.net.ShellResult
import com.nathanneurotic.ps2servers.net.ShellRunner
import com.nathanneurotic.ps2servers.servers.RetroAchievementsEngine
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.net.DatagramSocket
import java.util.concurrent.atomic.AtomicInteger

class ServerCoordinatorTest {
    @Rule
    @JvmField
    val tempFolder = TemporaryFolder()

    @Test
    fun startStopLifecycleAndPersistenceAcrossAllFolderBackedServers() {
        val gamesDir = tempFolder.newFolder("games")
        File(gamesDir, "DVD").mkdirs()
        File(gamesDir, "DVD/TEST.ISO").writeBytes(ByteArray(2048))

        val configFile = File(tempFolder.root, "launcher.json")
        val coordinator = ServerCoordinator(
            configFile = configFile,
            safBridge = null,
            redirectHelper = Port445RedirectHelper(object : ShellRunner {
                override fun run(command: List<String>): ShellResult =
                    ShellResult(1, "", "not rooted: ${command.joinToString(" ")}")
            })
        )

        coordinator.updateTopLevel("android_fallback_path", gamesDir.absolutePath)
        coordinator.updateServerSetting("smbv2", "open_share", true)
        coordinator.updateServerSetting("smbv3", "password", "ps2pass")
        for (key in listOf("udpfs", "smbv1", "smbv2", "smbv3", "http", "nfs", "udpbd")) {
            coordinator.updateServerSetting(key, "port", 0)
        }

        for (key in listOf("udpfs", "smbv1", "smbv2", "smbv3", "http", "nfs", "udpbd")) {
            val status = coordinator.startServer(key)
            assertTrue("$key should report running", status.running)
            assertTrue("$key should have bound ephemeral port > 0", (status.boundPort ?: 0) > 0)
        }

        assertTrue(coordinator.isAnyRunning())
        assertTrue(coordinator.needsMulticastLock())

        val reloaded = LauncherConfig.load(configFile)
        val savedActive = (reloaded["last_active_servers"] as List<*>).map { it.toString() }.toSet()
        assertEquals(setOf("udpfs", "smbv1", "smbv2", "smbv3", "http", "nfs", "udpbd"), savedActive)

        coordinator.stopServer("udpfs")
        assertTrue(coordinator.needsMulticastLock())
        coordinator.stopServer("udpbd")
        assertFalse(coordinator.needsMulticastLock())

        coordinator.stopAll()
        assertFalse(coordinator.isAnyRunning())
        assertTrue(coordinator.statuses().none { it.running })
    }

    @Test(expected = IllegalStateException::class)
    fun privilegedPortWithoutRootIsRejectedWithClearError() {
        val gamesDir = tempFolder.newFolder("games-priv")
        val configFile = File(tempFolder.root, "launcher.json")
        val coordinator = ServerCoordinator(
            configFile = configFile,
            safBridge = null,
            redirectHelper = Port445RedirectHelper(object : ShellRunner {
                override fun run(command: List<String>): ShellResult =
                    ShellResult(1, "", "su denied")
            })
        )
        coordinator.updateTopLevel("android_fallback_path", gamesDir.absolutePath)
        coordinator.updateServerSetting("smbv2", "port", 445)
        coordinator.startServer("smbv2")
    }

    @Test
    fun root445RedirectAppliesOnStartAndCleansUpOnStop() {
        val gamesDir = tempFolder.newFolder("games-root")
        val configFile = File(tempFolder.root, "launcher.json")
        val executedCommands = mutableListOf<String>()
        val coordinator = ServerCoordinator(
            configFile = configFile,
            safBridge = null,
            redirectHelper = Port445RedirectHelper(object : ShellRunner {
                override fun run(command: List<String>): ShellResult {
                    val joined = command.joinToString(" ")
                    executedCommands.add(joined)
                    return when {
                        joined.contains("id -u") -> ShellResult(0, "0\n", "")
                        joined.contains("iptables -t nat -C") -> ShellResult(1, "", "")
                        else -> ShellResult(0, "", "")
                    }
                }
            })
        )
        coordinator.updateTopLevel("android_fallback_path", gamesDir.absolutePath)
        coordinator.updateServerSetting("smbv3", "open_share", true)
        coordinator.updateServerSetting("smbv3", "port", 0)
        coordinator.updateServerSetting("smbv3", "port_445_redirect", true)

        val status = coordinator.startServer("smbv3")
        assertTrue(status.redirect445Active)
        val bound = status.boundPort!!
        assertTrue(executedCommands.any { it.contains("iptables -t nat -A PREROUTING -p tcp --dport 445 -j REDIRECT --to-ports $bound") })

        coordinator.stopServer("smbv3")
        assertTrue(executedCommands.any { it.contains("iptables -t nat -D PREROUTING -p tcp --dport 445 -j REDIRECT --to-ports $bound") })
    }

    @Test
    fun mobileNatStartsTracksBackgroundWorkAndStopsOnStopAll() {
        val configFile = File(tempFolder.root, "launcher.json")
        val commands = mutableListOf<String>()
        val natRunner = object : ShellRunner {
            override fun run(command: List<String>): ShellResult {
                val joined = command.joinToString(" ")
                commands.add(joined)
                return when {
                    joined.contains("id -u") -> ShellResult(0, "0\n", "")
                    joined.contains(" -C ") -> ShellResult(1, "", "")
                    else -> ShellResult(0, "", "")
                }
            }
        }
        val coordinator = ServerCoordinator(
            configFile = configFile,
            safBridge = null,
            natController = MobileDataNatController(natRunner)
        )
        val status = coordinator.startMobileNat("eth0", "rmnet0", "45.7.228.197")
        assertTrue(status.active)
        assertTrue(coordinator.isMobileNatActive())
        assertTrue(coordinator.isAnyBackgroundWorkActive())

        coordinator.stopAll()
        assertFalse(coordinator.isMobileNatActive())
        assertFalse(coordinator.isAnyBackgroundWorkActive())
        assertTrue(commands.any { it.contains("iptables -t nat -D POSTROUTING -o rmnet0 -j MASQUERADE") })
    }

    @Test
    fun concurrentStopAllCancelsInFlightMobileNatStartAndUdpfsBlockOnlyStarts() {
        val rawImage = File(tempFolder.root, "udpfs.img").apply { writeBytes(ByteArray(4096)) }
        val configFile = File(tempFolder.root, "launcher.json")
        val commands = mutableListOf<String>()
        var coordinatorRef: ServerCoordinator? = null
        val racingRunner = object : ShellRunner {
            override fun run(command: List<String>): ShellResult {
                val joined = command.joinToString(" ")
                commands.add(joined)
                if (joined.contains("iptables -t nat -A POSTROUTING")) {
                    // Simulate concurrent Stop All clicking while NAT rules are halfway installed.
                    coordinatorRef?.stopAll()
                }
                return when {
                    joined.contains("id -u") -> ShellResult(0, "0\n", "")
                    joined.contains(" -C ") -> ShellResult(1, "", "")
                    else -> ShellResult(0, "", "")
                }
            }
        }
        val coordinator = ServerCoordinator(
            configFile = configFile,
            safBridge = null,
            natController = MobileDataNatController(racingRunner)
        )
        coordinatorRef = coordinator

        val result = coordinator.startMobileNat("eth0", "rmnet0", "")
        assertFalse(result.active)
        assertFalse(coordinator.isMobileNatActive())
        assertTrue(commands.any { it.contains("iptables -t nat -D POSTROUTING") })

        // Verify UDPFS can start with only a block_device and enforce_modulo = true.
        coordinator.updateServerSetting("udpfs", "block_device", rawImage.absolutePath)
        coordinator.updateServerSetting("udpfs", "enforce_modulo", true)
        coordinator.updateServerSetting("udpfs", "port", 0)
        val udpfsStatus = coordinator.startServer("udpfs")
        assertTrue(udpfsStatus.running)
        assertTrue((udpfsStatus.boundPort ?: 0) > 0)
        coordinator.stopServer("udpfs")
        assertFalse(coordinator.isAnyRunning())
    }

    @Test
    fun pendingNatCleanupOwnershipIsPreservedAcrossBlockedRestartAndClearedOnRecovery() {
        val configFile = File(tempFolder.root, "launcher.json")
        var failDeletes = true
        val installedRules = linkedSetOf<String>()
        val natRunner = object : ShellRunner {
            override fun run(command: List<String>): ShellResult {
                val joined = command.joinToString(" ")
                return when {
                    joined.contains("id -u") -> ShellResult(0, "0\n", "")
                    joined.contains("sysctl -w net.ipv4.ip_forward=1") -> ShellResult(0, "", "")
                    joined.contains("ip rule show") -> ShellResult(0, "", "")
                    joined.contains("ip rule add") || joined.contains("ip rule del") -> ShellResult(0, "", "")
                    joined.contains("iptables -t nat -C POSTROUTING") ->
                        if ("MASQUERADE" in installedRules) ShellResult(0, "", "") else ShellResult(1, "", "")
                    joined.contains("iptables -t nat -A POSTROUTING") -> {
                        installedRules.add("MASQUERADE")
                        ShellResult(0, "", "")
                    }
                    joined.contains("iptables -t nat -D POSTROUTING") -> {
                        if (failDeletes) {
                            ShellResult(1, "", "transient delete failure")
                        } else {
                            installedRules.remove("MASQUERADE")
                            ShellResult(0, "", "")
                        }
                    }
                    else -> ShellResult(0, "", "")
                }
            }
        }
        val coordinator = ServerCoordinator(
            configFile = configFile,
            safBridge = null,
            natController = MobileDataNatController(natRunner)
        )

        val started = coordinator.startMobileNat("eth0", "rmnet0", "")
        assertTrue(started.active)
        assertTrue("MASQUERADE" in installedRules)

        coordinator.stopMobileNat()
        val afterFailedStop = coordinator.natStatus()
        assertFalse(afterFailedStop.active)
        assertTrue(afterFailedStop.cleanupPending)
        assertTrue(afterFailedStop.ownedRules.isNotEmpty())

        val blockedRestart = coordinator.startMobileNat("eth0", "rmnet0", "")
        assertFalse(blockedRestart.active)
        assertTrue(blockedRestart.cleanupPending)
        assertTrue(blockedRestart.ownedRules.isNotEmpty())
        assertTrue(coordinator.natStatus().cleanupPending)

        failDeletes = false
        coordinator.stopAll()
        val recovered = coordinator.natStatus()
        assertFalse(recovered.active)
        assertFalse(recovered.cleanupPending)
        assertTrue(recovered.ownedRules.isEmpty())
        assertFalse("MASQUERADE" in installedRules)
    }

    @Test
    fun stopAllDuringServerRestartCancelsReplacementEngine() {
        val gamesDir = tempFolder.newFolder("games-restart-race")
        val configFile = File(tempFolder.root, "launcher.json")
        var coordinatorRef: ServerCoordinator? = null
        var triggerStopAllOnDelete = false
        val coordinator = ServerCoordinator(
            configFile = configFile,
            safBridge = null,
            redirectHelper = Port445RedirectHelper(object : ShellRunner {
                override fun run(command: List<String>): ShellResult {
                    val joined = command.joinToString(" ")
                    if (triggerStopAllOnDelete && joined.contains("iptables -t nat -D")) {
                        triggerStopAllOnDelete = false
                        coordinatorRef?.stopAll()
                    }
                    return when {
                        joined.contains("id -u") -> ShellResult(0, "0\n", "")
                        joined.contains("iptables -t nat -C") -> ShellResult(1, "", "")
                        else -> ShellResult(0, "", "")
                    }
                }
            })
        )
        coordinatorRef = coordinator
        coordinator.updateTopLevel("android_fallback_path", gamesDir.absolutePath)
        coordinator.updateServerSetting("smbv3", "open_share", true)
        coordinator.updateServerSetting("smbv3", "port", 0)
        coordinator.updateServerSetting("smbv3", "port_445_redirect", true)

        assertTrue(coordinator.startServer("smbv3").running)
        triggerStopAllOnDelete = true
        val restarted = coordinator.startServer("smbv3")
        assertFalse(restarted.running)
        assertFalse(coordinator.isAnyRunning())
    }

    @Test
    fun configuredDirectPathsHandlesUdpbdImageFileAndUdpfsBlockDevice() {
        val configFile = File(tempFolder.root, "launcher.json")
        val coordinator = ServerCoordinator(configFile = configFile, safBridge = null)
        coordinator.updateTopLevel("android_saf_tree_uri", "content://example/tree")
        coordinator.updateTopLevel("android_udpbd_mode", "image_file")
        coordinator.updateTopLevel("android_udpbd_image_uri", "")
        coordinator.updateServerSetting("udpbd", "image_file", "/sdcard/PS2/disk.iso")

        assertEquals(listOf("/sdcard/PS2/disk.iso"), coordinator.configuredDirectPaths("udpbd"))
        assertEquals("/sdcard/PS2/disk.iso", coordinator.configuredDirectPath("udpbd"))

        coordinator.updateTopLevel("android_udpbd_image_uri", "content://example/doc")
        assertEquals(emptyList<String>(), coordinator.configuredDirectPaths("udpbd"))
        assertEquals(null, coordinator.configuredDirectPath("udpbd"))

        coordinator.updateServerSetting("udpfs", "block_device", "/sdcard/PS2/udpfs.img")
        assertEquals(listOf("/sdcard/PS2/udpfs.img"), coordinator.configuredDirectPaths("udpfs"))
        assertEquals("/sdcard/PS2/udpfs.img", coordinator.configuredDirectPath("udpfs"))

        // RetroAchievements reads no games folder, so it needs no storage permission for one.
        coordinator.updateTopLevel("android_saf_tree_uri", "")
        coordinator.updateTopLevel("android_fallback_path", "/sdcard/PS2")
        assertEquals(listOf("/sdcard/PS2"), coordinator.configuredDirectPaths("http"))
        assertEquals(emptyList<String>(), coordinator.configuredDirectPaths("retroachievements"))
    }

    @Test
    fun anAchievementEngineThatEndsByItselfIsForgotten() {
        val binary = System.getProperty("ps2servers.ra.engine").orEmpty().takeIf { it.isNotEmpty() }?.let(::File)
        assumeTrue(binary != null && binary.canExecute() && File("/proc/self").exists())
        val configFile = File(tempFolder.root, "launcher.json")
        val coordinator = ServerCoordinator(
            configFile = configFile, safBridge = null, raEngineFile = binary,
            raProfileDir = tempFolder.newFolder("ra"), processId = File("/proc/self").canonicalFile.name.toInt())
        val changes = AtomicInteger()
        coordinator.addListener(object : ServerCoordinator.Listener {
            override fun onStateChanged() {
                changes.incrementAndGet()
            }

            override fun onLogAppended(line: String) = Unit
        })
        // Hold the console port (if nothing else does), so the engine gives up on its own.
        val taken = runCatching { DatagramSocket(RetroAchievementsEngine.DEFAULT_PORT) }.getOrNull()
        try {
            coordinator.startServer("retroachievements")
            val deadline = System.currentTimeMillis() + 20_000L
            // The engine is dropped first and listeners hear about it just after, so wait for both.
            while ((coordinator.isAnyBackgroundWorkActive() || changes.get() < 2) &&
                System.currentTimeMillis() < deadline
            ) {
                Thread.sleep(50L)
            }
            assertFalse("the ended engine should be dropped", coordinator.isAnyBackgroundWorkActive())
            assertTrue("listeners should hear about it", changes.get() >= 2)
            assertEquals(emptyList<Any?>(), LauncherConfig.load(configFile)["last_active_servers"])
        } finally {
            coordinator.stopAll()
            taken?.close()
        }
    }

    @Test
    fun hasRestorableServersAndRestoreLastActiveAcrossRecreatedCoordinators() {
        val gamesDir = tempFolder.newFolder("games-restore")
        val configFile = File(tempFolder.root, "launcher.json")
        val first = ServerCoordinator(configFile = configFile, safBridge = null)
        first.updateTopLevel("android_fallback_path", gamesDir.absolutePath)
        first.updateServerSetting("smbv1", "port", 0)
        assertTrue(first.startServer("smbv1").running)
        assertFalse(first.hasRestorableServers())
        first.stopAll()

        first.updateTopLevel("autostart_last_config", true)
        assertTrue(first.startServer("smbv1").running)

        // Recreate coordinator from persisted config while smbv1 was active (simulates process kill/sticky restart).
        val recreated = ServerCoordinator(configFile = configFile, safBridge = null)
        assertFalse(recreated.isAnyRunning())
        assertTrue(recreated.hasRestorableServers())
        first.stopAll()

        assertTrue(recreated.restoreLastActive().isEmpty())
        assertTrue(recreated.isAnyRunning())
        recreated.stopAll()
        assertFalse(recreated.isAnyRunning())
    }

    @Test
    fun stopAllCancelsRemainingServersInRestoreLastActiveBatch() {
        val gamesDir = tempFolder.newFolder("games-restore-cancel")
        val configFile = File(tempFolder.root, "launcher.json")
        var coordinatorRef: ServerCoordinator? = null
        var cancelOnRedirect = false
        val coordinator = ServerCoordinator(
            configFile = configFile,
            safBridge = null,
            redirectHelper = Port445RedirectHelper(object : ShellRunner {
                override fun run(command: List<String>): ShellResult {
                    val joined = command.joinToString(" ")
                    if (cancelOnRedirect && joined.contains("iptables -t nat -A")) {
                        // Trigger stopAll() mid-restore during the first server's start.
                        coordinatorRef?.stopAll()
                    }
                    return when {
                        joined.contains("id -u") -> ShellResult(0, "0\n", "")
                        joined.contains("iptables -t nat -C") -> ShellResult(1, "", "")
                        else -> ShellResult(0, "", "")
                    }
                }
            })
        )
        coordinatorRef = coordinator
        coordinator.updateTopLevel("android_fallback_path", gamesDir.absolutePath)
        coordinator.updateTopLevel("autostart_last_config", true)
        coordinator.updateServerSetting("smbv1", "port", 0)
        coordinator.updateServerSetting("smbv1", "port_445_redirect", true)
        coordinator.updateServerSetting("http", "port", 0)
        assertTrue(coordinator.startServer("http").running)
        assertTrue(coordinator.startServer("smbv1").running)
        val snapshot = coordinator.snapshotConfig()
        assertEquals(listOf("http", "smbv1"), snapshot["last_active_servers"])
        coordinator.stopAll()

        // Create fresh coordinator where smbv1 runs first (invoking stopAll) and http follows.
        val restoredConfig = LauncherConfig.load(configFile)
        restoredConfig["autostart_last_config"] = true
        restoredConfig["last_active_servers"] = listOf("smbv1", "http")
        LauncherConfig.save(configFile, restoredConfig)

        cancelOnRedirect = true
        val second = ServerCoordinator(
            configFile = configFile,
            safBridge = null,
            redirectHelper = Port445RedirectHelper(object : ShellRunner {
                override fun run(command: List<String>): ShellResult {
                    val joined = command.joinToString(" ")
                    if (cancelOnRedirect && joined.contains("iptables -t nat -A")) {
                        coordinatorRef?.stopAll()
                    }
                    return when {
                        joined.contains("id -u") -> ShellResult(0, "0\n", "")
                        joined.contains("iptables -t nat -C") -> ShellResult(1, "", "")
                        else -> ShellResult(0, "", "")
                    }
                }
            })
        )
        coordinatorRef = second
        second.restoreLastActive()
        assertFalse("Neither smbv1 nor subsequent http may remain running after Stop All", second.isAnyRunning())
        assertTrue(second.statuses().none { it.running })
    }
}
