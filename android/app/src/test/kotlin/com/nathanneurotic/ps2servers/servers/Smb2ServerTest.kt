package com.nathanneurotic.ps2servers.servers

import com.nathanneurotic.ps2servers.vfs.FileVfsRoot
import com.nathanneurotic.ps2servers.vfs.VfsEntry
import com.nathanneurotic.ps2servers.vfs.VfsFsStats
import com.nathanneurotic.ps2servers.vfs.VfsRandomAccess
import com.nathanneurotic.ps2servers.vfs.VfsRoot
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.InputStream
import java.io.OutputStream
import java.net.Socket
import java.nio.ByteBuffer
import java.nio.ByteOrder

class Smb2ServerTest {
    @Rule
    @JvmField
    val tmp = TemporaryFolder()

    @Test
    fun md4MatchesRfc1320Vector() {
        val digest = Smb2Crypto.md4(ByteArray(0))
        val hex = digest.joinToString("") { "%02x".format(it) }
        assertEquals("31d6cfe0d16ae931b73c59d7e0c089c0", hex)
    }

    @Test
    fun smb2HmacSha256SignedAuthSrvsvcCompoundAndCrud() {
        runSmb2OrSmb3Flow(dialect = Smb2ServerEngine.DIALECT_210, ceiling = Smb2ServerEngine.DIALECT_210, keyName = "smbv2")
    }

    @Test
    fun smb3AesCmacSignedAuthSrvsvcCompoundAndCrud() {
        runSmb2OrSmb3Flow(dialect = Smb2ServerEngine.DIALECT_302, ceiling = Smb2ServerEngine.DIALECT_302, keyName = "smbv3")
    }

    private fun runSmb2OrSmb3Flow(dialect: Int, ceiling: Int, keyName: String) {
        val shareDir = tmp.newFolder("games_$keyName")
        val dvd = File(shareDir, "DVD")
        assertTrue(dvd.mkdirs())
        val isoData = ByteArray(1024) { i -> ((i * 11 + 3) and 0xFF).toByte() }
        File(dvd, "TEST.ISO").writeBytes(isoData)

        val server = Smb2ServerEngine(
            vfs = FileVfsRoot(shareDir, isReadOnly = false),
            key = keyName,
            ceiling = ceiling,
            shareName = "games",
            port = 0,
            bindIp = "127.0.0.1",
            username = "ps2",
            password = "secret",
            openShare = false
        )
        server.start()
        try {
            Socket("127.0.0.1", server.actualPort).use { sock ->
                val out = sock.getOutputStream()
                val inp = sock.getInputStream()
                var msgId = 0L

                // 1. NEGOTIATE
                val negBody = ByteBuffer.allocate(36 + 2).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(36).putShort(1).putShort(1).putShort(0).putInt(0x04)
                    .put(ByteArray(16) { 0x42 }).putLong(0L).putShort(dialect.toShort()).array()
                val negResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_NEGOTIATE, msgId++, 0, 0L, negBody, null, dialect)
                assertEquals(0, headerStatus(negResp))
                assertEquals(dialect, ByteBuffer.wrap(negResp, 64 + 4, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF)

                // 2. SESSION_SETUP with bare NTLMSSP Type 1 -> Type 2 -> Type 3 (proof + exported session key)
                val ntlmType1 = "NTLMSSP\u0000".toByteArray(Charsets.US_ASCII) +
                    ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                        .putInt(1).putInt(0x60088205.toInt()).putInt(0).putInt(0).putInt(0).putInt(0).array()
                val ss1Body = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(25).put(0).put(0x01).putInt(0).putInt(0).putShort(88).putShort(ntlmType1.size.toShort()).putLong(0L).array() + ntlmType1
                val ss1Resp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SESSION_SETUP, msgId++, 0, 0L, ss1Body, null, dialect)
                assertEquals(Smb2ServerEngine.STATUS_MORE_PROCESSING_REQUIRED, headerStatus(ss1Resp))
                val sid = ByteBuffer.wrap(ss1Resp, 40, 8).order(ByteOrder.LITTLE_ENDIAN).long
                val cBufOff = ByteBuffer.wrap(ss1Resp, 64 + 4, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
                val cBufLen = ByteBuffer.wrap(ss1Resp, 64 + 6, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
                val chalMsg = ss1Resp.copyOfRange(cBufOff, cBufOff + cBufLen)
                val serverChal = chalMsg.copyOfRange(24, 32)
                val tiLen = ByteBuffer.wrap(chalMsg, 40, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
                val tiOff = ByteBuffer.wrap(chalMsg, 44, 4).order(ByteOrder.LITTLE_ENDIAN).int
                val targetInfo = chalMsg.copyOfRange(tiOff, tiOff + tiLen)

                // Build NTLMv2 response
                val clientChal = ByteArray(8) { 0x77 }
                val blob = byteArrayOf(1, 1, 0, 0, 0, 0, 0, 0) + ByteArray(8) + clientChal + ByteArray(4) + targetInfo + ByteArray(4)
                val ntowf = Smb2Crypto.ntowfv2("secret", "ps2", "")
                val proof = Smb2Crypto.hmacMd5(ntowf, serverChal + blob)
                val ntResp = proof + blob
                val baseKey = Smb2Crypto.hmacMd5(ntowf, proof)
                val sessionKey = baseKey
                val userUtf16 = "ps2".toByteArray(Charsets.UTF_16LE)
                val payStart = 64
                val ntOff = payStart + userUtf16.size
                val ntlmType3 = ByteBuffer.allocate(64 + userUtf16.size + ntResp.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    put("NTLMSSP\u0000".toByteArray(Charsets.US_ASCII))
                    putInt(3)
                    putShort(0); putShort(0); putInt(payStart) // lm
                    putShort(ntResp.size.toShort()); putShort(ntResp.size.toShort()); putInt(ntOff) // nt
                    putShort(0); putShort(0); putInt(payStart) // domain
                    putShort(userUtf16.size.toShort()); putShort(userUtf16.size.toShort()); putInt(payStart) // user
                    putShort(0); putShort(0); putInt(payStart) // workstation
                    putShort(0); putShort(0); putInt(payStart) // enc key
                    putInt(0x00080201)
                    put(userUtf16)
                    put(ntResp)
                }.array()

                val ss2Body = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(25).put(0).put(0x03).putInt(0).putInt(0).putShort(88).putShort(ntlmType3.size.toShort()).putLong(0L).array() + ntlmType3
                val ss2Resp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SESSION_SETUP, msgId++, 0, sid, ss2Body, null, dialect)
                assertEquals(0, headerStatus(ss2Resp))
                val signKey = Smb2Crypto.signingKey(sessionKey, dialect)
                assertTrue(Smb2Crypto.verifySignature(signKey, dialect, ss2Resp))

                // 3. TREE_CONNECT to IPC$ and srvsvc NetrShareEnum
                val ipcPath = "\\\\127.0.0.1\\IPC$".toByteArray(Charsets.UTF_16LE)
                val tcIpc = ByteBuffer.allocate(8 + ipcPath.size).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(9).putShort(0).putShort(72).putShort(ipcPath.size.toShort()).put(ipcPath).array()
                val ipcResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_TREE_CONNECT, msgId++, 0, sid, tcIpc, signKey, dialect)
                assertEquals(0, headerStatus(ipcResp))
                val ipcTid = ByteBuffer.wrap(ipcResp, 36, 4).order(ByteOrder.LITTLE_ENDIAN).int

                val pipeName = "srvsvc".toByteArray(Charsets.UTF_16LE)
                val openPipe = ByteBuffer.allocate(56 + pipeName.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x001F01FF); putInt(36, 1)
                    putShort(44, (64 + 56).toShort()); putShort(46, pipeName.size.toShort())
                    position(56); put(pipeName)
                }.array()
                val pipeResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_CREATE, msgId++, ipcTid, sid, openPipe, signKey, dialect)
                assertEquals(0, headerStatus(pipeResp))
                val pipeFid = pipeResp.copyOfRange(64 + 64, 64 + 80)

                val bindPdu = ByteBuffer.allocate(16 + 12 + 24 + 20).order(ByteOrder.LITTLE_ENDIAN).apply {
                    put(0, 5); put(1, 0); put(2, 11); put(3, 3)
                    putInt(4, 0x10); putShort(8, 72); putShort(10, 0); putInt(12, 1)
                    putShort(16, 4280); putShort(18, 4280); putInt(20, 0); put(24, 1)
                    putShort(28, 0); put(30, 1.toByte()); position(32)
                    put(byteArrayOf(0xC8.toByte(), 0x4F, 0x32, 0x4B, 0x70, 0x16, 0xD3.toByte(), 0x01, 0x12, 0x78, 0x5A, 0x47, 0xBF.toByte(), 0x6E, 0xE1.toByte(), 0x88.toByte(), 3, 0, 0, 0))
                    put(byteArrayOf(0x04, 0x5D, 0x88.toByte(), 0x8A.toByte(), 0xEB.toByte(), 0x1C, 0xC9.toByte(), 0x11, 0x9F.toByte(), 0xE8.toByte(), 0x08, 0x00, 0x2B, 0x10, 0x48, 0x60, 2, 0, 0, 0))
                }.array()
                val ioctlBind = ByteBuffer.allocate(56 + bindPdu.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(4, 0x0011C017)
                    position(8); put(pipeFid)
                    putInt(24, 64 + 56); putInt(28, bindPdu.size); putInt(44, 4096)
                    position(56); put(bindPdu)
                }.array()
                val bindResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_IOCTL, msgId++, ipcTid, sid, ioctlBind, signKey, dialect)
                assertEquals(0, headerStatus(bindResp))
                assertTrue(String(bindResp, Charsets.US_ASCII).contains("srvsvc"))

                // 4. TREE_CONNECT to games and signed compound CREATE("DVD") + QUERY_INFO + CLOSE
                val gPath = "\\\\127.0.0.1\\games".toByteArray(Charsets.UTF_16LE)
                val tcG = ByteBuffer.allocate(8 + gPath.size).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(9).putShort(0).putShort(72).putShort(gPath.size.toShort()).put(gPath).array()
                val gResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_TREE_CONNECT, msgId++, 0, sid, tcG, signKey, dialect)
                assertEquals(0, headerStatus(gResp))
                val tid = ByteBuffer.wrap(gResp, 36, 4).order(ByteOrder.LITTLE_ENDIAN).int

                val dvdUtf16 = "DVD".toByteArray(Charsets.UTF_16LE)
                val createDvd = ByteBuffer.allocate(56 + dvdUtf16.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x00120089); putInt(36, 1)
                    putShort(44, (64 + 56).toShort()); putShort(46, dvdUtf16.size.toShort())
                    position(56); put(dvdUtf16)
                }.array()
                val qd = ByteBuffer.allocate(32 + 2).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 33); put(2, 0x26); put(3, 1)
                    position(8); put(ByteArray(16) { 0xFF.toByte() })
                    putShort(24, (64 + 32).toShort()); putShort(26, 2); putInt(28, 65536)
                    position(32); put("*".toByteArray(Charsets.UTF_16LE))
                }.array()
                val cl = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 24); position(8); put(ByteArray(16) { 0xFF.toByte() })
                }.array()

                val compResp = sendSmb2Compound(
                    out, inp,
                    listOf(
                        Triple(Smb2ServerEngine.CMD_CREATE, createDvd, false),
                        Triple(Smb2ServerEngine.CMD_QUERY_DIRECTORY, qd, true),
                        Triple(Smb2ServerEngine.CMD_CLOSE, cl, true)
                    ),
                    msgId, tid, sid, signKey, dialect
                )
                msgId += 3
                assertTrue(String(compResp, Charsets.UTF_16LE).contains("TEST.ISO"))

                // 5. CREATE writable handle -> READ -> WRITE (upgrades access mode) -> RENAME -> READ renamed handle -> CLOSE
                val testUtf16 = "DVD\\TEST.ISO".toByteArray(Charsets.UTF_16LE)
                val openFileReq = ByteBuffer.allocate(56 + testUtf16.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 1) // OPEN_IF read/write
                    putShort(44, (64 + 56).toShort()); putShort(46, testUtf16.size.toShort())
                    position(56); put(testUtf16)
                }.array()
                val openResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_CREATE, msgId++, tid, sid, openFileReq, signKey, dialect)
                assertEquals(0, headerStatus(openResp))
                val fid = openResp.copyOfRange(64 + 64, 64 + 80)

                val readReq = ByteBuffer.allocate(48 + 1).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 49); putInt(4, 16); putLong(8, 0L); position(16); put(fid)
                }.array()
                val rResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_READ, msgId++, tid, sid, readReq, signKey, dialect)
                assertEquals(0, headerStatus(rResp))

                val patch = "PATCHED!".toByteArray(Charsets.US_ASCII)
                val writeReq = ByteBuffer.allocate(48 + patch.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 49); putShort(2, (64 + 48).toShort()); putInt(4, patch.size); putLong(8, 0L)
                    position(16); put(fid); position(48); put(patch)
                }.array()
                val wResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_WRITE, msgId++, tid, sid, writeReq, signKey, dialect)
                assertEquals(0, headerStatus(wResp))

                val renamedTarget = "DVD\\RENAMED.ISO".toByteArray(Charsets.UTF_16LE)
                val renamePayload = ByteBuffer.allocate(20 + renamedTarget.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    put(0, 1)
                    putInt(16, renamedTarget.size)
                    position(20); put(renamedTarget)
                }.array()
                val renameReq = ByteBuffer.allocate(32 + renamePayload.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 33); put(2, 1); put(3, 0x0A); putInt(4, renamePayload.size); putShort(8, (64 + 32).toShort())
                    position(16); put(fid); position(32); put(renamePayload)
                }.array()
                val renResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SET_INFO, msgId++, tid, sid, renameReq, signKey, dialect)
                assertEquals(0, headerStatus(renResp))

                val rAfterRename = sendSmb2(out, inp, Smb2ServerEngine.CMD_READ, msgId++, tid, sid, readReq, signKey, dialect)
                assertEquals(0, headerStatus(rAfterRename))
                val rDataLen = ByteBuffer.wrap(rAfterRename, 64 + 4, 4).order(ByteOrder.LITTLE_ENDIAN).int
                assertEquals(16, rDataLen)
                assertArrayEquals(patch, rAfterRename.copyOfRange(64 + 16, 64 + 16 + patch.size))

                val closeReq = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 24); position(8); put(fid)
                }.array()
                val clResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_CLOSE, msgId++, tid, sid, closeReq, signKey, dialect)
                assertEquals(0, headerStatus(clResp))

                // Verify stop() closes still-connected client sockets so reads see EOF.
                server.stop()
                assertEquals(-1, inp.read())
            }
        } finally {
            server.stop()
        }
    }

    @Test
    fun signedSessionRejectsUnsignedReauthAndNonEmptyDirectoryReplaceRename() {
        val shareDir = tmp.newFolder("games_sec")
        val dvd = File(shareDir, "DVD")
        val nonEmpty = File(shareDir, "KEEPDIR")
        val emptyDir = File(shareDir, "EMPTYDIR")
        assertTrue(dvd.mkdirs())
        assertTrue(nonEmpty.mkdirs())
        assertTrue(emptyDir.mkdirs())
        File(dvd, "TEST.ISO").writeBytes(ByteArray(256) { 0x2A })
        File(nonEmpty, "INNER.ISO").writeBytes(ByteArray(128) { 0x11 })

        val server = Smb2ServerEngine(
            vfs = FileVfsRoot(shareDir, isReadOnly = false),
            key = "smbv3",
            ceiling = Smb2ServerEngine.DIALECT_302,
            shareName = "games",
            port = 0,
            bindIp = "127.0.0.1",
            username = "ps2",
            password = "secret",
            openShare = false
        )
        server.start()
        try {
            Socket("127.0.0.1", server.actualPort).use { sock ->
                val out = sock.getOutputStream()
                val inp = sock.getInputStream()
                var msgId = 0L
                val dialect = Smb2ServerEngine.DIALECT_302

                val negBody = ByteBuffer.allocate(36 + 2).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(36).putShort(1).putShort(1).putShort(0).putInt(0x04)
                    .put(ByteArray(16) { 0x51 }).putLong(0L).putShort(dialect.toShort()).array()
                val negResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_NEGOTIATE, msgId++, 0, 0L, negBody, null, dialect)
                assertEquals(0, headerStatus(negResp))

                val ntlmType1 = "NTLMSSP\u0000".toByteArray(Charsets.US_ASCII) +
                    ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                        .putInt(1).putInt(0x60088205.toInt()).putInt(0).putInt(0).putInt(0).putInt(0).array()
                val ss1Body = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(25).put(0).put(0x03).putInt(0).putInt(0).putShort(88).putShort(ntlmType1.size.toShort()).putLong(0L).array() + ntlmType1
                val ss1Resp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SESSION_SETUP, msgId++, 0, 0L, ss1Body, null, dialect)
                assertEquals(Smb2ServerEngine.STATUS_MORE_PROCESSING_REQUIRED, headerStatus(ss1Resp))
                val sid = ByteBuffer.wrap(ss1Resp, 40, 8).order(ByteOrder.LITTLE_ENDIAN).long
                val cBufOff = ByteBuffer.wrap(ss1Resp, 64 + 4, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
                val cBufLen = ByteBuffer.wrap(ss1Resp, 64 + 6, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
                val chalMsg = ss1Resp.copyOfRange(cBufOff, cBufOff + cBufLen)
                val serverChal = chalMsg.copyOfRange(24, 32)
                val tiLen = ByteBuffer.wrap(chalMsg, 40, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
                val tiOff = ByteBuffer.wrap(chalMsg, 44, 4).order(ByteOrder.LITTLE_ENDIAN).int
                val targetInfo = chalMsg.copyOfRange(tiOff, tiOff + tiLen)

                val clientChal = ByteArray(8) { 0x33 }
                val blob = byteArrayOf(1, 1, 0, 0, 0, 0, 0, 0) + ByteArray(8) + clientChal + ByteArray(4) + targetInfo + ByteArray(4)
                val ntowf = Smb2Crypto.ntowfv2("secret", "ps2", "")
                val proof = Smb2Crypto.hmacMd5(ntowf, serverChal + blob)
                val ntResp = proof + blob
                val sessionKey = Smb2Crypto.hmacMd5(ntowf, proof)
                val userUtf16 = "ps2".toByteArray(Charsets.UTF_16LE)
                val payStart = 64
                val ntOff = payStart + userUtf16.size
                val ntlmType3 = ByteBuffer.allocate(64 + userUtf16.size + ntResp.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    put("NTLMSSP\u0000".toByteArray(Charsets.US_ASCII))
                    putInt(3)
                    putShort(0); putShort(0); putInt(payStart)
                    putShort(ntResp.size.toShort()); putShort(ntResp.size.toShort()); putInt(ntOff)
                    putShort(0); putShort(0); putInt(payStart)
                    putShort(userUtf16.size.toShort()); putShort(userUtf16.size.toShort()); putInt(payStart)
                    putShort(0); putShort(0); putInt(payStart)
                    putShort(0); putShort(0); putInt(payStart)
                    putInt(0x00080201)
                    put(userUtf16)
                    put(ntResp)
                }.array()
                val ss2Body = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(25).put(0).put(0x03).putInt(0).putInt(0).putShort(88).putShort(ntlmType3.size.toShort()).putLong(0L).array() + ntlmType3
                val ss2Resp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SESSION_SETUP, msgId++, 0, sid, ss2Body, null, dialect)
                assertEquals(0, headerStatus(ss2Resp))
                val signKey = Smb2Crypto.signingKey(sessionKey, dialect)

                val gPath = "\\\\127.0.0.1\\games".toByteArray(Charsets.UTF_16LE)
                val tcG = ByteBuffer.allocate(8 + gPath.size).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(9).putShort(0).putShort(72).putShort(gPath.size.toShort()).put(gPath).array()
                val gResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_TREE_CONNECT, msgId++, 0, sid, tcG, signKey, dialect)
                assertEquals(0, headerStatus(gResp))
                val tid = ByteBuffer.wrap(gResp, 36, 4).order(ByteOrder.LITTLE_ENDIAN).int

                val testUtf16 = "DVD\\TEST.ISO".toByteArray(Charsets.UTF_16LE)
                val openFileReq = ByteBuffer.allocate(56 + testUtf16.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 1)
                    putShort(44, (64 + 56).toShort()); putShort(46, testUtf16.size.toShort())
                    position(56); put(testUtf16)
                }.array()
                val openResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_CREATE, msgId++, tid, sid, openFileReq, signKey, dialect)
                assertEquals(0, headerStatus(openResp))
                val fileFid = openResp.copyOfRange(64 + 64, 64 + 80)

                // Attack attempt: unsigned NTLM_NEGOTIATE must be rejected and must not clear signing.
                val unsignedReauthResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SESSION_SETUP, msgId++, 0, sid, ss1Body, null, dialect)
                assertEquals(Smb2ServerEngine.STATUS_ACCESS_DENIED, headerStatus(unsignedReauthResp))

                val readReq = ByteBuffer.allocate(48 + 1).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 49); putInt(4, 16); putLong(8, 0L); position(16); put(fileFid)
                }.array()
                val unsignedReadResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_READ, msgId++, tid, sid, readReq, null, dialect)
                assertEquals(Smb2ServerEngine.STATUS_ACCESS_DENIED, headerStatus(unsignedReadResp))

                val signedReadResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_READ, msgId++, tid, sid, readReq, signKey, dialect)
                assertEquals(0, headerStatus(signedReadResp))

                // Renaming a file onto an existing directory with replace=1 must fail with STATUS_ACCESS_DENIED.
                val emptyTarget = "EMPTYDIR".toByteArray(Charsets.UTF_16LE)
                val fileOverDirPayload = ByteBuffer.allocate(20 + emptyTarget.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    put(0, 1); putInt(16, emptyTarget.size); position(20); put(emptyTarget)
                }.array()
                val fileOverDirReq = ByteBuffer.allocate(32 + fileOverDirPayload.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 33); put(2, 1); put(3, 0x0A); putInt(4, fileOverDirPayload.size); putShort(8, (64 + 32).toShort())
                    position(16); put(fileFid); position(32); put(fileOverDirPayload)
                }.array()
                val fileOverDirResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SET_INFO, msgId++, tid, sid, fileOverDirReq, signKey, dialect)
                assertEquals(Smb2ServerEngine.STATUS_ACCESS_DENIED, headerStatus(fileOverDirResp))
                assertTrue(emptyDir.isDirectory)

                // Renaming a directory onto a non-empty directory with replace=1 must fail and preserve INNER.ISO.
                val dvdUtf16 = "DVD".toByteArray(Charsets.UTF_16LE)
                val openDirReq = ByteBuffer.allocate(56 + dvdUtf16.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 1)
                    putShort(44, (64 + 56).toShort()); putShort(46, dvdUtf16.size.toShort())
                    position(56); put(dvdUtf16)
                }.array()
                val openDirResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_CREATE, msgId++, tid, sid, openDirReq, signKey, dialect)
                assertEquals(0, headerStatus(openDirResp))
                val dirFid = openDirResp.copyOfRange(64 + 64, 64 + 80)

                val keepTarget = "KEEPDIR".toByteArray(Charsets.UTF_16LE)
                val dirOverNonEmptyPayload = ByteBuffer.allocate(20 + keepTarget.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    put(0, 1); putInt(16, keepTarget.size); position(20); put(keepTarget)
                }.array()
                val dirOverNonEmptyReq = ByteBuffer.allocate(32 + dirOverNonEmptyPayload.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 33); put(2, 1); put(3, 0x0A); putInt(4, dirOverNonEmptyPayload.size); putShort(8, (64 + 32).toShort())
                    position(16); put(dirFid); position(32); put(dirOverNonEmptyPayload)
                }.array()
                val dirOverNonEmptyResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SET_INFO, msgId++, tid, sid, dirOverNonEmptyReq, signKey, dialect)
                assertEquals(Smb2ServerEngine.STATUS_DIRECTORY_NOT_EMPTY, headerStatus(dirOverNonEmptyResp))
                assertTrue(File(nonEmpty, "INNER.ISO").isFile)

                // CREATE with FILE_DIRECTORY_FILE + FILE_OVERWRITE on an existing file must fail BEFORE truncating it.
                val overwriteAsDirReq = ByteBuffer.allocate(56 + testUtf16.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 4); putInt(40, 0x00000001)
                    putShort(44, (64 + 56).toShort()); putShort(46, testUtf16.size.toShort())
                    position(56); put(testUtf16)
                }.array()
                val overwriteAsDirResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_CREATE, msgId++, tid, sid, overwriteAsDirReq, signKey, dialect)
                assertEquals(Smb2ServerEngine.STATUS_NOT_A_DIRECTORY, headerStatus(overwriteAsDirResp))
                assertEquals(256, File(dvd, "TEST.ISO").readBytes().size)

                // Signed LOGOFF must return a validly signed STATUS_SUCCESS response.
                val logoffResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_LOGOFF, msgId++, 0, sid, byteArrayOf(4, 0, 0, 0), signKey, dialect)
                assertEquals(0, headerStatus(logoffResp))
                assertTrue(Smb2Crypto.verifySignature(signKey, dialect, logoffResp))
            }

            // Sending an oversized 0x00ffffff NetBIOS header must disconnect immediately without allocating ~16 MiB.
            Socket("127.0.0.1", server.actualPort).use { badSock ->
                badSock.soTimeout = 3000
                badSock.getOutputStream().apply {
                    write(byteArrayOf(0x00, 0xFF.toByte(), 0xFF.toByte(), 0xFF.toByte()))
                    flush()
                }
                assertEquals(-1, badSock.getInputStream().read())
            }

            // Server still accepts and negotiates healthy connections afterward.
            Socket("127.0.0.1", server.actualPort).use { okSock ->
                val negBody = ByteBuffer.allocate(36 + 2).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(36).putShort(1).putShort(1).putShort(0).putInt(0x04)
                    .put(ByteArray(16) { 0x61 }).putLong(0L).putShort(Smb2ServerEngine.DIALECT_302.toShort()).array()
                val negResp = sendSmb2(okSock.getOutputStream(), okSock.getInputStream(), Smb2ServerEngine.CMD_NEGOTIATE, 0L, 0, 0L, negBody, null, Smb2ServerEngine.DIALECT_302)
                assertEquals(0, headerStatus(negResp))
            }
        } finally {
            server.stop()
        }
    }

    @Test
    fun smb2DeleteOnCloseDeletesFileWhenDisconnectedWithoutClose() {
        val shareDir = tmp.newFolder("games_delete_on_close")
        val targetFile = File(shareDir, "temp_doc.bin")
        val server = Smb2ServerEngine(
            vfs = FileVfsRoot(shareDir, isReadOnly = false),
            key = "smbv2",
            ceiling = Smb2ServerEngine.DIALECT_210,
            shareName = "games",
            port = 0,
            bindIp = "127.0.0.1",
            username = "ps2",
            password = "secret",
            openShare = false,
            readOnly = false
        )
        server.start()
        try {
            Socket("127.0.0.1", server.actualPort).use { sock ->
                sock.soTimeout = 3000
                val out = sock.getOutputStream()
                val inp = sock.getInputStream()
                var msgId = 0L
                val dialect = Smb2ServerEngine.DIALECT_210

                val negBody = ByteBuffer.allocate(36 + 2).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(36).putShort(1).putShort(1).putShort(0).putInt(0x04)
                    .put(ByteArray(16) { 0x71 }).putLong(0L).putShort(dialect.toShort()).array()
                assertEquals(0, headerStatus(sendSmb2(out, inp, Smb2ServerEngine.CMD_NEGOTIATE, msgId++, 0, 0L, negBody, null, dialect)))

                val ntlmType1 = "NTLMSSP\u0000".toByteArray(Charsets.US_ASCII) +
                    ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                        .putInt(1).putInt(0x60088205.toInt()).putInt(0).putInt(0).putInt(0).putInt(0).array()
                val ss1Body = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(25).put(0).put(0x03).putInt(0).putInt(0).putShort(88).putShort(ntlmType1.size.toShort()).putLong(0L).array() + ntlmType1
                val ss1Resp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SESSION_SETUP, msgId++, 0, 0L, ss1Body, null, dialect)
                assertEquals(Smb2ServerEngine.STATUS_MORE_PROCESSING_REQUIRED, headerStatus(ss1Resp))
                val sid = ByteBuffer.wrap(ss1Resp, 40, 8).order(ByteOrder.LITTLE_ENDIAN).long
                val cBufOff = ByteBuffer.wrap(ss1Resp, 64 + 4, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
                val cBufLen = ByteBuffer.wrap(ss1Resp, 64 + 6, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
                val chalMsg = ss1Resp.copyOfRange(cBufOff, cBufOff + cBufLen)
                val serverChal = chalMsg.copyOfRange(24, 32)
                val tiLen = ByteBuffer.wrap(chalMsg, 40, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
                val tiOff = ByteBuffer.wrap(chalMsg, 44, 4).order(ByteOrder.LITTLE_ENDIAN).int
                val targetInfo = chalMsg.copyOfRange(tiOff, tiOff + tiLen)

                val clientChal = ByteArray(8) { 0x44 }
                val blob = byteArrayOf(1, 1, 0, 0, 0, 0, 0, 0) + ByteArray(8) + clientChal + ByteArray(4) + targetInfo + ByteArray(4)
                val ntowf = Smb2Crypto.ntowfv2("secret", "ps2", "")
                val proof = Smb2Crypto.hmacMd5(ntowf, serverChal + blob)
                val ntResp = proof + blob
                val sessionKey = Smb2Crypto.hmacMd5(ntowf, proof)
                val userUtf16 = "ps2".toByteArray(Charsets.UTF_16LE)
                val payStart = 64
                val ntOff = payStart + userUtf16.size
                val ntlmType3 = ByteBuffer.allocate(64 + userUtf16.size + ntResp.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    put("NTLMSSP\u0000".toByteArray(Charsets.US_ASCII))
                    putInt(3)
                    putShort(0); putShort(0); putInt(payStart)
                    putShort(ntResp.size.toShort()); putShort(ntResp.size.toShort()); putInt(ntOff)
                    putShort(0); putShort(0); putInt(payStart)
                    putShort(userUtf16.size.toShort()); putShort(userUtf16.size.toShort()); putInt(payStart)
                    putShort(0); putShort(0); putInt(payStart)
                    putShort(0); putShort(0); putInt(payStart)
                    putInt(0x00080201)
                    put(userUtf16)
                    put(ntResp)
                }.array()
                val ss2Body = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                    .putShort(25).put(0).put(0x03).putInt(0).putInt(0).putShort(88).putShort(ntlmType3.size.toShort()).putLong(0L).array() + ntlmType3
                val ss2Resp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SESSION_SETUP, msgId++, 0, sid, ss2Body, null, dialect)
                assertEquals(0, headerStatus(ss2Resp))
                val signKey = Smb2Crypto.signingKey(sessionKey, dialect)

                val unc = "\\\\127.0.0.1\\games".toByteArray(Charsets.UTF_16LE)
                val tcBody = ByteBuffer.allocate(8 + unc.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 9); putShort(4, (64 + 8).toShort()); putShort(6, unc.size.toShort()); position(8); put(unc)
                }.array()
                val tcResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_TREE_CONNECT, msgId++, 0, sid, tcBody, signKey, dialect)
                assertEquals(0, headerStatus(tcResp))
                val tid = ByteBuffer.wrap(tcResp, 36, 4).order(ByteOrder.LITTLE_ENDIAN).int

                val nameBytes = "temp_doc.bin".toByteArray(Charsets.UTF_16LE)
                val createBody = ByteBuffer.allocate(56 + nameBytes.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57)
                    putInt(24, 0x0013019F)
                    putInt(36, 2) // FILE_CREATE
                    putInt(40, 0x00001000) // FILE_DELETE_ON_CLOSE
                    putShort(44, (64 + 56).toShort())
                    putShort(46, nameBytes.size.toShort())
                    position(56)
                    put(nameBytes)
                }.array()
                val createResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_CREATE, msgId++, tid, sid, createBody, signKey, dialect)
                assertEquals(0, headerStatus(createResp))
                assertTrue(targetFile.isFile)
            }

            val deadline = System.currentTimeMillis() + 2000L
            while (targetFile.exists() && System.currentTimeMillis() < deadline) {
                Thread.sleep(25L)
            }
            assertFalse("FILE_DELETE_ON_CLOSE must delete file when socket disconnects without CMD_CLOSE", targetFile.exists())
        } finally {
            server.stop()
        }
    }

    @Test
    fun smb2CompoundReplyBudgetEnforcesLimitAndPreservesFraming() {
        val shareDir = tmp.newFolder("games_compound_budget")
        File(shareDir, "BIG.BIN").writeBytes(ByteArray(Smb2ServerEngine.MAX_READ) { i -> (i and 0xFF).toByte() })
        val server = Smb2ServerEngine(
            vfs = FileVfsRoot(shareDir, isReadOnly = true),
            key = "smbv3",
            ceiling = Smb2ServerEngine.DIALECT_302,
            shareName = "games",
            port = 0,
            bindIp = "127.0.0.1",
            username = "ps2",
            password = "secret",
            openShare = false
        )
        server.start()
        try {
            Socket("127.0.0.1", server.actualPort).use { sock ->
                sock.soTimeout = 5000
                val out = sock.getOutputStream()
                val inp = sock.getInputStream()
                val dialect = Smb2ServerEngine.DIALECT_302
                var msgId = 0L
                val (sid, tid, signKey) = openSignedTree(out, inp, dialect, { msgId++ }, "ps2", "secret")

                val openName = "BIG.BIN".toByteArray(Charsets.UTF_16LE)
                val openReq = ByteBuffer.allocate(56 + openName.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x00120089); putInt(36, 1)
                    putShort(44, (64 + 56).toShort()); putShort(46, openName.size.toShort())
                    position(56); put(openName)
                }.array()
                val openResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_CREATE, msgId++, tid, sid, openReq, signKey, dialect)
                assertEquals(0, headerStatus(openResp))
                val fid = openResp.copyOfRange(64 + 64, 64 + 80)

                val readReq = ByteBuffer.allocate(48 + 1).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 49); putInt(4, Smb2ServerEngine.MAX_READ); putLong(8, 0L); position(16); put(fid)
                }.array()
                val items = List(5) { Triple(Smb2ServerEngine.CMD_READ, readReq, false) }
                val compResp = sendSmb2Compound(out, inp, items, msgId, tid, sid, signKey, dialect)
                msgId += 5

                val statuses = ArrayList<Int>()
                var off = 0
                while (off + 64 <= compResp.size) {
                    val hdr = ByteBuffer.wrap(compResp, off, 64).slice().order(ByteOrder.LITTLE_ENDIAN)
                    statuses.add(hdr.getInt(8))
                    val next = hdr.getInt(20)
                    if (next <= 0) break
                    off += next
                }
                assertEquals(
                    "compRespSize=${compResp.size} statuses=${statuses.map { "0x%08x".format(it) }}",
                    5,
                    statuses.size
                )
                assertEquals(0, statuses[0])
                assertEquals(0, statuses[1])
                assertEquals(0, statuses[2])
                assertEquals(Smb2ServerEngine.STATUS_INSUFFICIENT_RESOURCES, statuses[3])
                assertEquals(Smb2ServerEngine.STATUS_INSUFFICIENT_RESOURCES, statuses[4])
            }
        } finally {
            server.stop()
        }
    }

    @Test
    fun smb2DeletePendingBlocksCrossConnRenameAndPreservesReplacementFile() {
        val shareDir = tmp.newFolder("games_cross_conn_delete")
        val origFile = File(shareDir, "temp_doc2.bin")
        val movedFile = File(shareDir, "moved_doc2.bin")
        val server = Smb2ServerEngine(
            vfs = FileVfsRoot(shareDir, isReadOnly = false),
            key = "smbv3",
            ceiling = Smb2ServerEngine.DIALECT_302,
            shareName = "games",
            port = 0,
            bindIp = "127.0.0.1",
            username = "ps2",
            password = "secret",
            openShare = false,
            readOnly = false
        )
        server.start()
        try {
            val dialect = Smb2ServerEngine.DIALECT_302
            var midA = 0L
            var midB = 100L
            Socket("127.0.0.1", server.actualPort).use { sockA ->
                sockA.soTimeout = 3000
                val outA = sockA.getOutputStream()
                val inpA = sockA.getInputStream()
                val (sidA, tidA, keyA) = openSignedTree(outA, inpA, dialect, { midA++ }, "ps2", "secret")

                val origBytes = "temp_doc2.bin".toByteArray(Charsets.UTF_16LE)
                val createDelReq = ByteBuffer.allocate(56 + origBytes.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 2); putInt(40, 0x00001000)
                    putShort(44, (64 + 56).toShort()); putShort(46, origBytes.size.toShort())
                    position(56); put(origBytes)
                }.array()
                val createRespA = sendSmb2(outA, inpA, Smb2ServerEngine.CMD_CREATE, midA++, tidA, sidA, createDelReq, keyA, dialect)
                assertEquals(0, headerStatus(createRespA))
                val fidA = createRespA.copyOfRange(64 + 64, 64 + 80)

                Socket("127.0.0.1", server.actualPort).use { sockB ->
                    sockB.soTimeout = 3000
                    val outB = sockB.getOutputStream()
                    val inpB = sockB.getInputStream()
                    val (sidB, tidB, keyB) = openSignedTree(outB, inpB, dialect, { midB++ }, "ps2", "secret")

                    // Opening delete-pending path from Conn B fails with STATUS_DELETE_PENDING.
                    val openReqB = ByteBuffer.allocate(56 + origBytes.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                        putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 3)
                        putShort(44, (64 + 56).toShort()); putShort(46, origBytes.size.toShort())
                        position(56); put(origBytes)
                    }.array()
                    assertEquals(
                        Smb2ServerEngine.STATUS_DELETE_PENDING,
                        headerStatus(sendSmb2(outB, inpB, Smb2ServerEngine.CMD_CREATE, midB++, tidB, sidB, openReqB, keyB, dialect))
                    )

                    // Conn A renames delete-on-close handle to moved_doc2.bin, then Conn B creates a new temp_doc2.bin.
                    val movedBytes = "moved_doc2.bin".toByteArray(Charsets.UTF_16LE)
                    val renamePayload = ByteBuffer.allocate(20 + movedBytes.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                        put(0, 1); putInt(16, movedBytes.size); position(20); put(movedBytes)
                    }.array()
                    val renameReqA = ByteBuffer.allocate(32 + renamePayload.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                        putShort(0, 33); put(2, 1); put(3, 0x0A); putInt(4, renamePayload.size); putShort(8, (64 + 32).toShort())
                        position(16); put(fidA); position(32); put(renamePayload)
                    }.array()
                    assertEquals(0, headerStatus(sendSmb2(outA, inpA, Smb2ServerEngine.CMD_SET_INFO, midA++, tidA, sidA, renameReqA, keyA, dialect)))

                    val createNewB = ByteBuffer.allocate(56 + origBytes.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                        putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 2)
                        putShort(44, (64 + 56).toShort()); putShort(46, origBytes.size.toShort())
                        position(56); put(origBytes)
                    }.array()
                    assertEquals(0, headerStatus(sendSmb2(outB, inpB, Smb2ServerEngine.CMD_CREATE, midB++, tidB, sidB, createNewB, keyB, dialect)))
                    assertTrue(origFile.isFile)
                }
            }

            val deadline = System.currentTimeMillis() + 2000L
            while (movedFile.exists() && System.currentTimeMillis() < deadline) {
                Thread.sleep(25L)
            }
            assertFalse("Renamed delete-on-close file must be deleted when Conn A disconnects", movedFile.exists())
            assertTrue("New file created at original path after rename must survive", origFile.isFile)
        } finally {
            server.stop()
        }
    }

    @Test
    fun smb2CreateOnlyAndRenameDeletePendingHoldEvenWhenStatMisses() {
        val shareDir = tmp.newFolder("games_stat_miss_guards")
        val dvd = File(shareDir, "DVD")
        assertTrue(dvd.mkdirs())
        val createOnlyBytes = "KEEP-CREATE-ONLY".toByteArray(Charsets.US_ASCII)
        val openIfBytes = "KEEP-OPEN-IF".toByteArray(Charsets.US_ASCII)
        val targetBytes = "KEEP-DELETE-PENDING-TARGET".toByteArray(Charsets.US_ASCII)
        val newBytes = "REPLACEMENT-SOURCE".toByteArray(Charsets.US_ASCII)
        val createOnlyFile = File(dvd, "EXISTING.ISO").apply { writeBytes(createOnlyBytes) }
        val openIfFile = File(dvd, "OPENIF.ISO").apply { writeBytes(openIfBytes) }
        val targetFile = File(dvd, "TARGET.ISO").apply { writeBytes(targetBytes) }
        val newFile = File(dvd, "NEW.ISO").apply { writeBytes(newBytes) }

        val delegate = FileVfsRoot(shareDir, isReadOnly = false)
        var missCreateOnlyStat = true
        var missOpenIfStatOnce = true
        var missTargetStat = false
        val flakyVfs = object : VfsRoot {
            override val displayPath: String get() = delegate.displayPath
            override val isReadOnly: Boolean get() = delegate.isReadOnly
            override fun stat(relPath: String): VfsEntry? {
                if (missCreateOnlyStat && relPath.equals("DVD/EXISTING.ISO", ignoreCase = true)) return null
                if (missOpenIfStatOnce && relPath.equals("DVD/OPENIF.ISO", ignoreCase = true)) {
                    missOpenIfStatOnce = false
                    return null
                }
                if (missTargetStat && relPath.equals("DVD/TARGET.ISO", ignoreCase = true)) return null
                return delegate.stat(relPath)
            }
            override fun statForMutation(relPath: String): VfsEntry? {
                if (missCreateOnlyStat && relPath.equals("DVD/EXISTING.ISO", ignoreCase = true)) return null
                if (missTargetStat && relPath.equals("DVD/TARGET.ISO", ignoreCase = true)) return null
                return delegate.statForMutation(relPath)
            }
            override fun list(relDir: String): List<VfsEntry> = delegate.list(relDir)
            override fun openRead(relPath: String): VfsRandomAccess = delegate.openRead(relPath)
            override fun openWrite(
                relPath: String,
                create: Boolean,
                truncate: Boolean,
                createOnly: Boolean
            ): VfsRandomAccess = delegate.openWrite(relPath, create, truncate, createOnly)
            override fun mkdir(relPath: String): Boolean = delegate.mkdir(relPath)
            override fun deleteFile(relPath: String): Boolean = delegate.deleteFile(relPath)
            override fun deleteDirectory(relPath: String): Boolean = delegate.deleteDirectory(relPath)
            override fun rename(
                oldRelPath: String,
                newRelPath: String,
                replaceIfExists: Boolean,
                canReplaceExisting: (VfsEntry) -> Boolean
            ): Boolean = delegate.rename(oldRelPath, newRelPath, replaceIfExists, canReplaceExisting)
            override fun statFs(): VfsFsStats = delegate.statFs()
        }

        val server = Smb2ServerEngine(
            vfs = flakyVfs,
            key = "smbv3",
            ceiling = Smb2ServerEngine.DIALECT_302,
            shareName = "games",
            port = 0,
            bindIp = "127.0.0.1",
            username = "ps2",
            password = "secret",
            openShare = false,
            readOnly = false
        )
        server.start()
        try {
            val dialect = Smb2ServerEngine.DIALECT_302
            var midA = 0L
            var midB = 100L
            Socket("127.0.0.1", server.actualPort).use { sockA ->
                sockA.soTimeout = 3000
                val outA = sockA.getOutputStream()
                val inpA = sockA.getInputStream()
                val (sidA, tidA, keyA) = openSignedTree(outA, inpA, dialect, { midA++ }, "ps2", "secret")

                // 1. FILE_CREATE (disposition 2) must collide and preserve bytes even when stat + statForMutation miss.
                val existingName = "DVD\\EXISTING.ISO".toByteArray(Charsets.UTF_16LE)
                val createOnlyReq = ByteBuffer.allocate(56 + existingName.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 2)
                    putShort(44, (64 + 56).toShort()); putShort(46, existingName.size.toShort())
                    position(56); put(existingName)
                }.array()
                assertEquals(
                    Smb2ServerEngine.STATUS_OBJECT_NAME_COLLISION,
                    headerStatus(sendSmb2(outA, inpA, Smb2ServerEngine.CMD_CREATE, midA++, tidA, sidA, createOnlyReq, keyA, dialect))
                )
                assertArrayEquals(createOnlyBytes, createOnlyFile.readBytes())
                missCreateOnlyStat = false

                // 2. FILE_OPEN_IF (disposition 3) must not truncate an existing file if the precheck stat misses once.
                val openIfName = "DVD\\OPENIF.ISO".toByteArray(Charsets.UTF_16LE)
                val openIfReq = ByteBuffer.allocate(56 + openIfName.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 3)
                    putShort(44, (64 + 56).toShort()); putShort(46, openIfName.size.toShort())
                    position(56); put(openIfName)
                }.array()
                assertEquals(
                    0,
                    headerStatus(sendSmb2(outA, inpA, Smb2ServerEngine.CMD_CREATE, midA++, tidA, sidA, openIfReq, keyA, dialect))
                )
                assertArrayEquals(openIfBytes, openIfFile.readBytes())

                // 3. Conn A marks DVD/TARGET.ISO delete-on-close; Conn B attempts replace-rename while stat misses.
                val targetName = "DVD\\TARGET.ISO".toByteArray(Charsets.UTF_16LE)
                val openTargetReq = ByteBuffer.allocate(56 + targetName.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 1)
                    putShort(44, (64 + 56).toShort()); putShort(46, targetName.size.toShort())
                    position(56); put(targetName)
                }.array()
                val targetResp = sendSmb2(outA, inpA, Smb2ServerEngine.CMD_CREATE, midA++, tidA, sidA, openTargetReq, keyA, dialect)
                assertEquals(0, headerStatus(targetResp))
                val targetFid = targetResp.copyOfRange(64 + 64, 64 + 80)

                val dispReq = ByteBuffer.allocate(33).order(ByteOrder.LITTLE_ENDIAN).apply {
                    putShort(0, 33); put(2, 1); put(3, 0x0D); putInt(4, 1); putShort(8, (64 + 32).toShort())
                    position(16); put(targetFid); put(32, 1)
                }.array()
                assertEquals(0, headerStatus(sendSmb2(outA, inpA, Smb2ServerEngine.CMD_SET_INFO, midA++, tidA, sidA, dispReq, keyA, dialect)))

                missTargetStat = true
                Socket("127.0.0.1", server.actualPort).use { sockB ->
                    sockB.soTimeout = 3000
                    val outB = sockB.getOutputStream()
                    val inpB = sockB.getInputStream()
                    val (sidB, tidB, keyB) = openSignedTree(outB, inpB, dialect, { midB++ }, "ps2", "secret")

                    val newName = "DVD\\NEW.ISO".toByteArray(Charsets.UTF_16LE)
                    val openNewReq = ByteBuffer.allocate(56 + newName.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                        putShort(0, 57); putInt(24, 0x0013019F); putInt(36, 1)
                        putShort(44, (64 + 56).toShort()); putShort(46, newName.size.toShort())
                        position(56); put(newName)
                    }.array()
                    val newResp = sendSmb2(outB, inpB, Smb2ServerEngine.CMD_CREATE, midB++, tidB, sidB, openNewReq, keyB, dialect)
                    assertEquals(0, headerStatus(newResp))
                    val newFid = newResp.copyOfRange(64 + 64, 64 + 80)

                    val renamePayload = ByteBuffer.allocate(20 + targetName.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                        put(0, 1); putInt(16, targetName.size); position(20); put(targetName)
                    }.array()
                    val renameReq = ByteBuffer.allocate(32 + renamePayload.size).order(ByteOrder.LITTLE_ENDIAN).apply {
                        putShort(0, 33); put(2, 1); put(3, 0x0A); putInt(4, renamePayload.size); putShort(8, (64 + 32).toShort())
                        position(16); put(newFid); position(32); put(renamePayload)
                    }.array()
                    assertEquals(
                        Smb2ServerEngine.STATUS_DELETE_PENDING,
                        headerStatus(sendSmb2(outB, inpB, Smb2ServerEngine.CMD_SET_INFO, midB++, tidB, sidB, renameReq, keyB, dialect))
                    )
                    assertArrayEquals(targetBytes, targetFile.readBytes())
                    assertArrayEquals(newBytes, newFile.readBytes())
                }
            }
        } finally {
            server.stop()
        }
    }

    private fun openSignedTree(
        out: OutputStream,
        inp: InputStream,
        dialect: Int,
        nextMid: () -> Long,
        username: String,
        password: String
    ): Triple<Long, Int, ByteArray> {
        val negBody = ByteBuffer.allocate(36 + 2).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(36).putShort(1).putShort(1).putShort(0).putInt(0x04)
            .put(ByteArray(16) { 0x71 }).putLong(0L).putShort(dialect.toShort()).array()
        assertEquals(0, headerStatus(sendSmb2(out, inp, Smb2ServerEngine.CMD_NEGOTIATE, nextMid(), 0, 0L, negBody, null, dialect)))

        val ntlmType1 = "NTLMSSP\u0000".toByteArray(Charsets.US_ASCII) +
            ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
                .putInt(1).putInt(0x60088205.toInt()).putInt(0).putInt(0).putInt(0).putInt(0).array()
        val ss1Body = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(25).put(0).put(0x03).putInt(0).putInt(0).putShort(88).putShort(ntlmType1.size.toShort()).putLong(0L).array() + ntlmType1
        val ss1Resp = sendSmb2(out, inp, Smb2ServerEngine.CMD_SESSION_SETUP, nextMid(), 0, 0L, ss1Body, null, dialect)
        assertEquals(Smb2ServerEngine.STATUS_MORE_PROCESSING_REQUIRED, headerStatus(ss1Resp))
        val sid = ByteBuffer.wrap(ss1Resp, 40, 8).order(ByteOrder.LITTLE_ENDIAN).long
        val cBufOff = ByteBuffer.wrap(ss1Resp, 64 + 4, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
        val cBufLen = ByteBuffer.wrap(ss1Resp, 64 + 6, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
        val chalMsg = ss1Resp.copyOfRange(cBufOff, cBufOff + cBufLen)
        val serverChal = chalMsg.copyOfRange(24, 32)
        val tiLen = ByteBuffer.wrap(chalMsg, 40, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
        val tiOff = ByteBuffer.wrap(chalMsg, 44, 4).order(ByteOrder.LITTLE_ENDIAN).int
        val targetInfo = chalMsg.copyOfRange(tiOff, tiOff + tiLen)

        val clientChal = ByteArray(8) { 0x44 }
        val blob = byteArrayOf(1, 1, 0, 0, 0, 0, 0, 0) + ByteArray(8) + clientChal + ByteArray(4) + targetInfo + ByteArray(4)
        val ntowf = Smb2Crypto.ntowfv2(password, username, "")
        val proof = Smb2Crypto.hmacMd5(ntowf, serverChal + blob)
        val ntResp = proof + blob
        val sessionKey = Smb2Crypto.hmacMd5(ntowf, proof)
        val userUtf16 = username.toByteArray(Charsets.UTF_16LE)
        val payStart = 64
        val ntOff = payStart + userUtf16.size
        val ntlmType3 = ByteBuffer.allocate(64 + userUtf16.size + ntResp.size).order(ByteOrder.LITTLE_ENDIAN).apply {
            put("NTLMSSP\u0000".toByteArray(Charsets.US_ASCII))
            putInt(3)
            putShort(0); putShort(0); putInt(payStart)
            putShort(ntResp.size.toShort()); putShort(ntResp.size.toShort()); putInt(ntOff)
            putShort(0); putShort(0); putInt(payStart)
            putShort(userUtf16.size.toShort()); putShort(userUtf16.size.toShort()); putInt(payStart)
            putShort(0); putShort(0); putInt(payStart)
            putShort(0); putShort(0); putInt(payStart)
            putInt(0x00080201)
            put(userUtf16)
            put(ntResp)
        }.array()
        val ss2Body = ByteBuffer.allocate(24).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(25).put(0).put(0x03).putInt(0).putInt(0).putShort(88).putShort(ntlmType3.size.toShort()).putLong(0L).array() + ntlmType3
        assertEquals(0, headerStatus(sendSmb2(out, inp, Smb2ServerEngine.CMD_SESSION_SETUP, nextMid(), 0, sid, ss2Body, null, dialect)))
        val signKey = Smb2Crypto.signingKey(sessionKey, dialect)

        val unc = "\\\\127.0.0.1\\games".toByteArray(Charsets.UTF_16LE)
        val tcBody = ByteBuffer.allocate(8 + unc.size).order(ByteOrder.LITTLE_ENDIAN).apply {
            putShort(0, 9); putShort(4, (64 + 8).toShort()); putShort(6, unc.size.toShort()); position(8); put(unc)
        }.array()
        val tcResp = sendSmb2(out, inp, Smb2ServerEngine.CMD_TREE_CONNECT, nextMid(), 0, sid, tcBody, signKey, dialect)
        assertEquals(0, headerStatus(tcResp))
        val tid = ByteBuffer.wrap(tcResp, 36, 4).order(ByteOrder.LITTLE_ENDIAN).int
        return Triple(sid, tid, signKey)
    }

    private fun packSmb2Hdr(cmd: Int, mid: Long, tid: Int, sid: Long, flags: Int, nextCmd: Int): ByteArray {
        val h = ByteArray(64)
        h[0] = 0xFE.toByte(); h[1] = 'S'.code.toByte(); h[2] = 'M'.code.toByte(); h[3] = 'B'.code.toByte()
        ByteBuffer.wrap(h, 4, 60).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(64).putShort(1).putInt(0).putShort(cmd.toShort()).putShort(16)
            .putInt(flags).putInt(nextCmd).putLong(mid).putInt(0).putInt(tid).putLong(sid)
        return h
    }

    private fun sendSmb2(
        out: OutputStream,
        inp: InputStream,
        cmd: Int,
        mid: Long,
        tid: Int,
        sid: Long,
        body: ByteArray,
        signKey: ByteArray?,
        dialect: Int
    ): ByteArray {
        var msg = packSmb2Hdr(cmd, mid, tid, sid, if (signKey != null) 0x08 else 0, 0) + body
        if (signKey != null) msg = Smb2Crypto.applySignature(signKey, dialect, msg)
        val frame = ByteArray(4 + msg.size)
        frame[1] = ((msg.size ushr 16) and 0xFF).toByte()
        frame[2] = ((msg.size ushr 8) and 0xFF).toByte()
        frame[3] = (msg.size and 0xFF).toByte()
        System.arraycopy(msg, 0, frame, 4, msg.size)
        out.write(frame); out.flush()
        return readNetbios(inp)
    }

    private fun sendSmb2Compound(
        out: OutputStream,
        inp: InputStream,
        items: List<Triple<Int, ByteArray, Boolean>>,
        baseMid: Long,
        tid: Int,
        sid: Long,
        signKey: ByteArray,
        dialect: Int
    ): ByteArray {
        var full = ByteArray(0)
        for (i in items.indices) {
            val (cmd, body, related) = items[i]
            val last = i == items.size - 1
            val total = 64 + body.size
            val aligned = if (last) total else (total + 7) and 7.inv()
            val pad = aligned - total
            val flags = 0x08 or (if (related) 0x04 else 0)
            var piece = packSmb2Hdr(cmd, baseMid + i, tid, sid, flags, if (last) 0 else aligned) + body + ByteArray(pad)
            piece = Smb2Crypto.applySignature(signKey, dialect, piece)
            full += piece
        }
        val frame = ByteArray(4 + full.size)
        frame[1] = ((full.size ushr 16) and 0xFF).toByte()
        frame[2] = ((full.size ushr 8) and 0xFF).toByte()
        frame[3] = (full.size and 0xFF).toByte()
        System.arraycopy(full, 0, frame, 4, full.size)
        out.write(frame); out.flush()
        return readNetbios(inp)
    }

    private fun readNetbios(inp: InputStream): ByteArray {
        val hdr = readExact(inp, 4)
        val len = ((hdr[1].toInt() and 0xFF) shl 16) or ((hdr[2].toInt() and 0xFF) shl 8) or (hdr[3].toInt() and 0xFF)
        return readExact(inp, len)
    }

    private fun readExact(inp: InputStream, n: Int): ByteArray {
        val buf = ByteArray(n)
        var off = 0
        while (off < n) {
            val k = inp.read(buf, off, n - off)
            if (k < 0) break
            off += k
        }
        return buf
    }

    private fun headerStatus(msg: ByteArray): Int = ByteBuffer.wrap(msg, 8, 4).order(ByteOrder.LITTLE_ENDIAN).int
}
