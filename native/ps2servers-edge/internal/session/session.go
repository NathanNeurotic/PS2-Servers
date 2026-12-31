package session

import (
	"io"
	"net"
	"sync"
	"time"
)

type Profile string

const (
	Pending  Profile = "pending"
	Standard Profile = "standard"
	Modulo   Profile = "modulo"
)

type Socket string

const (
	DataSocket      Socket = "data"
	DiscoverySocket Socket = "discovery"
)

type Handle struct {
	Reader    io.ReadSeeker
	Closer    io.Closer
	Directory []DirEntry
	Index     int
	// Writer is non-nil only for a handle opened with write access. For a
	// writable regular file it is the same *os.File as Reader, so read and
	// seek keep working on it unchanged.
	Writer io.Writer
	// RealPath is the resolved on-disk path, retained so closing the handle
	// can release this file's single-writer reservation.
	RealPath string
	// Inherited marks a handle that a loader since replaced on the same
	// endpoint opened. HandOff keeps such handles for the new loader, which
	// may use them by number (FILEID), but it did not open them itself.
	Inherited bool
}

type DirEntry struct {
	Name       string
	SourcePath string
	Mode       uint32
	Size       uint64
	ModTime    time.Time
	// VirtualPath is a client-relative generated CUE/BIN name. DREAD
	// re-resolves it before returning a cached listing entry so a real file
	// created after DOPEN can still take precedence.
	VirtualPath string
}

type AckEvent struct {
	ACK      bool
	Sequence uint16
}

type State struct {
	Mu                       sync.Mutex
	Peer                     *net.UDPAddr
	DiscoverySequence        uint16
	Profile                  Profile
	ResponseSocket           Socket
	ExpectedReceive          uint16
	LastRequestPayload       []byte
	TransmitSequence         uint16
	TransmitAcked            uint16
	LastActivity             time.Time
	FallbackGeneration       uint64
	FallbackSent             bool
	Streaming                bool
	MovedOn                  bool // the console asked for something else than the request being answered
	PendingZeroDiscovery     time.Time
	PendingDiscoverySequence *uint16
	Handles                  map[int32]*Handle
	NextHandle               int32
	TxBuffer                 []BufferedPacket
	AckEvents                chan AckEvent

	// In-flight write assembly. A WriteRequest opens the sequence and the
	// chunks that follow accumulate here until ReceivedChunks reaches
	// TotalChunks, at which point the buffer is written in one call. Held
	// per-peer rather than per-server so two consoles writing at once cannot
	// interleave into each other's buffer.
	WriteActive        bool
	WriteHandle        int32
	WriteBuffer        []byte
	WriteTotalChunks   uint16
	WriteReceivedChunk uint16
	// WriteIsBlock marks a BWRITE: the assembled buffer goes to WriteOffset
	// of the shared block device, or of the file WriteHandle names when that
	// is not the device's handle 0, rather than to a file handle's position.
	// BWRITE and a file write share the same WriteData chunk sequence, so
	// only the destination differs.
	WriteIsBlock bool
	WriteOffset  int64
	// WriteExpectedLen is how many bytes a BWRITE said it would deliver, or 0
	// for a file write, which declares no length up front.
	//
	// It exists because the sector range a BWRITE declares and the byte count
	// the chunk sequence actually delivers are two independent numbers. The
	// range check validates the first; the chunk loop is driven by the client's
	// own totalChunks and is bounded only by maxWriteBytes. Without recording
	// this, a client could declare one in-range sector and then stream
	// megabytes, and the flush would write all of it at the validated offset --
	// past the end of the image, which extends the file.
	WriteExpectedLen int64

	// ReleaseWriter, when set by the server, is called with a handle's
	// RealPath as that handle is closed if it held write access, so the
	// server's single-writer reservation for that file is dropped.
	ReleaseWriter func(realPath string)
}

// ResetWrite abandons any partially assembled write. Called when a write
// sequence completes, errors, or the session is reset, so a stale buffer can
// never be flushed into a later unrelated write.
func (s *State) ResetWrite() {
	s.WriteActive = false
	s.WriteHandle = 0
	s.WriteBuffer = nil
	s.WriteTotalChunks = 0
	s.WriteReceivedChunk = 0
	s.WriteIsBlock = false
	s.WriteOffset = 0
	s.WriteExpectedLen = 0
}

type BufferedPacket struct {
	Sequence uint16
	Bytes    []byte
	Sent     bool
}

func New(peer *net.UDPAddr, forced Profile) *State {
	profile := forced
	if profile == "" {
		profile = Pending
	}
	return &State{
		Peer: peer, Profile: profile, ResponseSocket: DataSocket,
		TransmitAcked: 0x0FFF, LastActivity: time.Now(),
		Handles: make(map[int32]*Handle), NextHandle: 1,
		AckEvents: make(chan AckEvent, 32),
	}
}

func (s *State) Touch() { s.LastActivity = time.Now() }

// ResetTransport returns protocol counters to a clean pre-handshake state
// without closing peer-owned handles or rewinding NextHandle. Neutrino's UDPFS
// FILEID backend intentionally carries an already-open server handle across the
// loader transition, so a confirmed hot same-endpoint handoff needs this
// narrower reset. The caller must hold Mu.
func (s *State) ResetTransport(profile Profile) {
	s.Profile = profile
	s.ResponseSocket = DataSocket
	s.ExpectedReceive = 0
	s.LastRequestPayload = nil
	s.TransmitSequence = 0
	s.TransmitAcked = 0x0FFF
	s.FallbackSent = false
	s.Streaming = false
	s.PendingZeroDiscovery = time.Time{}
	s.PendingDiscoverySequence = nil
	s.TxBuffer = nil
	s.ResetWrite()
	for {
		select {
		case <-s.AckEvents:
		default:
			return
		}
	}
}

// HandOff resets the transport for a loader that took over this peer's
// endpoint while the old loader's stream was live. The old loader's handles
// stay open, as ResetTransport leaves them, and are marked Inherited so that
// TakeOverWriter can tell them from the new loader's own. The caller must
// hold Mu.
func (s *State) HandOff(profile Profile) {
	s.ResetTransport(profile)
	for _, h := range s.Handles {
		h.Inherited = true
	}
}

// TakeOverWriter closes the inherited handles holding realPath open for
// writing, releasing their single-writer reservation, and reports whether
// there were any. It is for the new loader opening that file for writing
// itself, which it would not do while using the old loader's handle. Left
// open, that handle keeps the file reserved for as long as the session
// lasts, so every write OPEN of it, a retried save included, is EBUSY.
func (s *State) TakeOverWriter(realPath string) bool {
	taken := false
	for id, h := range s.Handles {
		if h.Inherited && h.Writer != nil && h.RealPath == realPath {
			s.CloseHandle(id)
			taken = true
		}
	}
	return taken
}

// Reset closes per-peer resources and returns protocol counters to a clean
// pre-handshake state. The caller must hold Mu.
func (s *State) Reset(profile Profile) {
	s.Close()
	s.NextHandle = 1
	s.ResetTransport(profile)
}

// Close closes every file owned by this peer. The caller must serialize access.
func (s *State) Close() {
	for id, h := range s.Handles {
		s.releaseWrite(h)
		if h.Closer != nil {
			_ = h.Closer.Close()
		}
		delete(s.Handles, id)
	}
	s.ResetWrite()
}

// releaseWrite drops a writable handle's single-writer reservation. Routing
// every teardown path through here -- explicit close, session reset, idle
// reap, and server shutdown -- means a peer that vanishes mid-write cannot
// leave a file reserved forever.
func (s *State) releaseWrite(h *Handle) {
	if h == nil || h.Writer == nil || h.RealPath == "" || s.ReleaseWriter == nil {
		return
	}
	s.ReleaseWriter(h.RealPath)
}

// CloseHandle closes one handle and releases anything it held.
func (s *State) CloseHandle(id int32) bool {
	h := s.Handles[id]
	if h == nil {
		return false
	}
	s.releaseWrite(h)
	if h.Closer != nil {
		_ = h.Closer.Close()
	}
	delete(s.Handles, id)
	if s.WriteActive && s.WriteHandle == id {
		s.ResetWrite()
	}
	return true
}
