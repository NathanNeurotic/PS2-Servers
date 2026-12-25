package udpfs

import (
	"bytes"
	"encoding/binary"
	"errors"
	"fmt"
	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/compression"
	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/filesystem"
	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/protocol"
	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/session"
	"io"
	"os"
	"path/filepath"
	"strings"
	"unicode"
	"unicode/utf8"
)

func (s *Server) handleMessage(st *session.State, p []byte) {
	s.logRequest(st, p)
	// Counters are incremented at dispatch so one request counts once,
	// regardless of how a handler exits. WriteData is not counted separately:
	// a write is one operation however many chunks carry it, which is how the
	// Desktop server counts it too.
	// The SESSION summary (sessionRecord) counts the same way; a BREAD/BWRITE
	// is a read/write of the block device, and DREAD is a folder list.
	switch protocol.MessageType(p[0]) {
	case protocol.OpenRequest:
		s.stats.open.Add(1)
		s.sessionRecord(st, "open", 1)
		s.handleOpen(st, p)
	case protocol.CloseRequest:
		s.stats.closeOp.Add(1)
		s.sessionRecord(st, "close", 1)
		s.handleClose(st, p)
	case protocol.ReadRequest:
		s.stats.read.Add(1)
		s.sessionRecord(st, "read", 1)
		s.handleRead(st, p)
	case protocol.WriteRequest:
		s.stats.write.Add(1)
		s.sessionRecord(st, "write", 1)
		s.handleWriteRequest(st, p)
	case protocol.WriteData:
		// The write itself was counted at WRITE_REQUEST; the data packets that
		// follow count nothing, but a long write must not read as idle.
		s.sessionTouch(st)
		s.handleWriteData(st, p)
	case protocol.BReadRequest:
		s.stats.bread.Add(1)
		s.sessionRecord(st, "read", 1)
		s.handleBRead(st, p)
	case protocol.BWriteRequest:
		s.stats.bwrite.Add(1)
		s.sessionRecord(st, "write", 1)
		s.handleBWriteRequest(st, p)
	case protocol.SeekRequest:
		s.stats.lseek.Add(1)
		s.handleSeek(st, p)
	case protocol.DReadRequest:
		s.stats.dread.Add(1)
		s.sessionRecord(st, "list", 1)
		s.handleDRead(st, p)
	case protocol.GetStatRequest:
		s.stats.getstat.Add(1)
		s.handleGetStat(st, p)
	// The SESSION line has no kind for MKDIR, REMOVE or RMDIR, so like
	// GETSTAT they are counted only here, as the Desktop server counts them.
	case protocol.MkdirRequest:
		s.stats.mkdir.Add(1)
		s.handleMkdir(st, p)
	case protocol.RemoveRequest:
		s.stats.remove.Add(1)
		s.handleRemove(st, p)
	case protocol.RmdirRequest:
		s.stats.rmdir.Add(1)
		s.handleRmdir(st, p)
	default:
		s.cfg.Log.Debug("unknown UDPFS opcode", map[string]any{"peer": st.Peer, "opcode": p[0]})
	}
}

// logRequest emits only decoded request metadata. In particular, READ logs the
// handle and requested byte count, never returned file data, and OPEN includes
// a path only when it is valid UTF-8 without log-control characters.
func (s *Server) logRequest(st *session.State, p []byte) {
	if !s.cfg.Log.Verbose || len(p) == 0 {
		return
	}
	opcode := protocol.MessageType(p[0])
	fields := map[string]any{"peer": inboundPeerString(st.Peer), "opcode": p[0]}
	switch opcode {
	case protocol.OpenRequest:
		fields["operation"] = "OPEN"
		if len(p) >= 8 {
			fields["is_dir"] = p[1] != 0
			fields["flags"] = binary.LittleEndian.Uint16(p[2:4])
			if path, err := cString(p[8:]); err == nil {
				if safe, ok := safePathForLog(path); ok {
					fields["path"] = safe
				} else {
					fields["path_omitted"] = true
				}
			}
		}
	case protocol.CloseRequest:
		fields["operation"] = "CLOSE"
	case protocol.ReadRequest:
		fields["operation"] = "READ"
		if len(p) >= 12 {
			fields["handle"] = int32(binary.LittleEndian.Uint32(p[4:8]))
			fields["size"] = binary.LittleEndian.Uint32(p[8:12])
		}
	case protocol.WriteRequest:
		fields["operation"] = "WRITE"
	case protocol.WriteData:
		fields["operation"] = "WRITE_DATA"
	case protocol.BReadRequest:
		fields["operation"] = "BREAD"
	case protocol.BWriteRequest:
		fields["operation"] = "BWRITE"
	case protocol.SeekRequest:
		fields["operation"] = "LSEEK"
	case protocol.DReadRequest:
		fields["operation"] = "DREAD"
	case protocol.GetStatRequest:
		fields["operation"] = "GETSTAT"
	case protocol.MkdirRequest, protocol.RemoveRequest, protocol.RmdirRequest:
		fields["operation"] = pathOpName(opcode)
		if len(p) >= 4 {
			if opcode == protocol.MkdirRequest {
				fields["mode"] = binary.LittleEndian.Uint16(p[2:4])
			}
			if path, err := cString(p[4:]); err == nil {
				if safe, ok := safePathForLog(path); ok {
					fields["path"] = safe
				} else {
					fields["path_omitted"] = true
				}
			}
		}
	default:
		fields["operation"] = "UNKNOWN"
	}
	s.cfg.Log.Debug("UDPFS request", fields)
}

func safePathForLog(path string) (string, bool) {
	if !utf8.ValidString(path) {
		return "", false
	}
	for _, r := range path {
		if unicode.IsControl(r) || unicode.In(r, unicode.Cf, unicode.Zl, unicode.Zp) {
			return "", false
		}
	}
	const maxRunes = 256
	if utf8.RuneCountInString(path) > maxRunes {
		runes := []rune(path)
		path = string(runes[:maxRunes]) + "..."
	}
	return path, true
}

func cString(b []byte) (string, error) {
	if idx := bytes.IndexByte(b, 0); idx >= 0 {
		b = b[:idx]
	}
	if len(b) > maxPathBytes {
		return "", fmt.Errorf("path too long")
	}
	return string(b), nil
}
func compressedImageExtensions() []string {
	extensions := []string{".cso", ".ciso", ".zso", ".ziso"}
	if compression.CHDAvailable {
		extensions = append(extensions, ".chd")
	}
	return extensions
}

func hasCompressedImageExtension(name string) bool {
	lower := strings.ToLower(name)
	for _, ext := range compressedImageExtensions() {
		if strings.HasSuffix(lower, ext) {
			return true
		}
	}
	return false
}

func (s *Server) resolveImagePath(client string) (string, bool, error) {
	if s.root == nil {
		return "", false, os.ErrNotExist
	}
	p, err := s.root.Resolve(client, false)
	if err == nil {
		return p, false, nil
	}
	if !errors.Is(err, os.ErrNotExist) {
		return "", false, err
	}
	if !s.compressedSiblingsEnabled() || !strings.HasSuffix(strings.ToLower(client), ".iso") {
		return "", false, err
	}
	base := client[:len(client)-4]
	if hasCompressedImageExtension(base) {
		candidate, er := s.root.Resolve(base, false)
		if er != nil {
			return "", false, er
		}
		return candidate, true, nil
	}
	first := ""
	for _, ext := range compressedImageExtensions() {
		candidate, er := s.root.Resolve(base+ext, false)
		if er != nil {
			continue
		}
		if first == "" {
			first = candidate
		}
		if _, err := compression.SizeOf(candidate); err == nil {
			return candidate, true, nil
		}
	}
	if first != "" {
		return first, true, nil
	}
	return "", false, err
}

func (s *Server) resolveVirtualCD(client string) (*compression.VirtualCDFile, error) {
	if s.root == nil || !s.compressedSiblingsEnabled() || !compression.CHDAvailable {
		return nil, nil
	}
	ext := strings.ToLower(filepath.Ext(client))
	if ext != ".cue" && ext != ".bin" {
		return nil, nil
	}
	if _, err := s.root.Resolve(client, false); err == nil {
		return nil, nil // a real entry always wins
	} else if !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	path, err := s.root.Resolve(client, true)
	if err != nil {
		return nil, err
	}
	return compression.FindVirtualCD(path)
}

func (s *Server) prepareDirectory(clientDir, realDir string, entries []session.DirEntry) []session.DirEntry {
	realNames := make(map[string]struct{}, len(entries))
	names := make([]string, 0, len(entries))
	sources := make(map[string]session.DirEntry, len(entries))
	for _, entry := range entries {
		realNames[entry.Name] = struct{}{}
		names = append(names, entry.Name)
		sources[filepath.Clean(entry.SourcePath)] = entry
	}
	out := make([]session.DirEntry, 0, len(entries))
	for _, entry := range entries {
		if !s.compressedSiblingsEnabled() || !hasCompressedImageExtension(entry.Name) {
			out = append(out, entry)
			continue
		}
		alias := entry.Name + ".iso"
		if _, exists := realNames[alias]; exists || len(alias) > 255 {
			continue
		}
		size, err := compression.SizeOf(entry.SourcePath)
		if err != nil {
			continue
		}
		entry.Name = alias
		entry.Size = uint64(size)
		out = append(out, entry)
	}
	if s.compressedSiblingsEnabled() {
		for _, view := range compression.ListVirtualCD(realDir, names) {
			source, ok := sources[filepath.Clean(view.SourcePath)]
			if !ok {
				continue
			}
			entry := source
			entry.Name = view.Name
			entry.Size = uint64(view.Size)
			entry.VirtualPath = filepath.ToSlash(filepath.Join(clientDir, view.Name))
			out = append(out, entry)
		}
	}
	return out
}

func (s *Server) handleOpen(st *session.State, p []byte) {
	if len(p) < 8 {
		s.sendOpen(st, -eINVAL, 0, 0)
		return
	}
	isDir := p[1] != 0
	flags := binary.LittleEndian.Uint16(p[2:4])
	path, err := cString(p[8:])
	if err != nil {
		s.sendOpen(st, -eNAMETOOLONG, 0, 0)
		return
	}
	// PS2 FIO access bits: 0x01 read, 0x02 write, 0x03 read+write.
	wantWrite := flags&0x02 != 0
	if wantWrite && s.cfg.ReadOnly {
		s.sendOpen(st, -eACCES, 0, 0)
		return
	}
	if len(st.Handles) >= maxHandles {
		s.sendOpen(st, -eMFILE, 0, 0)
		return
	}
	id := st.NextHandle
	st.NextHandle++
	if isDir {
		if s.root == nil {
			s.sendOpen(st, -eNOENT, 0, 0)
			return
		}
		entries, err := s.root.List(path)
		if err != nil {
			s.sendOpen(st, errno(err), 0, 0)
			return
		}
		realDir, err := s.root.Resolve(path, false)
		if err != nil {
			s.sendOpen(st, errno(err), 0, 0)
			return
		}
		st.Handles[id] = &session.Handle{Directory: s.prepareDirectory(path, realDir, entries)}
		s.sendOpen(st, id, 0x1000, 0)
		return
	}
	if wantWrite {
		s.openForWrite(st, id, path, flags)
		return
	}
	if view, err := s.resolveVirtualCD(path); err != nil {
		s.sendOpen(st, errno(err), 0, 0)
		return
	} else if view != nil {
		reader, closer, err := view.OpenCached(s.cfg.CompressionCache)
		if err != nil {
			s.sendOpen(st, errno(err), 0, 0)
			return
		}
		st.Handles[id] = &session.Handle{Reader: reader, Closer: closer}
		s.sendOpen(st, id, 0x2000, uint64(view.Size))
		return
	}
	real, decompress, err := s.resolveImagePath(path)
	if err != nil {
		s.sendOpen(st, errno(err), 0, 0)
		return
	}
	img, err := s.openImage(real, decompress)
	if err != nil {
		s.sendOpen(st, errno(err), 0, 0)
		return
	}
	st.Handles[id] = &session.Handle{Reader: img, Closer: img}
	s.sendOpen(st, id, 0x2000, uint64(img.Size()))
}

// openForWrite handles an OPEN carrying the write access bit.
//
// Writes deliberately never go through the compression layer: the CSO/ZSO
// readers present a decompressed view, so a client writing at a decompressed
// offset would land bytes at the wrong place in the container and destroy the
// image. A write to a compressed file is refused outright, and a compressed
// sibling is never substituted for a missing .iso the way the read path does.
func (s *Server) openForWrite(st *session.State, id int32, path string, flags uint16) {
	if s.root == nil {
		s.sendOpen(st, -eNOENT, 0, 0)
		return
	}
	if view, err := s.resolveVirtualCD(path); err != nil {
		s.sendOpen(st, errno(err), 0, 0)
		return
	} else if view != nil {
		s.cfg.Log.Warn("refusing write to virtual CD CHD view", map[string]any{"peer": st.Peer, "path": path})
		s.sendOpen(st, -eACCES, 0, 0)
		return
	}
	create := flags&0x0200 != 0
	truncate := flags&0x0400 != 0
	appendMode := flags&0x0100 != 0

	if isCompressedName(path) {
		s.cfg.Log.Warn("refusing write to compressed image", map[string]any{"peer": st.Peer, "path": path})
		s.sendOpen(st, -eACCES, 0, 0)
		return
	}
	real, err := s.root.Resolve(path, create)
	if err != nil {
		s.sendOpen(st, errno(err), 0, 0)
		return
	}
	// Resolve(allowMissing) permits a path that does not exist yet; without
	// O_CREAT that is still ENOENT rather than an implicit create.
	if _, statErr := os.Stat(real); statErr != nil {
		if !os.IsNotExist(statErr) {
			s.sendOpen(st, errno(statErr), 0, 0)
			return
		}
		if !create {
			s.sendOpen(st, -eNOENT, 0, 0)
			return
		}
	}
	mode := os.O_RDWR
	if create {
		mode |= os.O_CREATE
	}
	if truncate {
		mode |= os.O_TRUNC
	}
	if appendMode {
		mode |= os.O_APPEND
	}
	if !s.reserveWriter(real) {
		// Held by a handle a replaced loader on this endpoint left open, the
		// file passes to the new loader: a save it retries after taking over
		// from that loader would otherwise be refused for the whole session.
		if !st.TakeOverWriter(real) || !s.reserveWriter(real) {
			s.cfg.Log.Warn("file already open for writing by another peer", map[string]any{"peer": st.Peer, "path": path})
			s.sendOpen(st, -eBUSY, 0, 0)
			return
		}
		s.cfg.Log.Info("write OPEN took the file over from a replaced loader's handle", s.pathLogFields(st, path))
	}
	f, err := os.OpenFile(real, mode, 0o644)
	if err != nil {
		s.releaseWriter(real)
		s.sendOpen(st, errno(err), 0, 0)
		return
	}
	size := int64(0)
	if info, err := f.Stat(); err == nil {
		size = info.Size()
	}
	// *os.File is both ReadSeeker and Writer, so read and seek on this handle
	// keep working through the existing paths.
	st.Handles[id] = &session.Handle{Reader: f, Writer: f, Closer: f, RealPath: real}
	s.cfg.Log.Debug("OPEN for write", map[string]any{"peer": st.Peer, "path": path, "handle": id})
	s.sendOpen(st, id, 0x2000, uint64(size))
}

func isCompressedName(name string) bool {
	lower := strings.ToLower(name)
	for _, ext := range []string{".cso", ".ciso", ".zso", ".ziso", ".chd"} {
		if strings.HasSuffix(lower, ext) {
			return true
		}
	}
	return false
}
func (s *Server) sendOpen(st *session.State, result int32, mode uint32, size uint64) {
	b := make([]byte, 36)
	b[0] = byte(protocol.OpenReply)
	binary.LittleEndian.PutUint32(b[4:], uint32(result))
	binary.LittleEndian.PutUint32(b[8:], mode)
	binary.LittleEndian.PutUint32(b[12:], uint32(size))
	binary.LittleEndian.PutUint32(b[16:], uint32(size>>32))
	s.sendSimple(st, b)
}
func (s *Server) handleClose(st *session.State, p []byte) {
	if len(p) < 8 {
		s.sendSimple(st, result8(protocol.CloseReply, -eINVAL))
		return
	}
	id := int32(binary.LittleEndian.Uint32(p[4:8]))
	if id == blockHandle {
		s.sendSimple(st, result8(protocol.CloseReply, 0))
		return
	}
	// CloseHandle also drops any single-writer reservation and discards a
	// partially assembled write aimed at this handle.
	if !st.CloseHandle(id) {
		s.sendSimple(st, result8(protocol.CloseReply, -eBADF))
		return
	}
	s.sendSimple(st, result8(protocol.CloseReply, 0))
}
func (s *Server) handleRead(st *session.State, p []byte) {
	if len(p) < 12 {
		s.sendTransfer(st, result8(protocol.ResultReply, -eINVAL), nil)
		return
	}
	id := int32(binary.LittleEndian.Uint32(p[4:8]))
	size := binary.LittleEndian.Uint32(p[8:12])
	// transferCap, not a private 64 KiB constant.
	//
	// The old ceiling here was 64 KiB while BREAD and assembled writes used
	// transferCap, so READ alone had a limit an order of magnitude tighter than
	// everything else -- and it was never exercised against a large read,
	// because the conformance probe's fixture is deliberately one packet.
	// udpfs_server/multiclient_selftest.py reads a 200,000-byte file in a single
	// READ and the Python server serves it, so 64 KiB refused a request a real
	// in-tree client makes. That server is the one validated against consoles;
	// where the two disagree, it is right.
	if int64(size) > s.transferCap {
		s.cfg.Log.Warn("READ refused, size over cap", map[string]any{
			"peer": st.Peer, "size": size, "cap": s.transferCap})
		s.sendTransfer(st, result8(protocol.ResultReply, -eINVAL), nil)
		return
	}
	h := st.Handles[id]
	if h == nil || h.Reader == nil {
		s.sendTransfer(st, result8(protocol.ResultReply, -eBADF), nil)
		return
	}
	buf := make([]byte, size)
	n, err := io.ReadFull(h.Reader, buf)
	if err == io.ErrUnexpectedEOF {
		err = nil
	}
	if err != nil && err != io.EOF {
		s.sendTransfer(st, result8(protocol.ResultReply, errno(err)), nil)
		return
	}
	s.stats.bytesRead.Add(int64(n))
	s.sendTransfer(st, result8(protocol.ResultReply, int32(n)), buf[:n])
}

// preferredTransfer caps one assembled write and one BREAD on a machine with
// memory to spare. The WRITE_REQ size field is 32-bit and the BREAD sector
// count is 16-bit, so without a ceiling a peer could announce 4 GiB, or ask
// for 65535 sectors, and make the server buffer it before a single byte is
// validated. 8 MiB is far above any real PS2 transfer (saves are kilobytes)
// while keeping the worst case per peer bounded.
//
// It is the ceiling, not the answer: Server.transferCap is this value or the
// smaller one the machine's RAM implies, because the write buffer is reserved
// eagerly from the declared size and 8 MiB is a quarter of a 32 MB router.
// See internal/memory.
const preferredTransfer = 8 << 20

// handleWriteRequest begins a write: handle plus total byte count, optionally
// with the first WRITE_DATA chunk appended inline to the same datagram.
func (s *Server) handleWriteRequest(st *session.State, p []byte) {
	// Whatever write came before is over, also when this one is refused. The
	// console sends every chunk before it waits for WRITE_DONE, so the rest of
	// a refused write still arrives, and a write it gave up on partway would
	// otherwise still be armed to take them.
	st.ResetWrite()
	if len(p) < 12 {
		s.sendWriteDone(st, -eINVAL)
		return
	}
	id := int32(binary.LittleEndian.Uint32(p[4:8]))
	size := binary.LittleEndian.Uint32(p[8:12])
	if s.cfg.ReadOnly {
		s.cfg.Log.Debug("WRITE refused, server is read-only", map[string]any{"peer": st.Peer, "handle": id})
		s.sendWriteDone(st, -eACCES)
		return
	}
	// int64(size), not a narrowing of the cap: size is the 32-bit field off the
	// wire and int is 32-bit on the MIPS routers this ships to, so comparing in
	// int would be the one platform where the check could wrap.
	if int64(size) > s.transferCap {
		s.cfg.Log.Warn("WRITE refused, size over cap", map[string]any{"peer": st.Peer, "size": size, "cap": s.transferCap})
		s.sendWriteDone(st, -eFBIG)
		return
	}
	h := st.Handles[id]
	if h == nil || h.Directory != nil {
		s.sendWriteDone(st, -eBADF)
		return
	}
	// A handle opened read-only must not become writable just because the
	// client asked; the access check belongs at OPEN and is enforced again here.
	if h.Writer == nil {
		s.sendWriteDone(st, -eACCES)
		return
	}
	st.WriteActive = true
	st.WriteHandle = id
	st.WriteBuffer = make([]byte, 0, size)
	st.WriteTotalChunks = 0
	st.WriteReceivedChunk = 0
	if len(p) > 12 {
		s.handleWriteData(st, p[12:])
		return
	}
	s.sendACK(st, true)
}

// handleWriteData accumulates one chunk. msg starts at the WRITE_DATA type
// byte, matching how the reference server parses both the standalone and the
// inline form.
func (s *Server) handleWriteData(st *session.State, msg []byte) {
	if len(msg) < 8 {
		s.sendACK(st, true)
		return
	}
	chunkNr := binary.LittleEndian.Uint16(msg[2:4])
	chunkSize := binary.LittleEndian.Uint16(msg[4:6])
	totalChunks := binary.LittleEndian.Uint16(msg[6:8])
	if !st.WriteActive {
		// Chunk with no WRITE_REQ in front of it: ignore rather than write
		// somewhere arbitrary.
		s.sendACK(st, true)
		return
	}
	body := msg[8:]
	if int(chunkSize) > len(body) {
		chunkSize = uint16(len(body))
	}
	if chunkNr != st.WriteReceivedChunk {
		// Out-of-order chunk. Concatenating it would silently corrupt the
		// file, so drop the whole sequence and let the client retry.
		s.cfg.Log.Warn("WRITE chunk out of order", map[string]any{
			"peer": st.Peer, "expected": st.WriteReceivedChunk, "got": chunkNr})
		st.ResetWrite()
		s.sendWriteDone(st, -eIO)
		return
	}
	if int64(len(st.WriteBuffer))+int64(chunkSize) > s.transferCap {
		st.ResetWrite()
		s.sendWriteDone(st, -eFBIG)
		return
	}
	// A BWRITE declared its length up front, so stop the moment the chunks
	// exceed it rather than buffering to maxWriteBytes first. completeBlockWrite
	// would reject the result anyway; refusing here means a client that declares
	// one sector cannot make the server hold 8 MiB on its behalf.
	if st.WriteExpectedLen > 0 &&
		int64(len(st.WriteBuffer))+int64(chunkSize) > st.WriteExpectedLen {
		s.cfg.Log.Warn("BWRITE overran its declared length", map[string]any{
			"peer": st.Peer, "declared": st.WriteExpectedLen})
		st.ResetWrite()
		s.sendWriteDone(st, -eINVAL)
		return
	}
	st.WriteBuffer = append(st.WriteBuffer, body[:chunkSize]...)
	st.WriteTotalChunks = totalChunks
	st.WriteReceivedChunk++
	if totalChunks == 0 || st.WriteReceivedChunk < totalChunks {
		s.sendACK(st, true)
		return
	}
	s.completeWrite(st)
}

// completeWrite flushes the assembled buffer to the handle in one call.
func (s *Server) completeWrite(st *session.State) {
	id := st.WriteHandle
	buf := st.WriteBuffer
	isBlock := st.WriteIsBlock
	offset := st.WriteOffset
	expected := st.WriteExpectedLen
	st.ResetWrite()
	if isBlock {
		s.completeBlockWrite(st, id, buf, offset, expected)
		return
	}
	h := st.Handles[id]
	if h == nil || h.Writer == nil {
		s.sendWriteDone(st, -eBADF)
		return
	}
	n, err := h.Writer.Write(buf)
	if err != nil {
		s.cfg.Log.Warn("WRITE failed", map[string]any{"peer": st.Peer, "handle": id, "error": err.Error()})
		s.sendWriteDone(st, errno(err))
		return
	}
	// Push to the OS now. A console yanked mid-session is the normal way this
	// server loses a peer, and an unflushed save is a lost save.
	if f, ok := h.Writer.(*os.File); ok {
		if err := f.Sync(); err != nil {
			s.cfg.Log.Warn("WRITE sync failed", map[string]any{"peer": st.Peer, "handle": id, "error": err.Error()})
			s.sendWriteDone(st, errno(err))
			return
		}
	}
	s.stats.bytesWritten.Add(int64(n))
	s.cfg.Log.Debug("WRITE ok", map[string]any{"peer": st.Peer, "handle": id, "bytes": n})
	s.sendWriteDone(st, int32(n))
}

func (s *Server) sendWriteDone(st *session.State, result int32) {
	b := make([]byte, 8)
	b[0] = byte(protocol.WriteDone)
	binary.LittleEndian.PutUint32(b[4:], uint32(result))
	s.sendSimple(st, b)
}

func (s *Server) handleSeek(st *session.State, p []byte) {
	if len(p) < 16 {
		s.sendSeek(st, -int64(eINVAL))
		return
	}
	whence := int(p[1])
	id := int32(binary.LittleEndian.Uint32(p[4:8]))
	lo := uint64(binary.LittleEndian.Uint32(p[8:12]))
	hi := uint64(binary.LittleEndian.Uint32(p[12:16]))
	off := int64(lo | hi<<32)
	h := st.Handles[id]
	if h == nil || h.Reader == nil {
		s.sendSeek(st, -int64(eBADF))
		return
	}
	pos, err := h.Reader.Seek(off, whence)
	if err != nil {
		s.sendSeek(st, int64(errno(err)))
		return
	}
	s.sendSeek(st, pos)
}
func (s *Server) sendSeek(st *session.State, pos int64) {
	b := make([]byte, 12)
	b[0] = byte(protocol.SeekReply)
	binary.LittleEndian.PutUint64(b[4:], uint64(pos))
	s.sendSimple(st, b)
}
func (s *Server) handleDRead(st *session.State, p []byte) {
	if len(p) < 8 {
		s.sendDRead(st, -eINVAL, session.DirEntry{})
		return
	}
	id := int32(binary.LittleEndian.Uint32(p[4:8]))
	h := st.Handles[id]
	if h == nil || h.Directory == nil {
		s.sendDRead(st, -eBADF, session.DirEntry{})
		return
	}
	for h.Index < len(h.Directory) {
		entry := h.Directory[h.Index]
		h.Index++
		if entry.VirtualPath != "" {
			if _, err := s.root.Resolve(entry.VirtualPath, false); err == nil {
				continue
			}
		}
		s.sendDRead(st, 1, entry)
		return
	}
	s.sendDRead(st, 0, session.DirEntry{})
}
func (s *Server) sendDRead(st *session.State, result int32, e session.DirEntry) {
	name := []byte(e.Name)
	if len(name) > 255 {
		name = name[:255]
	}
	b := make([]byte, 48)
	b[0] = byte(protocol.DReadReply)
	binary.LittleEndian.PutUint16(b[2:], uint16(len(name)))
	binary.LittleEndian.PutUint32(b[4:], uint32(result))
	binary.LittleEndian.PutUint32(b[8:], e.Mode)
	binary.LittleEndian.PutUint32(b[16:], uint32(e.Size))
	binary.LittleEndian.PutUint32(b[20:], uint32(e.Size>>32))
	if result > 0 {
		b = append(b, name...)
		b = append(b, 0)
		b = pad4(b)
	}
	s.sendSimple(st, b)
}
func (s *Server) handleGetStat(st *session.State, p []byte) {
	if len(p) < 4 {
		s.sendGetStat(st, -eINVAL, 0, 0)
		return
	}
	path, err := cString(p[4:])
	if err != nil {
		s.sendGetStat(st, -eNAMETOOLONG, 0, 0)
		return
	}
	if path == "" && s.blockDev != nil {
		s.sendGetStat(st, 0, 0, uint64(s.blockDev.sectorCount()*s.blockDev.sectorSize))
		return
	}
	if view, err := s.resolveVirtualCD(path); err != nil {
		s.sendGetStat(st, errno(err), 0, 0)
		return
	} else if view != nil {
		s.sendGetStat(st, 0, 0x2000, uint64(view.Size))
		return
	}
	real, decompress, err := s.resolveImagePath(path)
	if err != nil {
		s.sendGetStat(st, errno(err), 0, 0)
		return
	}
	info, err := os.Stat(real)
	if err != nil {
		s.sendGetStat(st, errno(err), 0, 0)
		return
	}
	size := uint64(info.Size())
	if decompress && s.compressedSiblingsEnabled() {
		n, e := compression.SizeOf(real)
		if e != nil {
			s.sendGetStat(st, errno(e), 0, 0)
			return
		}
		size = uint64(n)
	}
	s.sendGetStat(st, 0, filesystem.Mode(info), size)
}
func (s *Server) sendGetStat(st *session.State, result int32, mode uint32, size uint64) {
	b := make([]byte, 48)
	b[0] = byte(protocol.GetStatReply)
	binary.LittleEndian.PutUint32(b[4:], uint32(result))
	binary.LittleEndian.PutUint32(b[8:], mode)
	binary.LittleEndian.PutUint32(b[16:], uint32(size))
	binary.LittleEndian.PutUint32(b[20:], uint32(size>>32))
	s.sendSimple(st, b)
}

// Classify exposes the compatibility decision to the shared conformance tests.
func Classify(discovery, first uint16) session.Profile { return classify(discovery, first) }
