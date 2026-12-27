package udpfs

import (
	"context"
	"encoding/binary"
	"net"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"

	edgelog "github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/logging"
	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/protocol"
	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/session"
)

// PS2 FIO open flags, as the client sends them.
const (
	fioRead   = 0x0001
	fioWrite  = 0x0002
	fioAppend = 0x0100
	fioCreate = 0x0200
	fioTrunc  = 0x0400
)

// startServerAt brings up a server over the given root so a test can inspect
// what actually landed on disk.
func startServerAt(t *testing.T, root string, readOnly bool) *net.UDPAddr {
	t.Helper()
	server, err := New(Config{
		Root: root, Bind: "127.0.0.1", Port: freeUDPPort(t), DataPort: 0,
		ProtocolMode: session.Pending, PeerTimeout: time.Minute,
		FallbackDelay: 30 * time.Millisecond, ReadOnly: readOnly,
		Log: edgelog.New(discardWriter{}, "text", true, false),
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := server.Listen(); err != nil {
		t.Fatal(err)
	}
	disc, _ := server.Addr()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- server.Serve(ctx) }()
	t.Cleanup(func() {
		cancel()
		select {
		case err := <-done:
			if err != nil {
				t.Errorf("Serve: %v", err)
			}
		case <-time.After(2 * time.Second):
			t.Error("server did not stop")
		}
	})
	return disc
}

// client drives one peer through the discovery handshake and then tracks its
// own request sequence, so each test reads as a sequence of operations rather
// than packet bookkeeping.
type client struct {
	t        *testing.T
	conn     *net.UDPConn
	dataAddr *net.UDPAddr
	seq      uint16
}

func dial(t *testing.T, disc *net.UDPAddr) *client {
	t.Helper()
	conn, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 0})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { conn.Close() })
	if _, err := conn.WriteToUDP(discoveryPacket(0), disc); err != nil {
		t.Fatal(err)
	}
	_, dataAddr := recvPacket(t, conn)
	return &client{t: t, conn: conn, dataAddr: dataAddr}
}

// send transmits one request and returns the server's reply payload,
// acknowledging it so the server's transmit window does not stall.
func (c *client) send(msg []byte) []byte {
	c.t.Helper()
	if _, err := c.conn.WriteToUDP(dataPacket(c.seq, msg), c.dataAddr); err != nil {
		c.t.Fatal(err)
	}
	c.seq++
	h, payload, from := recvDataPayload(c.t, c.conn)
	_, _ = c.conn.WriteToUDP(ackPacket(h.Sequence), from)
	return payload
}

// sendNoReply transmits a request whose only response is a bare ACK, which
// recvDataPayload filters out. Used for non-final write chunks.
func (c *client) sendNoReply(msg []byte) {
	c.t.Helper()
	if _, err := c.conn.WriteToUDP(dataPacket(c.seq, msg), c.dataAddr); err != nil {
		c.t.Fatal(err)
	}
	c.seq++
}

func openMsg(path string, flags uint16, isDir bool) []byte {
	b := make([]byte, 8)
	b[0] = byte(protocol.OpenRequest)
	if isDir {
		b[1] = 1
	}
	binary.LittleEndian.PutUint16(b[2:4], flags)
	return append(b, append([]byte(path), 0)...)
}

func writeReqMsg(handle int32, size uint32, inline []byte) []byte {
	b := make([]byte, 12)
	b[0] = byte(protocol.WriteRequest)
	binary.LittleEndian.PutUint32(b[4:8], uint32(handle))
	binary.LittleEndian.PutUint32(b[8:12], size)
	return append(b, inline...)
}

func writeDataMsg(chunkNr, totalChunks uint16, data []byte) []byte {
	b := make([]byte, 8)
	b[0] = byte(protocol.WriteData)
	binary.LittleEndian.PutUint16(b[2:4], chunkNr)
	binary.LittleEndian.PutUint16(b[4:6], uint16(len(data)))
	binary.LittleEndian.PutUint16(b[6:8], totalChunks)
	return append(b, data...)
}

func closeMsg(handle int32) []byte {
	b := make([]byte, 8)
	b[0] = byte(protocol.CloseRequest)
	binary.LittleEndian.PutUint32(b[4:8], uint32(handle))
	return b
}

// result reads the signed result field shared by OPEN/WRITE_DONE/CLOSE replies.
func result(payload []byte) int32 {
	if len(payload) < 8 {
		return 0
	}
	return int32(binary.LittleEndian.Uint32(payload[4:8]))
}

func openForWriteOK(t *testing.T, c *client, path string, flags uint16) int32 {
	t.Helper()
	reply := c.send(openMsg(path, flags, false))
	if protocol.MessageType(reply[0]) != protocol.OpenReply {
		t.Fatalf("expected OPEN reply, got opcode 0x%02x", reply[0])
	}
	h := result(reply)
	if h <= 0 {
		t.Fatalf("OPEN %q failed with %d (errno %v)", path, h, syscall.Errno(-h))
	}
	return h
}

func TestWriteRefusedWhenServerIsReadOnly(t *testing.T) {
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "save.bin"), []byte("old"), 0o644); err != nil {
		t.Fatal(err)
	}
	c := dial(t, startServerAt(t, root, true))

	reply := c.send(openMsg("save.bin", fioWrite, false))
	if got := result(reply); got != -eACCES {
		t.Fatalf("read-only server allowed write open: got %d, want -EACCES", got)
	}
	// The file on disk must be untouched.
	data, err := os.ReadFile(filepath.Join(root, "save.bin"))
	if err != nil || string(data) != "old" {
		t.Fatalf("file changed on a read-only server: %q %v", data, err)
	}
}

func TestWriteCreatesFileAndStoresBytes(t *testing.T) {
	root := t.TempDir()
	c := dial(t, startServerAt(t, root, false))

	h := openForWriteOK(t, c, "new.sav", fioRead|fioWrite|fioCreate|fioTrunc)
	payload := []byte("PS2 SAVE DATA")
	reply := c.send(writeReqMsg(h, uint32(len(payload)), writeDataMsg(0, 1, payload)))
	if protocol.MessageType(reply[0]) != protocol.WriteDone {
		t.Fatalf("expected WRITE_DONE, got opcode 0x%02x", reply[0])
	}
	if got := result(reply); got != int32(len(payload)) {
		t.Fatalf("WRITE_DONE reported %d bytes, want %d", got, len(payload))
	}
	c.send(closeMsg(h))

	got, err := os.ReadFile(filepath.Join(root, "new.sav"))
	if err != nil {
		t.Fatalf("file was not created: %v", err)
	}
	if string(got) != string(payload) {
		t.Fatalf("on-disk contents %q, want %q", got, payload)
	}
}

func TestWriteAssemblesMultipleChunksInOrder(t *testing.T) {
	root := t.TempDir()
	c := dial(t, startServerAt(t, root, false))

	h := openForWriteOK(t, c, "multi.sav", fioRead|fioWrite|fioCreate|fioTrunc)
	// Three chunks; only the last draws a WRITE_DONE.
	c.sendNoReply(writeReqMsg(h, 9, writeDataMsg(0, 3, []byte("aaa"))))
	c.sendNoReply(writeDataMsg(1, 3, []byte("bbb")))
	reply := c.send(writeDataMsg(2, 3, []byte("ccc")))
	if got := result(reply); got != 9 {
		t.Fatalf("WRITE_DONE reported %d, want 9", got)
	}
	c.send(closeMsg(h))

	got, err := os.ReadFile(filepath.Join(root, "multi.sav"))
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != "aaabbbccc" {
		t.Fatalf("chunks assembled as %q, want %q", got, "aaabbbccc")
	}
}

func TestWriteRejectsOutOfOrderChunk(t *testing.T) {
	root := t.TempDir()
	c := dial(t, startServerAt(t, root, false))

	h := openForWriteOK(t, c, "ooo.sav", fioRead|fioWrite|fioCreate|fioTrunc)
	// Announce three chunks, then skip chunk 1. Concatenating chunk 2 here
	// would silently corrupt the file, so the sequence must be abandoned.
	c.sendNoReply(writeReqMsg(h, 9, writeDataMsg(0, 3, []byte("aaa"))))
	reply := c.send(writeDataMsg(2, 3, []byte("ccc")))
	if got := result(reply); got != -eIO {
		t.Fatalf("out-of-order chunk returned %d, want -EIO", got)
	}
	c.send(closeMsg(h))

	// Nothing partial may have reached the file.
	got, err := os.ReadFile(filepath.Join(root, "ooo.sav"))
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 0 {
		t.Fatalf("aborted write left %q on disk, want empty", got)
	}
}

func TestWriteToCompressedImageIsRefused(t *testing.T) {
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "game.cso"), []byte("CISOxxxx"), 0o644); err != nil {
		t.Fatal(err)
	}
	c := dial(t, startServerAt(t, root, false))

	// The compression layer presents a decompressed view, so a client writing
	// at a decompressed offset would land bytes at the wrong place in the
	// container. Refuse rather than destroy the image.
	reply := c.send(openMsg("game.cso", fioRead|fioWrite, false))
	if got := result(reply); got != -eACCES {
		t.Fatalf("write open on a .cso returned %d, want -EACCES", got)
	}
	data, err := os.ReadFile(filepath.Join(root, "game.cso"))
	if err != nil || string(data) != "CISOxxxx" {
		t.Fatalf("compressed image was modified: %q %v", data, err)
	}
}

func TestWriteOpenWithoutCreateOnMissingFileIsENOENT(t *testing.T) {
	c := dial(t, startServerAt(t, t.TempDir(), false))
	reply := c.send(openMsg("absent.sav", fioRead|fioWrite, false))
	if got := result(reply); got != -eNOENT {
		t.Fatalf("missing file without O_CREAT returned %d, want -ENOENT", got)
	}
}

func TestSecondPeerCannotOpenTheSameFileForWriting(t *testing.T) {
	root := t.TempDir()
	disc := startServerAt(t, root, false)
	first := dial(t, disc)
	second := dial(t, disc)

	h := openForWriteOK(t, first, "shared.sav", fioRead|fioWrite|fioCreate)
	reply := second.send(openMsg("shared.sav", fioRead|fioWrite|fioCreate, false))
	if got := result(reply); got != -eBUSY {
		t.Fatalf("second writer got %d, want -EBUSY", got)
	}
	// Reading the same file concurrently stays allowed.
	if got := result(second.send(openMsg("shared.sav", fioRead, false))); got <= 0 {
		t.Fatalf("concurrent reader was refused with %d", got)
	}
	first.send(closeMsg(h))
}

func TestClosingAWriterReleasesTheFileForOthers(t *testing.T) {
	root := t.TempDir()
	disc := startServerAt(t, root, false)
	first := dial(t, disc)
	second := dial(t, disc)

	h := openForWriteOK(t, first, "handoff.sav", fioRead|fioWrite|fioCreate)
	first.send(closeMsg(h))
	// The reservation must be gone, otherwise one crashed console would lock
	// a save file until the server restarted.
	if got := result(second.send(openMsg("handoff.sav", fioRead|fioWrite, false))); got <= 0 {
		t.Fatalf("file still reserved after close: %d", got)
	}
}

func TestWriteRequestOverCapIsRefused(t *testing.T) {
	root := t.TempDir()
	c := dial(t, startServerAt(t, root, false))

	h := openForWriteOK(t, c, "big.sav", fioRead|fioWrite|fioCreate)
	// A peer announcing a huge write must be refused before the server
	// allocates a buffer for it.
	// preferredTransfer, not the server's resolved cap: the cap is derived from
	// the host's RAM and is never larger than preferredTransfer, so one byte
	// past it is over the limit on every machine this test can run on.
	reply := c.send(writeReqMsg(h, preferredTransfer+1, nil))
	if got := result(reply); got != -eFBIG {
		t.Fatalf("oversized WRITE_REQ returned %d, want -EFBIG", got)
	}
}

func TestWriteToReadOnlyHandleIsRefused(t *testing.T) {
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "ro.sav"), []byte("keep"), 0o644); err != nil {
		t.Fatal(err)
	}
	c := dial(t, startServerAt(t, root, false))

	// Handle opened read-only on a writable server: the access decision is
	// made at OPEN and must not be bypassable by sending WRITE_REQ anyway.
	h := openForWriteOK(t, c, "ro.sav", fioRead)
	reply := c.send(writeReqMsg(h, 4, writeDataMsg(0, 1, []byte("bad!"))))
	if got := result(reply); got != -eACCES {
		t.Fatalf("write on a read-only handle returned %d, want -EACCES", got)
	}
	data, err := os.ReadFile(filepath.Join(root, "ro.sav"))
	if err != nil || string(data) != "keep" {
		t.Fatalf("read-only handle allowed a write: %q %v", data, err)
	}
}

// A write refused at its request starts nothing, and leaves nothing of an
// earlier write armed. The console sends every chunk of a write before it waits
// for WRITE_DONE, so the rest of a refused write still arrives. A write the
// console had given up on partway was still being assembled, and the refused
// write's chunk 1 matched its chunk count: it joined that buffer, the buffer
// was written into the earlier write's file, and a second WRITE_DONE went out
// for the console to take as the answer to its next request.
func TestARefusedWriteTakesNoChunksAfterAnUnfinishedOne(t *testing.T) {
	half := sector('2')[:256]
	for _, tc := range []struct {
		name    string
		request func(readOnly int32) []byte
		chunk   []byte
		want    int32
	}{
		{"WRITE through a read-only handle", func(ro int32) []byte {
			return writeReqMsg(ro, 8, writeDataMsg(0, 2, []byte("1111")))
		}, []byte("2222"), -eACCES},
		{"WRITE to a handle that is not open", func(int32) []byte {
			return writeReqMsg(999, 8, writeDataMsg(0, 2, []byte("1111")))
		}, []byte("2222"), -eBADF},
		{"WRITE declared over the cap", func(int32) []byte {
			return writeReqMsg(1, preferredTransfer+1, writeDataMsg(0, 2, []byte("1111")))
		}, []byte("2222"), -eFBIG},
		{"BWRITE through a read-only handle", func(ro int32) []byte {
			return append(blockMsg(protocol.BWriteRequest, ro, 0, 1), writeDataMsg(0, 2, half)...)
		}, half, -eACCES},
		{"BWRITE to a handle that is not open", func(int32) []byte {
			return append(blockMsg(protocol.BWriteRequest, 999, 0, 1), writeDataMsg(0, 2, half)...)
		}, half, -eBADF},
	} {
		t.Run(tc.name, func(t *testing.T) {
			root := t.TempDir()
			if err := os.WriteFile(filepath.Join(root, "other.bin"), sector('O'), 0o644); err != nil {
				t.Fatal(err)
			}
			c := dial(t, startServerAt(t, root, false))
			h := openForWriteOK(t, c, "save.bin", fioRead|fioWrite|fioCreate|fioTrunc)
			if h != 1 {
				t.Fatalf("save.bin was opened as handle %d; the over-the-cap case writes to handle 1", h)
			}
			ro := result(c.send(openMsg("other.bin", fioRead, false)))
			if ro <= 0 {
				t.Fatalf("OPEN other.bin returned %d", ro)
			}
			// The console gave up on this write after the first of its three chunks.
			c.sendAcked(writeReqMsg(h, 12, writeDataMsg(0, 3, []byte("XXXX"))))

			if got := result(c.send(tc.request(ro))); got != tc.want {
				t.Fatalf("the refused request returned %d, want %d", got, tc.want)
			}
			c.sendNoReply(writeDataMsg(1, 2, tc.chunk))
			reply := c.send(closeMsg(h))
			if protocol.MessageType(reply[0]) != protocol.CloseReply {
				t.Fatalf("the next reply was opcode 0x%02x with result %d, not the CLOSE's: "+
					"the refused write's chunk was taken", reply[0], result(reply))
			}
			if data, err := os.ReadFile(filepath.Join(root, "save.bin")); err != nil || len(data) != 0 {
				t.Fatalf("save.bin holds %q %v, want it empty", data, err)
			}
		})
	}
}

func TestAppendModePreservesExistingBytes(t *testing.T) {
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "log.sav"), []byte("head"), 0o644); err != nil {
		t.Fatal(err)
	}
	c := dial(t, startServerAt(t, root, false))

	h := openForWriteOK(t, c, "log.sav", fioRead|fioWrite|fioAppend)
	if got := result(c.send(writeReqMsg(h, 4, writeDataMsg(0, 1, []byte("tail"))))); got != 4 {
		t.Fatalf("append write returned %d, want 4", got)
	}
	c.send(closeMsg(h))

	got, err := os.ReadFile(filepath.Join(root, "log.sav"))
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != "headtail" {
		t.Fatalf("append produced %q, want %q", got, "headtail")
	}
}

// An OPEN with O_CREAT resolved only the parent of its path, and the open
// then followed a symlink in the last component wherever it pointed. A link
// inside the share to a file outside it let a console truncate and overwrite
// that file, and a dangling link let it create one outside the root.
func TestWriteOpenCannotLeaveTheRootThroughASymlink(t *testing.T) {
	root := t.TempDir()
	outside := t.TempDir()
	secret := filepath.Join(outside, "secret.bin")
	if err := os.WriteFile(secret, []byte("secret"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(secret, filepath.Join(root, "outlink")); err != nil {
		t.Skipf("cannot create a symlink here: %v", err)
	}
	if err := os.Symlink(filepath.Join(outside, "ghost"), filepath.Join(root, "dangling_out")); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "real.sav"), []byte("old"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("real.sav", filepath.Join(root, "link.sav")); err != nil {
		t.Fatal(err)
	}
	c := dial(t, startServerAt(t, root, false))

	for _, flags := range []uint16{
		fioRead | fioWrite | fioCreate | fioTrunc,
		fioRead | fioWrite | fioCreate,
		fioRead | fioWrite,
	} {
		if got := result(c.send(openMsg("outlink", flags, false))); got != -eACCES {
			t.Errorf("OPEN outlink flags %#x returned %d, want -EACCES", flags, got)
		}
	}
	if data, err := os.ReadFile(secret); err != nil || string(data) != "secret" {
		t.Fatalf("a file outside the root was changed through a symlink: %q %v", data, err)
	}
	if got := result(c.send(openMsg("dangling_out", fioRead|fioWrite|fioCreate, false))); got >= 0 {
		t.Errorf("OPEN O_CREAT through a dangling link returned %d, want an error", got)
	}
	if _, err := os.Lstat(filepath.Join(outside, "ghost")); !os.IsNotExist(err) {
		t.Fatalf("a file was created outside the root through a dangling link: %v", err)
	}

	// A link that stays inside the root still works, and writes its target.
	h := openForWriteOK(t, c, "link.sav", fioRead|fioWrite|fioCreate|fioTrunc)
	if got := result(c.send(writeReqMsg(h, 3, writeDataMsg(0, 1, []byte("new"))))); got != 3 {
		t.Fatalf("WRITE through an in-root link returned %d, want 3", got)
	}
	c.send(closeMsg(h))
	if data, err := os.ReadFile(filepath.Join(root, "real.sav")); err != nil || string(data) != "new" {
		t.Fatalf("in-root link target holds %q %v, want %q", data, err, "new")
	}
}

// Each non-final WRITE/BWRITE chunk is already acknowledged by handleData;
// emitting a second ACK inside handleWriteData sends a stale ACK that legacy
// Neutrino accepts as confirming the next chunk.
func TestMultiChunkWritesEmitSingleAckPerChunk(t *testing.T) {
	root := t.TempDir()
	hddPath := filepath.Join(root, "hdd.raw")
	if err := os.WriteFile(hddPath, make([]byte, 8192), 0o644); err != nil {
		t.Fatal(err)
	}
	c := dial(t, startServerAt(t, root, false))

	expectSingleAck := func(msg []byte) {
		t.Helper()
		wantSeq := c.seq
		if _, err := c.conn.WriteToUDP(dataPacket(c.seq, msg), c.dataAddr); err != nil {
			t.Fatal(err)
		}
		c.seq++

		buf := make([]byte, 2048)
		_ = c.conn.SetReadDeadline(time.Now().Add(time.Second))
		n, _, err := c.conn.ReadFromUDP(buf)
		if err != nil {
			t.Fatalf("expected request ACK for seq %d: %v", wantSeq, err)
		}
		_, dh, payload, err := protocol.ParseDataPacket(buf[:n])
		if err != nil || len(payload) != 0 || dh.Flags&protocol.FlagACK == 0 || dh.AckSequence != wantSeq {
			t.Fatalf("expected bare ACK for seq %d, got flags=%#x ack=%d payload=%d err=%v",
				wantSeq, dh.Flags, dh.AckSequence, len(payload), err)
		}

		// No duplicate ACK may arrive for the same chunk.
		_ = c.conn.SetReadDeadline(time.Now().Add(50 * time.Millisecond))
		n, _, err = c.conn.ReadFromUDP(buf)
		if err == nil {
			_, dh2, payload2, _ := protocol.ParseDataPacket(buf[:n])
			t.Fatalf("unexpected duplicate packet after chunk ACK: flags=%#x ack=%d payload=%d",
				dh2.Flags, dh2.AckSequence, len(payload2))
		}
	}

	// 3-chunk BWRITE to a non-zero file handle (ata0=udpfs:/hdd.raw pattern).
	hddHandle := openForWriteOK(t, c, "hdd.raw", fioRead|fioWrite)
	bwriteData := make([]byte, 4096)
	for i := range bwriteData {
		bwriteData[i] = byte((i * 37) & 0xFF)
	}
	expectSingleAck(append(blockMsg(protocol.BWriteRequest, hddHandle, 4, 8),
		writeDataMsg(0, 3, bwriteData[:1392])...))
	expectSingleAck(writeDataMsg(1, 3, bwriteData[1392:2784]))
	reply := c.send(writeDataMsg(2, 3, bwriteData[2784:]))
	if got := result(reply); got != int32(len(bwriteData)) {
		t.Fatalf("file-handle BWRITE returned %d, want %d", got, len(bwriteData))
	}
	c.send(closeMsg(hddHandle))

	onDisk, err := os.ReadFile(hddPath)
	if err != nil {
		t.Fatal(err)
	}
	if string(onDisk[2048:6144]) != string(bwriteData) {
		t.Fatal("multi-chunk file-handle BWRITE did not land exact bytes at sector 4")
	}

	// 2-chunk regular WRITE.
	fileHandle := openForWriteOK(t, c, "multi_ack.sav", fioRead|fioWrite|fioCreate|fioTrunc)
	writeData := make([]byte, 2048)
	for i := range writeData {
		writeData[i] = byte((i * 19) & 0xFF)
	}
	expectSingleAck(writeReqMsg(fileHandle, uint32(len(writeData)), writeDataMsg(0, 2, writeData[:1392])))
	reply = c.send(writeDataMsg(1, 2, writeData[1392:]))
	if got := result(reply); got != int32(len(writeData)) {
		t.Fatalf("multi-chunk WRITE returned %d, want %d", got, len(writeData))
	}
	c.send(closeMsg(fileHandle))

	gotFile, err := os.ReadFile(filepath.Join(root, "multi_ack.sav"))
	if err != nil {
		t.Fatal(err)
	}
	if string(gotFile) != string(writeData) {
		t.Fatal("multi-chunk WRITE did not land exact bytes")
	}
}
