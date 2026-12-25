//go:build cgo && chd

package compression

import (
	"bytes"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"unsafe"
)

func readCHDReference(t *testing.T) []byte {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("testdata", "test.iso"))
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestCHDReadSeekEOFAndSize(t *testing.T) {
	want := readCHDReference(t)
	for _, name := range []string{"test_dvd.chd", "test_cd.chd"} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join("testdata", name)
			img, err := Open(path)
			if err != nil {
				t.Fatal(err)
			}
			// Both end where the reference ISO ends: the CD's two hunk-padding
			// sectors are dropped using its track table.
			wantSize := len(want)
			if img.Size() != int64(wantSize) {
				t.Fatalf("Size = %d, want %d", img.Size(), wantSize)
			}
			if size, err := SizeOf(path); err != nil || size != int64(wantSize) {
				t.Fatalf("SizeOf = %d, %v; want %d", size, err, wantSize)
			}
			got, err := io.ReadAll(img)
			if err != nil || len(got) != wantSize || !bytes.Equal(got[:len(want)], want) {
				t.Fatalf("full decode differs: len=%d, err=%v", len(got), err)
			}
			if _, err := img.Seek(0, io.SeekEnd); err != nil {
				t.Fatal(err)
			}
			if n, err := img.Read(make([]byte, 1)); n != 0 || err != io.EOF {
				t.Fatalf("EOF read = %d, %v", n, err)
			}
			if _, err := img.Seek(512, io.SeekStart); err != nil {
				t.Fatal(err)
			}
			prefix := make([]byte, 32)
			if _, err := io.ReadFull(img, prefix); err != nil || !bytes.Equal(prefix, want[512:544]) {
				t.Fatalf("seek/read differs: %x, %v", prefix, err)
			}
			if err := img.Close(); err != nil {
				t.Fatal(err)
			}
			if err := img.Close(); err != nil {
				t.Fatal(err)
			}
		})
	}
}

func TestCHDIndependentHandlesAndCacheBounds(t *testing.T) {
	path := filepath.Join("testdata", "test_dvd.chd")
	first, err := OpenCached(path, 1)
	if err != nil {
		t.Fatal(err)
	}
	defer first.Close()
	second, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer second.Close()
	a := make([]byte, 64)
	b := make([]byte, 64)
	if _, err := io.ReadFull(first, a); err != nil {
		t.Fatal(err)
	}
	if _, err := io.ReadFull(second, b); err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(a, b) {
		t.Fatal("independent handles returned different data")
	}
	for i := 0; i < 4; i++ {
		if _, err := first.Seek(int64(i*4096), io.SeekStart); err != nil {
			t.Fatal(err)
		}
		if _, err := io.ReadFull(first, make([]byte, 4096)); err != nil {
			t.Fatal(err)
		}
	}
	if len(first.cacheOrder) > 1 || first.cacheBytes > int64(len(first.cacheOrder))*first.blockSize {
		t.Fatalf("cache exceeded its bounds: blocks=%d bytes=%d", len(first.cacheOrder), first.cacheBytes)
	}
}

func testBINView(t *testing.T) VirtualCDFile {
	t.Helper()
	// Exercise the hunk reader with the existing CD fixture. Its cooked
	// track is deliberately excluded from public BIN alias discovery.
	path := filepath.Join("testdata", "test_cd.chd")
	table, info, err := readCDTrackTableOpt(path, false)
	if err != nil {
		t.Fatal(err)
	}
	frames := table.logicalSize / cdFrameBytes
	return VirtualCDFile{Kind: "bin", SourcePath: path, sourceInfo: info, table: table,
		layout: &cdLayout{totalFrames: frames, spans: []cdSpan{{frames: frames}}}}
}

func TestCHDBINCacheBounds(t *testing.T) {
	view := testBINView(t)
	for _, limit := range []int{0, 1, 2} {
		reader, closer, err := view.OpenCached(limit)
		if err != nil {
			t.Fatal(err)
		}
		defer closer.Close()
		if _, err := io.Copy(io.Discard, reader); err != nil {
			t.Fatal(err)
		}
		bin := reader.(*chdBinReader)
		if len(bin.cache) != limit || bin.cachedBytes != int64(limit)*view.table.hunkBytes {
			t.Fatalf("limit %d: retained %d hunks, %d bytes", limit, len(bin.cache), bin.cachedBytes)
		}
	}
}

func TestCHDSharedDecoderBudget(t *testing.T) {
	original := decoderBudget
	budget := &chdBudget{limit: 4 << 20}
	decoderBudget = func() *chdBudget { return budget }
	t.Cleanup(func() { decoderBudget = original })

	path := filepath.Join("testdata", "test_dvd.chd")
	view := testBINView(t)
	// Either decoder fits by itself, even when caching is disabled.
	img, err := OpenCached(path, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer img.Close()
	if _, closer, err := view.OpenCached(0); !errors.Is(err, ErrCHDBudget) {
		if closer != nil {
			closer.Close()
		}
		t.Fatalf("BIN open with ISO held: %v", err)
	}
	if err := img.Close(); err != nil {
		t.Fatal(err)
	}
	_, bin, err := view.OpenCached(0)
	if err != nil {
		t.Fatal(err)
	}
	defer bin.Close()
	if second, err := Open(path); !errors.Is(err, ErrCHDBudget) {
		if second != nil {
			second.Close()
		}
		t.Fatalf("ISO open with BIN held: %v", err)
	}
	if err := bin.Close(); err != nil {
		t.Fatal(err)
	}
	if err := bin.Close(); err != nil || budget.used != 0 {
		t.Fatalf("double close: %v, reserved bytes: %d", err, budget.used)
	}
}

func TestCHDRejectsCorruptContainer(t *testing.T) {
	path := filepath.Join(t.TempDir(), "bad.chd")
	if err := os.WriteFile(path, []byte("not a CHD"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Open(path); err == nil {
		t.Fatal("corrupt CHD was accepted")
	}
}

func TestCHDRejectsBackendHunkSizeMismatch(t *testing.T) {
	budget := decoderBudget()
	before := budget.used
	original := backendCHDHunkBytes
	backendCHDHunkBytes = func(unsafe.Pointer) uint32 { return 1 }
	defer func() { backendCHDHunkBytes = original }()
	img, err := Open(filepath.Join("testdata", "test_dvd.chd"))
	if err == nil {
		img.Close()
		t.Fatal("backend hunk-size mismatch was accepted")
	}
	if !strings.Contains(err.Error(), "hunk size mismatch") {
		t.Fatalf("unexpected error: %v", err)
	}
	if budget.used != before {
		t.Fatal("failed open leaked a decoder reservation")
	}
}
