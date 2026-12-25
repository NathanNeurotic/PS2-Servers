//go:build cgo && chd

package compression

import (
	"encoding/binary"
	"fmt"
	"math"
	"os"
	"strconv"
	"strings"
	"sync"

	"github.com/NathanNeurotic/PS2-Servers/native/ps2servers-edge/internal/memory"
)

// All decoded ISO and BIN handles in the process share this allowance.
// Reserve before chd_open, which allocates the map and codec state itself.
type chdBudget struct {
	mu    sync.Mutex
	limit int64
	used  int64
}

var decoderBudget = sync.OnceValue(func() *chdBudget {
	// Leave room for the Go runtime, transfers and other clients. A container
	// can see the host's MemTotal even when its own memory limit is much lower.
	limit := int64(128 << 20)
	if total := memory.Detect().TotalBytes; total > 0 {
		limit = min(limit, total/4)
	}
	for _, path := range []string{"/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"} {
		data, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		if total, err := strconv.ParseInt(strings.TrimSpace(string(data)), 10, 64); err == nil && total > 0 {
			limit = min(limit, total/4)
		}
	}
	return &chdBudget{limit: limit}
})

func (b *chdBudget) reserve(bytes int64) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	if bytes > b.limit-b.used {
		return fmt.Errorf("%w: CHD decoder needs %d bytes, %d available", ErrCHDBudget, bytes, b.limit-b.used)
	}
	b.used += bytes
	return nil
}

func (b *chdBudget) release(bytes int64) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.used -= bytes
}

// Estimate the live decoder footprint, including the v5 map (up to 12 bytes
// per hunk), the compressed input and decoded output, and codec workspace.
// Allow for multiple CD codecs and fixed native allocations. The compressed
// map is also live during chd_open, so include its declared length.
func decoderBytes(path string, h chdHeader, cacheBytes int64) (int64, error) {
	bytes := (2 << 20) + 10*h.hunkSize + 12*h.blocks + cacheBytes
	if h.compressedMapOffset == 0 {
		return bytes, nil
	}
	if h.compressedMapOffset > math.MaxInt64 {
		return 0, fmt.Errorf("invalid CHD map offset")
	}
	f, err := os.Open(path)
	if err != nil {
		return 0, err
	}
	defer f.Close()
	var size [4]byte
	if _, err := f.ReadAt(size[:], int64(h.compressedMapOffset)); err != nil {
		return 0, err
	}
	return bytes + int64(binary.BigEndian.Uint32(size[:])), nil
}
