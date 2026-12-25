//go:build cgo && chd

// CHD backend adapted from pcm720/udpfsd at ee94414.
// Copyright 2026 Ivan V (pcm720). See THIRD_PARTY_NOTICES.md for the BSD license.
package compression

/*
#cgo LDFLAGS: -lchdr
#include "chd_libchdr.h"
#include <stdlib.h>
*/
import "C"

import (
	"fmt"
	"io"
	"os"
	"unsafe"
)

const CHDAvailable = true

var backendCHDHunkBytes = func(handle unsafe.Pointer) uint32 {
	return uint32(C.ps2_chd_hunk_bytes((*C.chd_file)(handle)))
}

type chdDecoder struct {
	handle     *C.chd_file
	hunkBuffer []byte
	budget     *chdBudget
	reserved   int64
	cacheBytes int64
}

func openCHDDecoder(path string, h chdHeader, cacheBlocks int, blockBytes int64) (*chdDecoder, error) {
	count := min(int64(max(cacheBlocks, 0)), MaxCacheBlocks, h.blocks)
	cacheBytes := min(count*blockBytes, cacheByteBudget())
	reserved, err := decoderBytes(path, h, cacheBytes)
	if err != nil {
		return nil, err
	}
	budget := decoderBudget()
	if err := budget.reserve(reserved); err != nil {
		return nil, err
	}
	cpath := C.CString(path)
	defer C.free(unsafe.Pointer(cpath))
	var handle *C.chd_file
	if result := C.chd_open(cpath, C.CHD_OPEN_READ, nil, &handle); result != 0 {
		budget.release(reserved)
		return nil, fmt.Errorf("chd_open failed: %d", result)
	}
	d := &chdDecoder{handle: handle, budget: budget, reserved: reserved, cacheBytes: cacheBytes}
	if actual := backendCHDHunkBytes(unsafe.Pointer(handle)); int64(actual) != h.hunkSize {
		d.close()
		return nil, fmt.Errorf("CHD hunk size mismatch: parsed %d, backend %d", h.hunkSize, actual)
	}
	d.hunkBuffer = make([]byte, h.hunkSize)
	return d, nil
}

func (d *chdDecoder) close() error {
	if d.handle != nil {
		C.chd_close(d.handle)
		d.handle = nil
		d.hunkBuffer = nil
		d.budget.release(d.reserved)
	}
	return nil
}

func (d *chdDecoder) read(block int64) ([]byte, error) {
	if d.handle == nil {
		return nil, os.ErrClosed
	}
	if result := C.chd_read(d.handle, C.uint(block), unsafe.Pointer(&d.hunkBuffer[0])); result != 0 {
		return nil, fmt.Errorf("chd_read failed for hunk %d: %d", block, result)
	}
	return d.hunkBuffer, nil
}

func openCHD(path string, cacheBlocks int) (*Image, error) {
	h, err := parseCHDHeader(path)
	if err != nil {
		return nil, err
	}
	info, err := os.Stat(path)
	if err != nil {
		return nil, err
	}
	decoder, err := openCHDDecoder(path, h, cacheBlocks, h.blockSize)
	if err != nil {
		return nil, err
	}
	state := &chdState{close: decoder.close, cacheBytes: decoder.cacheBytes}
	img := &Image{format: "chd", size: h.size, fileSize: info.Size(), blockSize: h.blockSize, chd: state}
	img.chd.readBlock = func(block int64) ([]byte, error) {
		if block < 0 || block >= h.blocks {
			return nil, io.EOF
		}
		hunkBuffer, err := decoder.read(block)
		if err != nil {
			return nil, err
		}
		if !h.isCD {
			out := make([]byte, len(hunkBuffer))
			copy(out, hunkBuffer)
			return out, nil
		}
		out := make([]byte, 0, h.blockSize)
		for frame := int64(0); frame < h.framesPerHunk; frame++ {
			start := frame * 2448
			out = append(out, chdExtractUserData(hunkBuffer[start:start+2352])...)
		}
		return out, nil
	}
	return img, nil
}

func sizeOfCHD(path string) (int64, error) {
	h, err := parseCHDHeader(path)
	if err != nil {
		return 0, err
	}
	return h.size, nil
}
