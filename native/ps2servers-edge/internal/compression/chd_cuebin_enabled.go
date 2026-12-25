//go:build cgo && chd

package compression

import (
	"fmt"
	"io"
	"math"
	"os"
	"sync"
)

type chdBinReader struct {
	mu            sync.Mutex
	decoder       *chdDecoder
	layout        *cdLayout
	framesPerHunk int64
	position      int64
	blocks        int64
	cache         map[int64][]byte
	cacheOrder    []int64
	cachedBytes   int64
	cacheLimit    int
}

func openCHDBIN(path string, table cdTrackTable, layout *cdLayout, expected os.FileInfo, cacheBlocks int) (io.ReadSeeker, io.Closer, error) {
	current, err := os.Lstat(path)
	if err != nil || !sameImage(expected, current) {
		return nil, nil, fmt.Errorf("CHD changed after its virtual view was prepared")
	}
	h, err := parseCHDHeader(path)
	if err != nil {
		return nil, nil, err
	}
	if h.hunkSize != table.hunkBytes || h.framesPerHunk <= 0 {
		return nil, nil, fmt.Errorf("invalid CD hunk geometry")
	}
	decoder, err := openCHDDecoder(path, h, cacheBlocks, h.hunkSize)
	if err != nil {
		return nil, nil, err
	}
	current, err = os.Lstat(path)
	if err != nil || !sameImage(expected, current) {
		decoder.close()
		return nil, nil, fmt.Errorf("CHD changed while its decoder was opening")
	}
	reader := &chdBinReader{
		decoder:       decoder,
		layout:        layout,
		framesPerHunk: h.framesPerHunk,
		blocks:        h.blocks,
		cacheLimit:    min(max(cacheBlocks, 0), MaxCacheBlocks),
	}
	return reader, reader, nil
}

func (r *chdBinReader) Close() error {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.cache = nil
	r.cacheOrder = nil
	r.cachedBytes = 0
	return r.decoder.close()
}

func (r *chdBinReader) Seek(offset int64, whence int) (int64, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	var base int64
	switch whence {
	case io.SeekStart:
	case io.SeekCurrent:
		base = r.position
	case io.SeekEnd:
		base = r.layout.size()
	default:
		return r.position, os.ErrInvalid
	}
	if (offset > 0 && base > math.MaxInt64-offset) || (offset < 0 && base < math.MinInt64-offset) {
		return r.position, os.ErrInvalid
	}
	position := base + offset
	if position < 0 {
		return r.position, os.ErrInvalid
	}
	r.position = position
	return position, nil
}

func (r *chdBinReader) Read(out []byte) (int, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.decoder.handle == nil {
		return 0, os.ErrClosed
	}
	if len(out) == 0 {
		return 0, nil
	}
	if r.position >= r.layout.size() {
		return 0, io.EOF
	}
	want := int64(len(out))
	if remaining := r.layout.size() - r.position; want > remaining {
		want = remaining
	}
	written := 0
	for int64(written) < want {
		frame, sectorOffset := r.position/cdSectorBytes, r.position%cdSectorBytes
		span := r.layout.spanAt(frame)
		if span == nil {
			return written, fmt.Errorf("virtual BIN track layout has a hole")
		}
		count := int64(cdSectorBytes) - sectorOffset
		if count > want-int64(written) {
			count = want - int64(written)
		}
		if span.physicalBase < 0 {
			clear(out[written : written+int(count)])
		} else {
			physical := span.physicalBase + frame - span.start
			hunkIndex := physical / r.framesPerHunk
			hunkFrame := physical % r.framesPerHunk
			data, err := r.hunk(hunkIndex)
			if err != nil {
				return written, err
			}
			start := hunkFrame * cdFrameBytes
			sector := data[start : start+cdSectorBytes]
			if span.audio {
				for i := int64(0); i < count; i++ {
					out[written+int(i)] = sector[(sectorOffset+i)^1]
				}
			} else {
				copy(out[written:written+int(count)], sector[sectorOffset:sectorOffset+count])
			}
		}
		written += int(count)
		r.position += count
	}
	if written < len(out) {
		return written, io.EOF
	}
	return written, nil
}

func (r *chdBinReader) hunk(index int64) ([]byte, error) {
	if index < 0 || index >= r.blocks {
		return nil, io.EOF
	}
	if data, ok := r.cache[index]; ok {
		for i, cached := range r.cacheOrder {
			if cached == index {
				copy(r.cacheOrder[i:], r.cacheOrder[i+1:])
				r.cacheOrder[len(r.cacheOrder)-1] = index
				break
			}
		}
		return data, nil
	}
	buffer, err := r.decoder.read(index)
	if err != nil {
		return nil, err
	}
	// Read copies each sector before asking for another hunk, so an
	// uncached read can use the decoder's scratch buffer directly.
	if r.cacheLimit == 0 || int64(len(buffer)) > r.decoder.cacheBytes {
		return buffer, nil
	}
	if r.cache == nil {
		r.cache = make(map[int64][]byte)
	}
	for len(r.cacheOrder) >= r.cacheLimit || r.cachedBytes+int64(len(buffer)) > r.decoder.cacheBytes {
		oldest := r.cacheOrder[0]
		r.cacheOrder = r.cacheOrder[1:]
		r.cachedBytes -= int64(len(r.cache[oldest]))
		delete(r.cache, oldest)
	}
	data := append([]byte(nil), buffer...)
	r.cache[index] = data
	r.cacheOrder = append(r.cacheOrder, index)
	r.cachedBytes += int64(len(data))
	return data, nil
}
