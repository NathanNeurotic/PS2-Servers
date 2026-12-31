package com.nathanneurotic.ps2servers.servers

import com.nathanneurotic.ps2servers.config.MinimalJson
import com.nathanneurotic.ps2servers.vfs.FileVfsRoot
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.zip.Deflater

class UdpfsServerTest {
    @Rule
    @JvmField
    val tmp = TemporaryFolder()

    @Test
    fun classifyProfileMatchesSharedHandshakeFixtures() {
        val fixturesFile = listOf(
            File("../../conformance/fixtures/handshake_cases.json"),
            File("../conformance/fixtures/handshake_cases.json"),
            File("conformance/fixtures/handshake_cases.json")
        ).firstOrNull { it.isFile }
        assertNotNull("Expected handshake_cases.json fixture file", fixturesFile)

        val cases = MinimalJson.parseAny(fixturesFile!!.readText(Charsets.UTF_8)) as List<*>
        assertTrue(cases.isNotEmpty())
        for (raw in cases) {
            val obj = raw as Map<*, *>
            val name = obj["name"].toString()
            val disc = (obj["discovery"] as Number).toInt()
            val firstData = (obj["first_data"] as Number).toInt()
            val expected = obj["profile"].toString()
            assertEquals("Fixture '$name' mismatch", expected, UdpfsServerEngine.classifyProfile(disc, firstData))
        }
    }

    @Test
    fun loopbackHandshakeListGetstatAndReadCompressedCsoAsIso() {
        val rootDir = tmp.newFolder("share")
        val dvd = File(rootDir, "DVD")
        assertTrue(dvd.mkdirs())

        // Create a compressible 2-block CSO so DREAD advertises TEST.iso and READ returns uncompressed bytes.
        val blockSize = 2048
        val isoBytes = ByteArray(blockSize * 2) { i -> ((i % 251) and 0xFF).toByte() }
        val deflater = Deflater(Deflater.DEFAULT_COMPRESSION, true)
        val blocks = (0 until 2).map { b ->
            val slice = isoBytes.copyOfRange(b * blockSize, (b + 1) * blockSize)
            deflater.reset()
            deflater.setInput(slice)
            deflater.finish()
            val out = ByteArray(blockSize * 2)
            val n = deflater.deflate(out)
            out.copyOf(n)
        }
        deflater.end()

        var off = 24 + 3 * 4
        val idx = IntArray(3)
        for (b in 0 until 2) {
            idx[b] = off
            off += blocks[b].size
        }
        idx[2] = off
        File(dvd, "GAME.cso").outputStream().use { fos ->
            val hdr = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                .put("CISO".toByteArray(Charsets.US_ASCII))
                .putInt(24)
                .putLong(isoBytes.size.toLong())
                .putInt(blockSize)
                .put(1.toByte())
                .put(0.toByte())
                .putShort(0)
            fos.write(hdr.array())
            val tb = ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN)
            for (v in idx) tb.putInt(v)
            fos.write(tb.array())
            for (b in blocks) fos.write(b)
        }

        val server = UdpfsServerEngine(
            vfs = FileVfsRoot(rootDir, isReadOnly = false),
            port = 0,
            dataPort = 0,
            bindIp = "127.0.0.1",
            protocolModeSetting = "Standard only",
            enableCompression = true
        )
        server.start()
        try {
            val client = DatagramSocket().apply { soTimeout = 3000 }
            val loopback = InetAddress.getByName("127.0.0.1")

            // 1. Router status query should answer without opening a session.
            val query = byteArrayOf(0x00, 0x00, 0xF7.toByte(), 0xF5.toByte(), 0, 0) +
                "PS2S".toByteArray(Charsets.US_ASCII)
            client.send(DatagramPacket(query, query.size, loopback, server.actualDiscoveryPort))
            val statusReply = recv(client)
            assertEquals(UdpfsServerEngine.PKT_INFORM, statusReply[0].toInt() and 0x0F)
            assertEquals(UdpfsServerEngine.SVC_STATUS, u16(statusReply, 2))

            // 2. UDPFS DISCOVERY -> INFORM
            val disc = ByteBuffer.allocate(6).order(ByteOrder.LITTLE_ENDIAN)
                .putShort(UdpfsServerEngine.PKT_DISCOVERY.toShort())
                .putShort(UdpfsServerEngine.UDPRDMA_SVC_UDPFS.toShort())
                .putShort(0)
                .array()
            client.send(DatagramPacket(disc, disc.size, loopback, server.actualDiscoveryPort))
            val inform = recv(client)
            assertEquals(UdpfsServerEngine.PKT_INFORM, inform[0].toInt() and 0x0F)
            val dataPort = u16(inform, 4)
            assertEquals(server.actualDataPort, dataPort)

            var txSeq = 0
            fun sendReq(payload: ByteArray): ByteArray {
                val padded = (payload.size + 3) and 3.inv()
                val pkt = ByteArray(6 + padded)
                val hdrVal = UdpfsServerEngine.PKT_DATA or ((txSeq and 0xFFF) shl 4)
                val dHdrVal = ((txSeq - 1) and 0xFFF) or (UdpfsServerEngine.FLAG_FIN shl 12) or ((padded and 0x3FFF) shl 18)
                ByteBuffer.wrap(pkt, 0, 6).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(hdrVal.toShort())
                    .putInt(dHdrVal)
                System.arraycopy(payload, 0, pkt, 6, payload.size)
                client.send(DatagramPacket(pkt, pkt.size, loopback, dataPort))
                txSeq++

                while (true) {
                    val reply = recv(client)
                    val dh = ByteBuffer.wrap(reply, 2, 4).order(ByteOrder.LITTLE_ENDIAN).int
                    val hWords = (dh ushr 14) and 0xF
                    val dBytes = (dh ushr 18) and 0x3FFF
                    val pLen = hWords * 4 + dBytes
                    if (pLen == 0) continue // request ACK
                    val rSeq = (u16(reply, 0) ushr 4) and 0xFFF
                    val ack = ByteArray(6)
                    val aHdr = UdpfsServerEngine.PKT_DATA or ((txSeq and 0xFFF) shl 4)
                    val aDh = (rSeq and 0xFFF) or (UdpfsServerEngine.FLAG_ACK shl 12)
                    ByteBuffer.wrap(ack).order(ByteOrder.LITTLE_ENDIAN).putShort(aHdr.toShort()).putInt(aDh)
                    client.send(DatagramPacket(ack, ack.size, loopback, dataPort))
                    return reply.copyOfRange(6, reply.size)
                }
            }

            // 3. GETSTAT "DVD/GAME.iso" returns decompressed size 4096.
            val gsReq = byteArrayOf(UdpfsServerEngine.MSG_GETSTAT_REQ.toByte(), 0, 0, 0) +
                "DVD/GAME.iso\u0000".toByteArray(Charsets.UTF_8)
            val gsReply = sendReq(gsReq)
            assertEquals(UdpfsServerEngine.MSG_GETSTAT_REPLY, gsReply[0].toInt() and 0xFF)
            assertEquals(0, ByteBuffer.wrap(gsReply).order(ByteOrder.LITTLE_ENDIAN).getInt(4))
            assertEquals(isoBytes.size, ByteBuffer.wrap(gsReply).order(ByteOrder.LITTLE_ENDIAN).getInt(16))

            // 4. OPEN "DVD/GAME.iso" -> LSEEK -> READ first 512 bytes
            val openReq = ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN)
                .put(UdpfsServerEngine.MSG_OPEN_REQ.toByte())
                .put(0.toByte())
                .putShort(0x01.toShort())
                .putInt(0)
                .array() + "DVD/GAME.iso\u0000".toByteArray(Charsets.UTF_8)
            val openReply = sendReq(openReq)
            assertEquals(36, openReply.size)
            val handle = ByteBuffer.wrap(openReply).order(ByteOrder.LITTLE_ENDIAN).getInt(4)
            assertTrue(handle > 0)

            val readReq = ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN)
                .put(UdpfsServerEngine.MSG_READ_REQ.toByte())
                .put(0).put(0).put(0)
                .putInt(handle)
                .putInt(512)
                .array()
            val readReply = sendReq(readReq)
            assertEquals(UdpfsServerEngine.MSG_RESULT_REPLY, readReply[0].toInt() and 0xFF)
            assertEquals(512, ByteBuffer.wrap(readReply).order(ByteOrder.LITTLE_ENDIAN).getInt(4))
            assertArrayEquals(isoBytes.copyOfRange(0, 512), readReply.copyOfRange(8, 520))

            client.close()
        } finally {
            server.stop()
        }
    }

    @Test
    fun burstOfDataDatagramsIsBoundedAndStopsCleanly() {
        val shareDir = tmp.newFolder("udpfs_flood")
        val server = UdpfsServerEngine(
            vfs = FileVfsRoot(shareDir, isReadOnly = true),
            port = 0,
            dataPort = 0,
            bindIp = "127.0.0.1"
        )
        server.start()
        try {
            DatagramSocket().use { client ->
                val target = InetAddress.getByName("127.0.0.1")
                val pktBuf = ByteArray(1400)
                val bb = ByteBuffer.wrap(pktBuf).order(ByteOrder.LITTLE_ENDIAN)
                for (i in 0 until 700) {
                    bb.putShort(0, (UdpfsServerEngine.PKT_DATA or ((i and 0xFFF) shl 4)).toShort())
                    bb.putInt(2, 1394 shl 18)
                    client.send(DatagramPacket(pktBuf, pktBuf.size, target, server.actualDataPort))
                }
            }
            val startMs = System.currentTimeMillis()
            server.stop()
            val elapsedMs = System.currentTimeMillis() - startMs
            assertTrue("server.stop() took too long after packet burst: ${elapsedMs}ms", elapsedMs < 3000L)
        } finally {
            server.stop()
        }
    }

    @Test
    fun openReplyUses36ByteWireLayout() {
        val rootDir = tmp.newFolder("open_layout")
        val target = File(rootDir, "sample.bin")
        val content = ByteArray(123) { (it and 0xFF).toByte() }
        target.writeBytes(content)
        assertTrue(target.setLastModified(1_700_000_000_000L))

        val server = UdpfsServerEngine(
            vfs = FileVfsRoot(rootDir, isReadOnly = true),
            port = 0,
            dataPort = 0,
            bindIp = "127.0.0.1",
            protocolModeSetting = "Standard only"
        )
        server.start()
        try {
            DatagramSocket().use { client ->
                client.soTimeout = 3000
                val loopback = InetAddress.getByName("127.0.0.1")
                val dataPort = discover(client, loopback, server.actualDiscoveryPort)

                val openReq = buildOpenReq("sample.bin", flags = 0x01)
                sendDataPkt(client, loopback, dataPort, seq = 0, seqAck = 0xFFF, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = openReq)
                val replyPkt = recvReplyPkt(client)
                val replySeq = (u16(replyPkt, 0) ushr 4) and 0xFFF
                sendAckPkt(client, loopback, dataPort, seq = 1, ackSeq = replySeq)

                val payload = replyPkt.copyOfRange(6, replyPkt.size)
                assertEquals(36, payload.size)
                assertEquals(UdpfsServerEngine.MSG_OPEN_REPLY, payload[0].toInt() and 0xFF)
                val bb = ByteBuffer.wrap(payload).order(ByteOrder.LITTLE_ENDIAN)
                assertTrue(bb.getInt(4) > 0)
                assertEquals(content.size, bb.getInt(12))
                val ctime = payload.copyOfRange(20, 28)
                val mtime = payload.copyOfRange(28, 36)
                assertArrayEquals(ctime, mtime)
                val year = (ctime[6].toInt() and 0xFF) or ((ctime[7].toInt() and 0xFF) shl 8)
                assertTrue("Expected non-zero PS2 year at offset 26..27, got $year", year >= 2023)
            }
        } finally {
            server.stop()
        }
    }

    @Test
    fun singlePacketReplyRetransmitsUntilAckedAndStopsCleanly() {
        val rootDir = tmp.newFolder("single_retx")
        File(rootDir, "probe.bin").writeBytes(byteArrayOf(1, 2, 3, 4))

        val server = UdpfsServerEngine(
            vfs = FileVfsRoot(rootDir, isReadOnly = true),
            port = 0,
            dataPort = 0,
            bindIp = "127.0.0.1",
            protocolModeSetting = "Standard only"
        )
        server.start()
        try {
            DatagramSocket().use { client ->
                client.soTimeout = 3000
                val loopback = InetAddress.getByName("127.0.0.1")
                val dataPort = discover(client, loopback, server.actualDiscoveryPort)

                val gsReq = byteArrayOf(UdpfsServerEngine.MSG_GETSTAT_REQ.toByte(), 0, 0, 0) +
                    "probe.bin\u0000".toByteArray(Charsets.UTF_8)
                sendDataPkt(client, loopback, dataPort, seq = 0, seqAck = 0xFFF, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = gsReq)

                val firstReply = recvReplyPkt(client)
                assertEquals(0, (u16(firstReply, 0) ushr 4) and 0xFFF)
                assertEquals(UdpfsServerEngine.MSG_GETSTAT_REPLY, firstReply[6].toInt() and 0xFF)

                // Do not ACK yet: server must retransmit packet 0 after WINDOW_ACK_TIMEOUT_MS.
                val retransmitted = recv(client)
                assertEquals(0, (u16(retransmitted, 0) ushr 4) and 0xFFF)
                assertArrayEquals(firstReply, retransmitted)

                // Now ACK seq 0 and verify the next request advances to seq 1.
                sendAckPkt(client, loopback, dataPort, seq = 1, ackSeq = 0)
                sendDataPkt(client, loopback, dataPort, seq = 1, seqAck = 0, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = gsReq)
                val secondReply = recvReplyPkt(client)
                assertEquals(1, (u16(secondReply, 0) ushr 4) and 0xFFF)

                // Leave secondReply unacked and verify server.stop() exits promptly.
                val startMs = System.currentTimeMillis()
                server.stop()
                val elapsedMs = System.currentTimeMillis() - startMs
                assertTrue("server.stop() stalled on unacked reply: ${elapsedMs}ms", elapsedMs < 2000L)
            }
        } finally {
            server.stop()
        }
    }

    @Test
    fun writeChunksSendSingleAckAndRejectShortBlockWrite() {
        val rootDir = tmp.newFolder("write_reliability")

        val server = UdpfsServerEngine(
            vfs = FileVfsRoot(rootDir, isReadOnly = false),
            port = 0,
            dataPort = 0,
            bindIp = "127.0.0.1",
            protocolModeSetting = "Standard only"
        )
        server.start()
        try {
            DatagramSocket().use { client ->
                client.soTimeout = 3000
                val loopback = InetAddress.getByName("127.0.0.1")
                val dataPort = discover(client, loopback, server.actualDiscoveryPort)

                var txSeq = 0
                var lastRxSeq = 0xFFF

                fun sendExpectOnlyOneAck(payload: ByteArray) {
                    val sentSeq = txSeq
                    sendDataPkt(client, loopback, dataPort, seq = txSeq, seqAck = lastRxSeq, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = payload)
                    txSeq = (txSeq + 1) and 0xFFF
                    val ack = recv(client)
                    val dh = ByteBuffer.wrap(ack, 2, 4).order(ByteOrder.LITTLE_ENDIAN).int
                    assertEquals(0, ((dh ushr 14) and 0xF) * 4 + ((dh ushr 18) and 0x3FFF))
                    assertEquals(sentSeq, dh and 0xFFF)
                    assertTrue((dh ushr 12) and UdpfsServerEngine.FLAG_ACK != 0)
                    // Confirm no duplicate ACK follows.
                    val savedTimeout = client.soTimeout
                    client.soTimeout = 120
                    try {
                        val unexpected = recv(client)
                        throw AssertionError("Unexpected duplicate packet of ${unexpected.size} bytes after ACK for seq=$sentSeq")
                    } catch (_: SocketTimeoutException) {
                        // Expected: exactly one ACK per accepted write packet.
                    } finally {
                        client.soTimeout = savedTimeout
                    }
                }

                // Open writable file (O_RDWR | O_CREAT = 0x0203).
                sendDataPkt(client, loopback, dataPort, seq = txSeq, seqAck = lastRxSeq, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = buildOpenReq("out.bin", flags = 0x0203))
                txSeq++
                val openReplyPkt = recvReplyPkt(client)
                lastRxSeq = (u16(openReplyPkt, 0) ushr 4) and 0xFFF
                sendAckPkt(client, loopback, dataPort, seq = txSeq, ackSeq = lastRxSeq)
                val handle = ByteBuffer.wrap(openReplyPkt).order(ByteOrder.LITTLE_ENDIAN).getInt(10)
                assertTrue(handle > 0)

                // Separate WRITE_REQ + 2 WRITE_DATA chunks: each non-final packet must produce exactly 1 ACK.
                val writeReq = ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN)
                    .put(UdpfsServerEngine.MSG_WRITE_REQ.toByte())
                    .put(0).put(0).put(0)
                    .putInt(handle)
                    .putInt(16)
                    .array()
                sendExpectOnlyOneAck(writeReq)

                val part0 = "ABCDEFGH".toByteArray(Charsets.US_ASCII)
                val part1 = "12345678".toByteArray(Charsets.US_ASCII)
                sendExpectOnlyOneAck(buildWriteDataChunk(chunkNr = 0, totalChunks = 2, data = part0))

                sendDataPkt(client, loopback, dataPort, seq = txSeq, seqAck = lastRxSeq, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = buildWriteDataChunk(chunkNr = 1, totalChunks = 2, data = part1))
                txSeq++
                val writeDonePkt = recvReplyPkt(client)
                lastRxSeq = (u16(writeDonePkt, 0) ushr 4) and 0xFFF
                sendAckPkt(client, loopback, dataPort, seq = txSeq, ackSeq = lastRxSeq)
                assertEquals(UdpfsServerEngine.MSG_WRITE_DONE, writeDonePkt[6].toInt() and 0xFF)
                assertEquals(16, ByteBuffer.wrap(writeDonePkt).order(ByteOrder.LITTLE_ENDIAN).getInt(10))
                assertArrayEquals(part0 + part1, File(rootDir, "out.bin").readBytes())

                // Short BWRITE: declare 2 sectors (1024 bytes) but send only 512 bytes.
                val bwriteHdr = ByteBuffer.allocate(16).order(ByteOrder.LITTLE_ENDIAN)
                    .put(UdpfsServerEngine.MSG_BWRITE_REQ.toByte())
                    .put(0)
                    .putShort(2)
                    .putInt(handle)
                    .putInt(0)
                    .putInt(0)
                    .array()
                val shortChunk = buildWriteDataChunk(chunkNr = 0, totalChunks = 1, data = ByteArray(512) { 0x5A })
                sendDataPkt(client, loopback, dataPort, seq = txSeq, seqAck = lastRxSeq, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = bwriteHdr + shortChunk)
                txSeq++
                val bwriteDonePkt = recvReplyPkt(client)
                lastRxSeq = (u16(bwriteDonePkt, 0) ushr 4) and 0xFFF
                sendAckPkt(client, loopback, dataPort, seq = txSeq, ackSeq = lastRxSeq)
                assertEquals(UdpfsServerEngine.MSG_WRITE_DONE, bwriteDonePkt[6].toInt() and 0xFF)
                assertEquals(-5, ByteBuffer.wrap(bwriteDonePkt).order(ByteOrder.LITTLE_ENDIAN).getInt(10))
            }
        } finally {
            server.stop()
        }
    }

    @Test
    fun pendingDiscoveryDoesNotDuplicateRetriedRequestAndAllowsHandoff() {
        val rootDir = tmp.newFolder("handoff_retry")
        val fileBytes = "HELLO-UDPFS-HANDOFF!".toByteArray(Charsets.US_ASCII)
        File(rootDir, "disc.bin").writeBytes(fileBytes)

        val server = UdpfsServerEngine(
            vfs = FileVfsRoot(rootDir, isReadOnly = true),
            port = 0,
            dataPort = 0,
            bindIp = "127.0.0.1",
            protocolModeSetting = "Auto (recommended)"
        )
        server.start()
        try {
            DatagramSocket().use { client ->
                client.soTimeout = 3000
                val loopback = InetAddress.getByName("127.0.0.1")
                val dataPort = discover(client, loopback, server.actualDiscoveryPort)

                // Seq 0: GETSTAT to establish streaming session.
                val gsReq = byteArrayOf(UdpfsServerEngine.MSG_GETSTAT_REQ.toByte(), 0, 0, 0) +
                    "disc.bin\u0000".toByteArray(Charsets.UTF_8)
                sendDataPkt(client, loopback, dataPort, seq = 0, seqAck = 0xFFF, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = gsReq)
                val gsReply = recvReplyPkt(client)
                assertEquals(0, (u16(gsReply, 0) ushr 4) and 0xFFF)
                sendAckPkt(client, loopback, dataPort, seq = 1, ackSeq = 0)

                // Seq 1: OPEN disc.bin. Consume reply without ACKing it yet.
                val openReq = buildOpenReq("disc.bin", flags = 0x01)
                sendDataPkt(client, loopback, dataPort, seq = 1, seqAck = 0, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = openReq)
                val openReply1 = recvReplyPkt(client)
                val handle1 = ByteBuffer.wrap(openReply1).order(ByteOrder.LITTLE_ENDIAN).getInt(10)
                assertTrue(handle1 > 0)

                // Background DISCOVERY seq=0 arrives while OPEN reply is still unacked.
                val disc = ByteBuffer.allocate(6).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(UdpfsServerEngine.PKT_DISCOVERY.toShort())
                    .putShort(UdpfsServerEngine.UDPRDMA_SVC_UDPFS.toShort())
                    .putShort(0)
                    .array()
                client.send(DatagramPacket(disc, disc.size, loopback, server.actualDiscoveryPort))

                // Resend identical OPEN_REQ at seq 1 (retried request): must NOT reset session or allocate handle 2.
                sendDataPkt(client, loopback, dataPort, seq = 1, seqAck = 0, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = openReq)
                // Server re-ACKs seq 1 and retransmits reply 1 with the same handle.
                var sawSameReply = false
                val deadline = System.currentTimeMillis() + 2000L
                while (System.currentTimeMillis() < deadline) {
                    val pkt = recv(client)
                    val pType = pkt[0].toInt() and 0x0F
                    if (pType != UdpfsServerEngine.PKT_DATA) continue
                    val dh = ByteBuffer.wrap(pkt, 2, 4).order(ByteOrder.LITTLE_ENDIAN).int
                    val pLen = ((dh ushr 14) and 0xF) * 4 + ((dh ushr 18) and 0x3FFF)
                    if (pLen == 0) continue
                    val h = ByteBuffer.wrap(pkt).order(ByteOrder.LITTLE_ENDIAN).getInt(10)
                    assertEquals(handle1, h)
                    assertEquals(1, (u16(pkt, 0) ushr 4) and 0xFFF)
                    sawSameReply = true
                    break
                }
                assertTrue("Expected retransmitted OPEN_REPLY with original handle", sawSameReply)
                sendAckPkt(client, loopback, dataPort, seq = 2, ackSeq = 1)

                // Now send a genuine loader handoff: a different request (READ on handle1) at seq 0.
                val readReq = ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN)
                    .put(UdpfsServerEngine.MSG_READ_REQ.toByte())
                    .put(0).put(0).put(0)
                    .putInt(handle1)
                    .putInt(fileBytes.size)
                    .array()
                sendDataPkt(client, loopback, dataPort, seq = 0, seqAck = 0xFFF, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = readReq)
                val readReplyPkt = recvReplyPkt(client)
                assertEquals(0, (u16(readReplyPkt, 0) ushr 4) and 0xFFF)
                sendAckPkt(client, loopback, dataPort, seq = 1, ackSeq = 0)
                val readPayload = readReplyPkt.copyOfRange(6, readReplyPkt.size)
                assertEquals(UdpfsServerEngine.MSG_RESULT_REPLY, readPayload[0].toInt() and 0xFF)
                assertEquals(fileBytes.size, ByteBuffer.wrap(readPayload).order(ByteOrder.LITTLE_ENDIAN).getInt(4))
                assertArrayEquals(fileBytes, readPayload.copyOfRange(8, 8 + fileBytes.size))
            }
        } finally {
            server.stop()
        }
    }

    @Test
    fun completedRequestAtSeqZeroAllowsIdenticalHandoffAfterDiscovery() {
        val rootDir = tmp.newFolder("handoff_seq0_restart")
        val content = ByteArray(16) { (it + 1).toByte() }
        File(rootDir, "probe.bin").writeBytes(content)

        val server = UdpfsServerEngine(
            vfs = FileVfsRoot(rootDir, isReadOnly = true),
            port = 0,
            dataPort = 0,
            bindIp = "127.0.0.1",
            protocolModeSetting = "Auto (recommended)"
        )
        server.start()
        try {
            DatagramSocket().use { client ->
                client.soTimeout = 3000
                val loopback = InetAddress.getByName("127.0.0.1")
                val dataPort = discover(client, loopback, server.actualDiscoveryPort)

                val gsReq = byteArrayOf(UdpfsServerEngine.MSG_GETSTAT_REQ.toByte(), 0, 0, 0) +
                    "probe.bin\u0000".toByteArray(Charsets.UTF_8)

                // First session: GETSTAT 0 -> reply 0 -> ACK reply 0 (completes transfer and clears txBuffer).
                sendDataPkt(client, loopback, dataPort, seq = 0, seqAck = 0xFFF, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = gsReq)
                val firstReply = recvReplyPkt(client)
                assertEquals(0, (u16(firstReply, 0) ushr 4) and 0xFFF)
                assertEquals(UdpfsServerEngine.MSG_GETSTAT_REPLY, firstReply[6].toInt() and 0xFF)
                assertEquals(0, ByteBuffer.wrap(firstReply).order(ByteOrder.LITTLE_ENDIAN).getInt(10))
                assertEquals(content.size, ByteBuffer.wrap(firstReply).order(ByteOrder.LITTLE_ENDIAN).getInt(22))
                sendAckPkt(client, loopback, dataPort, seq = 1, ackSeq = 0)

                // Same-endpoint restart: DISCOVERY 0 -> INFORM -> identical GETSTAT 0.
                val restartedDataPort = discover(client, loopback, server.actualDiscoveryPort)
                sendDataPkt(client, loopback, restartedDataPort, seq = 0, seqAck = 0xFFF, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = gsReq)
                val restartedReply = recvReplyPkt(client)
                assertEquals(0, (u16(restartedReply, 0) ushr 4) and 0xFFF)
                assertEquals(UdpfsServerEngine.MSG_GETSTAT_REPLY, restartedReply[6].toInt() and 0xFF)
                assertEquals(0, ByteBuffer.wrap(restartedReply).order(ByteOrder.LITTLE_ENDIAN).getInt(10))
                assertEquals(content.size, ByteBuffer.wrap(restartedReply).order(ByteOrder.LITTLE_ENDIAN).getInt(22))
                sendAckPkt(client, loopback, restartedDataPort, seq = 1, ackSeq = 0)

                // Confirm restarted session advances normally on seq 1.
                sendDataPkt(client, loopback, restartedDataPort, seq = 1, seqAck = 0, flags = UdpfsServerEngine.FLAG_ACK or UdpfsServerEngine.FLAG_FIN, payload = gsReq)
                val followUpReply = recvReplyPkt(client)
                assertEquals(1, (u16(followUpReply, 0) ushr 4) and 0xFFF)
                sendAckPkt(client, loopback, restartedDataPort, seq = 2, ackSeq = 1)
            }
        } finally {
            server.stop()
        }
    }

    private fun discover(client: DatagramSocket, addr: InetAddress, discPort: Int): Int {
        val disc = ByteBuffer.allocate(6).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(UdpfsServerEngine.PKT_DISCOVERY.toShort())
            .putShort(UdpfsServerEngine.UDPRDMA_SVC_UDPFS.toShort())
            .putShort(0)
            .array()
        client.send(DatagramPacket(disc, disc.size, addr, discPort))
        val inform = recv(client)
        assertEquals(UdpfsServerEngine.PKT_INFORM, inform[0].toInt() and 0x0F)
        return u16(inform, 4)
    }

    private fun buildOpenReq(path: String, flags: Int, isDir: Boolean = false): ByteArray {
        return ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN)
            .put(UdpfsServerEngine.MSG_OPEN_REQ.toByte())
            .put((if (isDir) 1 else 0).toByte())
            .putShort(flags.toShort())
            .putInt(0)
            .array() + (path + "\u0000").toByteArray(Charsets.UTF_8)
    }

    private fun buildWriteDataChunk(chunkNr: Int, totalChunks: Int, data: ByteArray): ByteArray {
        return ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN)
            .put(UdpfsServerEngine.MSG_WRITE_DATA.toByte())
            .put(0)
            .putShort(chunkNr.toShort())
            .putShort(data.size.toShort())
            .putShort(totalChunks.toShort())
            .array() + data
    }

    private fun sendDataPkt(
        client: DatagramSocket,
        addr: InetAddress,
        port: Int,
        seq: Int,
        seqAck: Int,
        flags: Int,
        payload: ByteArray
    ) {
        val padded = (payload.size + 3) and 3.inv()
        val pkt = ByteArray(6 + padded)
        val hdrVal = UdpfsServerEngine.PKT_DATA or ((seq and 0xFFF) shl 4)
        val dHdrVal = (seqAck and 0xFFF) or ((flags and 0x3) shl 12) or ((padded and 0x3FFF) shl 18)
        ByteBuffer.wrap(pkt, 0, 6).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(hdrVal.toShort())
            .putInt(dHdrVal)
        System.arraycopy(payload, 0, pkt, 6, payload.size)
        client.send(DatagramPacket(pkt, pkt.size, addr, port))
    }

    private fun sendAckPkt(client: DatagramSocket, addr: InetAddress, port: Int, seq: Int, ackSeq: Int) {
        val ack = ByteArray(6)
        val aHdr = UdpfsServerEngine.PKT_DATA or ((seq and 0xFFF) shl 4)
        val aDh = (ackSeq and 0xFFF) or (UdpfsServerEngine.FLAG_ACK shl 12)
        ByteBuffer.wrap(ack).order(ByteOrder.LITTLE_ENDIAN).putShort(aHdr.toShort()).putInt(aDh)
        client.send(DatagramPacket(ack, ack.size, addr, port))
    }

    private fun recvReplyPkt(client: DatagramSocket): ByteArray {
        while (true) {
            val pkt = recv(client)
            val pType = pkt[0].toInt() and 0x0F
            if (pType != UdpfsServerEngine.PKT_DATA) continue
            val dh = ByteBuffer.wrap(pkt, 2, 4).order(ByteOrder.LITTLE_ENDIAN).int
            val pLen = ((dh ushr 14) and 0xF) * 4 + ((dh ushr 18) and 0x3FFF)
            if (pLen == 0) continue
            return pkt
        }
    }

    private fun recv(sock: DatagramSocket): ByteArray {
        val buf = ByteArray(4096)
        val p = DatagramPacket(buf, buf.size)
        sock.receive(p)
        return p.data.copyOf(p.length)
    }

    private fun u16(b: ByteArray, off: Int): Int =
        (b[off].toInt() and 0xFF) or ((b[off + 1].toInt() and 0xFF) shl 8)
}
