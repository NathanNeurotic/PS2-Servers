package udpfs

import (
	"bytes"
	"io"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/logging"
	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/protocol"
	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/session"
)

func newTestServer(t *testing.T) *Server {
	t.Helper()
	s, err := New(Config{
		Root:             t.TempDir(),
		Log:              logging.New(io.Discard, "text", false, false),
		WindowAckTimeout: 5 * time.Millisecond,
		MaxWindowRetries: 4,
	})
	if err != nil {
		t.Fatalf("New: %v", err)
	}
	return s
}

func TestNackForNextSequenceConfirmsFIN(t *testing.T) {
	s := newTestServer(t)
	for _, fin := range []uint16{0, 4095} {
		st := session.New(&net.UDPAddr{}, session.Standard)
		st.TransmitSequence = protocol.Next(fin)
		st.TransmitAcked = protocol.Previous(fin)
		st.TxBuffer = []session.BufferedPacket{{Sequence: fin, Sent: true}}
		s.handleControl(st, protocol.Header{}, protocol.DataHeader{AckSequence: st.TransmitSequence}, nil)
		if st.TransmitAcked != fin || len(st.TxBuffer) != 0 {
			t.Fatalf("NACK for FIN+1 did not confirm %d", fin)
		}
	}
}

// awaitReply skips what the server repeats and returns the DATA packet with this
// sequence. A server that is stuck repeats for ever, so the wait has its own end.
func (c *client) awaitReply(sequence uint16) []byte {
	c.t.Helper()
	for end := time.Now().Add(2 * time.Second); time.Now().Before(end); {
		h, payload, from := recvDataPayload(c.t, c.conn)
		if h.Sequence == sequence {
			_, _ = c.conn.WriteToUDP(ackPacket(sequence), from)
			return payload
		}
	}
	c.t.Fatalf("the server kept repeating and never sent packet %d", sequence)
	return nil
}

// The ACK of a reply can get lost. What the console sends next must end the wait
// for it: its next request repeats the ACK, and a new loader on the same address
// never had that reply.
func TestLostFinalACKDoesNotHoldUpTheNextRequest(t *testing.T) {
	for name, newLoader := range map[string]bool{"same loader": false, "new loader": true} {
		t.Run(name, func(t *testing.T) {
			_, disc, _ := startTestServer(t, session.Pending)
			c := dial(t, disc)
			c.sendNoReply(openGamePayload())
			reply, _, _ := recvDataPayload(t, c.conn) // not acknowledged

			ack := reply.Sequence
			if newLoader {
				replaceLoader(t, c, disc, 0)
				ack = protocol.Previous(0)
			}
			msg := pad4(append([]byte{byte(protocol.GetStatRequest), 0, 0, 0}, "game.iso\x00"...))
			request := append(protocol.Header{Type: protocol.Data, Sequence: c.seq}.Marshal(), protocol.DataHeader{
				AckSequence: ack, Flags: protocol.FlagACK | protocol.FlagFIN, DataBytes: uint16(len(msg)),
			}.Marshal()...)
			if _, err := c.conn.WriteToUDP(append(request, msg...), c.dataAddr); err != nil {
				t.Fatal(err)
			}
			if got := c.awaitReply(protocol.Next(ack)); got[0] != byte(protocol.GetStatReply) || result(got) != 0 {
				t.Fatalf("GETSTAT after the lost ACK returned %x", got)
			}
		})
	}
}

// The ACK of a request can get lost as well. Its copy is acknowledged again at
// once, not when the reply is through. The reply itself carries no ACK: Neutrino
// 1.8.0 takes a repeated one for the answer to its next request.
func TestRepeatedRequestIsAcknowledgedDuringTheReply(t *testing.T) {
	_, disc, _ := startTestServer(t, session.Pending)
	c := dial(t, disc)
	request := dataPacket(c.seq, openGamePayload())
	for _, name := range []string{"request", "copy"} {
		if _, err := c.conn.WriteToUDP(request, c.dataAddr); err != nil {
			t.Fatal(err)
		}
		end := time.Now().Add(2 * time.Second)
		for acked, replied := false, false; !acked || !replied; {
			if time.Now().After(end) {
				t.Fatalf("%s: acknowledged %v, answered %v", name, acked, replied)
			}
			p, _ := recvPacket(t, c.conn)
			_, dh, payload, err := protocol.ParseDataPacket(p)
			if err != nil {
				t.Fatal(err)
			}
			if len(payload) > 0 && dh.Flags != protocol.FlagFIN {
				t.Fatalf("%s: the reply has flags %d", name, dh.Flags)
			}
			acked = acked || len(payload) == 0
			replied = replied || len(payload) > 0
		}
	}
}

// Neutrino up to 1.8.0 answers a repeated packet with a NACK for the next one it
// expects. When the ACK of a full window got lost, that is all the server hears,
// so it has to count: here no ACK arrives at all.
func TestReadGoesOnWithNACKsAlone(t *testing.T) {
	const sectors = 32
	root := t.TempDir()
	content := bytes.Repeat([]byte("0123456789abcdef"), sectors*DefaultSectorSize/16)
	if err := os.WriteFile(filepath.Join(root, "game.iso"), content, 0o644); err != nil {
		t.Fatal(err)
	}
	c := dial(t, startServerAt(t, root, true))
	handle := openForWriteOK(t, c, "game.iso", fioRead)
	c.sendNoReply(blockMsg(protocol.BReadRequest, handle, 0, sectors))
	var received []byte
	next := uint16(1) // OPEN was answered with sequence zero
	for end := time.Now().Add(3 * time.Second); len(received) < 8+len(content); {
		if time.Now().After(end) {
			t.Fatalf("BREAD stalled before packet %d", next)
		}
		h, payload, from := recvDataPayload(t, c.conn)
		if h.Sequence == next {
			received = append(received, payload...)
			next++
			continue
		}
		nack := append(protocol.Header{Type: protocol.Data}.Marshal(), protocol.DataHeader{AckSequence: next}.Marshal()...)
		if _, err := c.conn.WriteToUDP(nack, from); err != nil {
			t.Fatal(err)
		}
	}
	if result(received) != int32(len(content)) || !bytes.Equal(received[8:], content) {
		t.Fatal("BREAD returned wrong content")
	}
}

// A late copy of an older request gets a NACK. Only the next request, or the first
// one of a new loader, ends the reply that is being sent.
func TestOnlyTheNextRequestEndsTheReply(t *testing.T) {
	discovered := uint16(300)
	for _, c := range []struct {
		name     string
		sequence uint16
		movedOn  bool
		prepare  func(*session.State)
	}{
		{"older request", 5, false, nil},
		{"next request", 8, true, nil},
		{"restart without discovery", 0, true, nil},
		{"one without discovery", 1, false, nil},
		{"new loader after discovery 0", 1, true, func(st *session.State) { st.PendingZeroDiscovery = time.Now() }},
		{"new loader after discovery 300", 301, true, func(st *session.State) { st.PendingDiscoverySequence = &discovered }},
	} {
		t.Run(c.name, func(t *testing.T) {
			s, st := newTestServer(t), session.New(&net.UDPAddr{}, session.Standard)
			st.Streaming, st.ExpectedReceive, st.LastRequestPayload = true, 8, []byte("READ")
			if c.prepare != nil {
				c.prepare(st)
			}
			if !s.handleControl(st, protocol.Header{Sequence: c.sequence}, protocol.DataHeader{}, []byte("OPEN")) {
				t.Fatal("the request did not reach the worker")
			}
			if st.MovedOn != c.movedOn {
				t.Fatalf("MovedOn is %v", st.MovedOn)
			}
		})
	}
}

// A peer that keeps talking (stale ACKs that never cover the target) must
// never exhaust the window budget: liveness resets the quiet run, exactly as
// the reference server and the Python Core behave. Before the liveness reset,
// MaxWindowRetries consecutive timeouts abandoned the transfer even though
// the console was still polling -- the failure behind "transfer aborted after
// ACK retries" on slow or slightly lossy links.
func TestConfirmWindowPeerActivityResetsQuietBudget(t *testing.T) {
	s := newTestServer(t)
	st := session.New(&net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 9699}, session.Standard)
	for seq := uint16(0); seq < 3; seq++ {
		st.TxBuffer = append(st.TxBuffer, session.BufferedPacket{Sequence: seq, Sent: true})
	}
	target := uint16(3)

	done := make(chan bool, 1)
	go func() { done <- s.confirmWindow(st, target) }()

	// Keep the peer alive with non-covering events well past the quiet budget
	// (retries x timeout = 20 ms; pokes run for ~200 ms), then cover the target.
	poke := time.NewTicker(7 * time.Millisecond)
	defer poke.Stop()
	live := time.NewTimer(200 * time.Millisecond)
	defer live.Stop()
	for {
		select {
		case <-poke.C:
			select {
			case st.AckEvents <- session.AckEvent{ACK: true, Sequence: 0}:
			default:
			}
		case <-live.C:
			st.Mu.Lock()
			st.TransmitAcked = target
			st.Mu.Unlock()
			select {
			case st.AckEvents <- session.AckEvent{ACK: true, Sequence: target}:
			default:
			}
		case result := <-done:
			if !result {
				t.Fatal("confirmWindow gave up on a live peer (quiet counter not reset by activity)")
			}
			return
		}
	}
}

// A truly silent peer still aborts, after the bounded quiet budget.
func TestConfirmWindowQuietPeerAborts(t *testing.T) {
	s := newTestServer(t)
	st := session.New(&net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 9699}, session.Standard)
	st.TxBuffer = append(st.TxBuffer, session.BufferedPacket{Sequence: 0, Sent: true})

	start := time.Now()
	if s.confirmWindow(st, 1) {
		t.Fatal("confirmWindow succeeded with a silent peer")
	}
	if elapsed := time.Since(start); elapsed < 4*5*time.Millisecond {
		t.Fatalf("aborted too early (%v): budget not honored", elapsed)
	}
}

// Forward send-window progress (the console ACKed some but not all of the
// window) is also liveness and must reset the quiet run.
func TestConfirmWindowProgressResetsQuietBudget(t *testing.T) {
	s := newTestServer(t)
	st := session.New(&net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 9699}, session.Standard)
	for seq := uint16(0); seq < 4; seq++ {
		st.TxBuffer = append(st.TxBuffer, session.BufferedPacket{Sequence: seq, Sent: true})
	}
	target := uint16(4)

	done := make(chan bool, 1)
	go func() { done <- s.confirmWindow(st, target) }()

	// Repeatedly move the buffer head without ever covering the target: the
	// head moves, so each wait must reset the quiet counter. No AckEvents are
	// injected here -- channel activity resets the quiet run on its own, which
	// would mask a broken progress check and let this test pass with its named
	// behavior removed.
	next := uint16(4)
	prune := time.NewTicker(7 * time.Millisecond)
	defer prune.Stop()
	live := time.NewTimer(200 * time.Millisecond)
	defer live.Stop()
	for {
		select {
		case <-prune.C:
			st.Mu.Lock()
			st.TxBuffer = append(st.TxBuffer[1:], session.BufferedPacket{Sequence: next, Sent: true})
			next++
			st.Mu.Unlock()
		case <-live.C:
			st.Mu.Lock()
			st.TransmitAcked = target
			st.Mu.Unlock()
			select {
			case st.AckEvents <- session.AckEvent{ACK: true, Sequence: target}:
			default:
			}
		case result := <-done:
			if !result {
				t.Fatal("confirmWindow gave up despite forward progress (quiet counter not reset)")
			}
			return
		}
	}
}

// A console that keeps broadcasting sequence-zero discovery mid-reply is
// still alive: both client families poll discovery for the life of a
// transfer, and the reference server resets its retransmit budget on any
// inbound peer packet. The preserved-stream path in handleDiscovery must
// surface that validated packet as ACK-channel activity, or confirmWindow
// can exhaust its quiet budget and abort the reply of a console that never
// stopped talking -- the loop reported in #240.
func TestStreamingDiscoverySignalsPeerActivity(t *testing.T) {
	s := newTestServer(t)
	peer := &net.UDPAddr{IP: net.ParseIP("127.0.0.1"), Port: 9699}

	pkt := discoveryPacket(0)
	h, err := protocol.ParseHeader(pkt)
	if err != nil {
		t.Fatal(err)
	}
	s.handleDiscovery(inbound{packet: pkt, peer: peer, socket: session.DiscoverySocket}, h)
	w := s.getWorker(peer)
	if w == nil {
		t.Fatal("discovery did not create a session")
	}
	st := w.state
	st.Mu.Lock()
	st.Streaming = true
	st.Mu.Unlock()

	// Drain any event the establishing discovery queued, then confirm a
	// preserved-stream discovery registers liveness.
	for {
		select {
		case <-st.AckEvents:
		default:
			goto drained
		}
	}
drained:
	s.handleDiscovery(inbound{packet: pkt, peer: peer, socket: session.DiscoverySocket}, h)
	select {
	case ev := <-st.AckEvents:
		if ev.ACK {
			t.Fatal("discovery must not pose as an ACK covering progress")
		}
	case <-time.After(time.Second):
		t.Fatal("streaming discovery did not signal peer activity")
	}
}
