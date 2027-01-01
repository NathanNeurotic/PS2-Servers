package udpfs

import (
	"bytes"
	"encoding/binary"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/protocol"
	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/session"
)

func TestUnexpectedDataZeroWithoutDiscoveryPreservesFileID(t *testing.T) {
	server, disc, _ := startTestServer(t, session.Pending)
	client, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 0})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	dataAddr := prepareHotStandardSession(t, server, client, disc, 2213)
	gameData := bytes.Repeat([]byte{0x5a}, 1024)
	w := server.getWorker(client.LocalAddr().(*net.UDPAddr))
	w.state.Mu.Lock()
	w.state.Handles[81] = &session.Handle{Reader: bytes.NewReader(gameData)}
	w.state.NextHandle = 82
	w.state.Mu.Unlock()

	if _, err := client.WriteToUDP(dataPacket(0, blockMsg(protocol.BReadRequest, 81, 0, 1)), dataAddr); err != nil {
		t.Fatal(err)
	}
	_, payload, _ := recvDataPayload(t, client)
	if len(payload) < 8+512 || result(payload) != 512 || !bytes.Equal(payload[8:8+512], gameData[:512]) {
		t.Fatalf("DATA-first restart did not preserve FILEID data: %x", payload)
	}
	w.state.Mu.Lock()
	defer w.state.Mu.Unlock()
	if w.state.Handles[81] == nil || !w.state.Handles[81].Inherited {
		t.Fatal("DATA-first restart closed or failed to inherit FILEID")
	}
	if w.state.NextHandle != 82 || w.state.ExpectedReceive != 1 {
		t.Fatalf("restart left next handle %d and expected sequence %d", w.state.NextHandle, w.state.ExpectedReceive)
	}
}

func TestUnexpectedDataZeroWithoutDiscoveryPreservesWritableFileID(t *testing.T) {
	root := t.TempDir()
	path := filepath.Join(root, "vmc.bin")
	if err := os.WriteFile(path, bytes.Repeat([]byte{0x30}, 1024), 0o644); err != nil {
		t.Fatal(err)
	}
	server, disc, _ := startTestServer(t, session.Pending)
	client, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 0})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	dataAddr := prepareHotStandardSession(t, server, client, disc, 9)
	file, err := os.OpenFile(path, os.O_RDWR, 0)
	if err != nil {
		t.Fatal(err)
	}
	w := server.getWorker(client.LocalAddr().(*net.UDPAddr))
	w.state.Mu.Lock()
	w.state.Handles[81] = &session.Handle{Reader: file, Writer: file, Closer: file, RealPath: path}
	w.state.NextHandle = 82
	w.state.Mu.Unlock()

	payload := bytes.Repeat([]byte{0x53}, 512)
	request := append(blockMsg(protocol.BWriteRequest, 81, 0, 1), writeDataMsg(0, 1, payload)...)
	if _, err := client.WriteToUDP(dataPacket(0, request), dataAddr); err != nil {
		t.Fatal(err)
	}
	_, reply, _ := recvDataPayload(t, client)
	if len(reply) < 8 || result(reply) != 512 {
		t.Fatalf("DATA-first writable FILEID BWRITE failed: %x", reply)
	}
	onDisk, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(onDisk[:512], payload) {
		t.Fatal("DATA-first BWRITE did not land through the inherited handle")
	}
}

func TestRediscoveryAfterConfirmedGetStatRestartsAtZero(t *testing.T) {
	_, disc, _ := startTestServer(t, session.Pending)
	c := dial(t, disc)
	msg := append([]byte{byte(protocol.GetStatRequest), 0, 0, 0}, []byte("game.iso\x00")...)
	probe := func(seq uint16) {
		t.Helper()
		if _, err := c.conn.WriteToUDP(dataPacket(seq, msg), c.dataAddr); err != nil {
			t.Fatal(err)
		}
		h, payload, from := recvDataPayload(t, c.conn)
		if h.Sequence != seq || len(payload) < 20 || payload[0] != byte(protocol.GetStatReply) ||
			result(payload) != 0 || binary.LittleEndian.Uint32(payload[16:20]) != 16 {
			t.Fatalf("GETSTAT %d returned sequence %d, payload %x", seq, h.Sequence, payload)
		}
		if _, err := c.conn.WriteToUDP(ackPacket(h.Sequence), from); err != nil {
			t.Fatal(err)
		}
	}
	probe(0)
	if _, err := c.conn.WriteToUDP(discoveryPacket(0), disc); err != nil {
		t.Fatal(err)
	}
	_, c.dataAddr = recvPacket(t, c.conn)
	probe(0)
	probe(1)
}

// A console that was restarted, or lost the connection in its first read, begins
// at sequence zero again, and may ask for the very same thing. It has dropped
// what it got before.
func TestSameFirstRequestAfterRediscoveryIsAnswered(t *testing.T) {
	for _, request := range [][]byte{openGamePayload(), blockMsg(protocol.BReadRequest, 0, 0, 4)} {
		disc, _, img := startBlockServer(t, Config{})
		c := dial(t, disc)
		ask := func() {
			t.Helper()
			if _, err := c.conn.WriteToUDP(dataPacket(0, request), c.dataAddr); err != nil {
				t.Fatal(err)
			}
			h, payload, from := recvDataPayload(t, c.conn)
			for h.Sequence != 0 { // still from the reply before the reconnect
				h, payload, from = recvDataPayload(t, c.conn)
			}
			if _, err := c.conn.WriteToUDP(ackPacket(0), from); err != nil {
				t.Fatal(err)
			}
			if result(payload) < 0 || request[0] == byte(protocol.BReadRequest) && !bytes.HasPrefix(img, payload[8:]) {
				t.Fatalf("request 0x%02x: wrong reply %x", request[0], payload[:8])
			}
		}
		ask()
		if _, err := c.conn.WriteToUDP(discoveryPacket(0), disc); err != nil {
			t.Fatal(err)
		}
		for { // the server answers on another socket: a console asks once it has the INFORM
			packet, _ := recvPacket(t, c.conn)
			if h, err := protocol.ParseHeader(packet); err == nil && h.Type == protocol.Inform {
				break
			}
		}
		ask()
	}
}

// A READ moves the file position, so a retry must not run it again.
func TestBackgroundDiscoveryAndRetryDoNotReadOn(t *testing.T) {
	_, disc, _ := startTestServer(t, session.Pending)
	c := dial(t, disc)
	read := make([]byte, 12)
	read[0] = byte(protocol.ReadRequest)
	binary.LittleEndian.PutUint32(read[4:8], uint32(result(c.send(openGamePayload()))))
	binary.LittleEndian.PutUint32(read[8:12], 4)
	if got := string(c.send(read)[8:12]); got != "0123" {
		t.Fatalf("first READ returned %q", got)
	}
	if _, err := c.conn.WriteToUDP(discoveryPacket(0), disc); err != nil {
		t.Fatal(err)
	}
	recvPacket(t, c.conn)
	// Sequence one could also be the first of a Modulo loader.
	if _, err := c.conn.WriteToUDP(dataPacket(1, read), c.dataAddr); err != nil {
		t.Fatal(err)
	}
	packet, _ := recvPacket(t, c.conn)
	_, dh, payload, err := protocol.ParseDataPacket(packet)
	if err != nil || len(payload) != 0 || dh.Flags&protocol.FlagACK == 0 || dh.AckSequence != 1 {
		t.Fatal("expected a duplicate request ACK")
	}
	if got := string(c.send(read)[8:12]); got != "4567" {
		t.Fatalf("READ after the retry returned %q", got)
	}
}

func TestBackgroundDiscoveryPreservesActiveStream(t *testing.T) {
	for _, sequence := range []uint16{0, 7, 4095} {
		t.Run(fmtSequence(sequence), func(t *testing.T) {
			server, disc, _ := startTestServer(t, session.Standard)
			client, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 0})
			if err != nil {
				t.Fatal(err)
			}
			defer client.Close()
			dataAddr := prepareHotStandardSession(t, server, client, disc, 2213)
			gameData := bytes.Repeat([]byte{0x5a}, 1024)
			w := server.getWorker(client.LocalAddr().(*net.UDPAddr))
			w.state.Mu.Lock()
			w.state.Handles[81] = &session.Handle{Reader: bytes.NewReader(gameData)}
			w.state.NextHandle = 82
			w.state.DiscoverySequence = 11
			w.state.FallbackGeneration = 4
			w.state.TransmitSequence = 9
			w.state.LastActivity = time.Now().Add(-3 * time.Second)
			w.state.Mu.Unlock()

			if _, err := client.WriteToUDP(discoveryPacket(sequence), disc); err != nil {
				t.Fatal(err)
			}
			if packet, _ := recvPacket(t, client); len(packet) < 6 {
				t.Fatal("short discovery reply")
			}

			w.state.Mu.Lock()
			if w.state.Handles[81] == nil || w.state.NextHandle != 82 {
				w.state.Mu.Unlock()
				t.Fatal("background discovery closed FILEID state")
			}
			if w.state.ExpectedReceive != 2213 || w.state.TransmitSequence != 9 ||
				w.state.DiscoverySequence != 11 || w.state.FallbackGeneration != 4 {
				w.state.Mu.Unlock()
				t.Fatal("background discovery reset transport state")
			}
			pending := w.state.PendingZeroDiscovery
			w.state.Mu.Unlock()
			if sequence == 0 && pending.IsZero() {
				t.Fatal("sequence-zero discovery did not retain its handoff marker")
			}
			if sequence != 0 && !pending.IsZero() {
				t.Fatal("nonzero discovery created a handoff marker")
			}

			if _, err := client.WriteToUDP(dataPacket(2213, blockMsg(protocol.BReadRequest, 81, 0, 1)), dataAddr); err != nil {
				t.Fatal(err)
			}
			_, payload, _ := recvDataPayload(t, client)
			if len(payload) < 8+512 || result(payload) != 512 || !bytes.Equal(payload[8:8+512], gameData[:512]) {
				t.Fatalf("read after discovery failed: %x", payload)
			}
		})
	}
}

func TestNonzeroDiscoveryHandoffPreservesFileID(t *testing.T) {
	server, disc, _ := startTestServer(t, session.Pending)
	client, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 0})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	dataAddr := prepareHotStandardSession(t, server, client, disc, 2213)
	gameData := bytes.Repeat([]byte{0x5a}, 1024)
	w := server.getWorker(client.LocalAddr().(*net.UDPAddr))
	w.state.Mu.Lock()
	w.state.Handles[81] = &session.Handle{Reader: bytes.NewReader(gameData)}
	w.state.NextHandle = 82
	w.state.Mu.Unlock()
	if _, err := client.WriteToUDP(discoveryPacket(7), disc); err != nil {
		t.Fatal(err)
	}
	if packet, _ := recvPacket(t, client); len(packet) < 6 {
		t.Fatal("short discovery reply")
	}
	if _, err := client.WriteToUDP(dataPacket(8, blockMsg(protocol.BReadRequest, 81, 0, 1)), dataAddr); err != nil {
		t.Fatal(err)
	}
	_, payload, _ := recvDataPayload(t, client)
	if len(payload) < 8+512 || result(payload) != 512 || !bytes.Equal(payload[8:8+512], gameData[:512]) {
		t.Fatalf("nonzero-discovery replacement did not preserve FILEID data: %x", payload)
	}
	w.state.Mu.Lock()
	defer w.state.Mu.Unlock()
	if w.state.Handles[81] == nil || !w.state.Handles[81].Inherited {
		t.Fatal("replacement closed or failed to inherit FILEID")
	}
	if w.state.Profile != session.Modulo || w.state.ExpectedReceive != 9 {
		t.Fatalf("replacement left profile %v and expected sequence %d", w.state.Profile, w.state.ExpectedReceive)
	}
}

func TestStreamingDiscoveryRefreshesLiveness(t *testing.T) {
	server, disc, _ := startTestServer(t, session.Standard)
	client, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 0})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	prepareHotStandardSession(t, server, client, disc, 2213)
	w := server.getWorker(client.LocalAddr().(*net.UDPAddr))
	w.state.Mu.Lock()
	w.state.LastActivity = time.Now().Add(-2 * time.Minute)
	w.state.Mu.Unlock()

	before := time.Now()
	if _, err := client.WriteToUDP(discoveryPacket(7), disc); err != nil {
		t.Fatal(err)
	}
	if packet, _ := recvPacket(t, client); len(packet) < 6 {
		t.Fatal("short discovery reply")
	}
	w.state.Mu.Lock()
	lastActivity := w.state.LastActivity
	w.state.Mu.Unlock()
	if lastActivity.Before(before) {
		t.Fatalf("streaming discovery left stale activity %v, want at least %v", lastActivity, before)
	}
	server.expireSessions(time.Now())
	if server.getWorker(client.LocalAddr().(*net.UDPAddr)) != w {
		t.Fatal("streaming peer expired after a validated discovery")
	}
}

func fmtSequence(sequence uint16) string {
	if sequence == 0 {
		return "zero"
	}
	if sequence == 4095 {
		return "wrap"
	}
	return "nonzero"
}
