// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package audio

import (
	"encoding/binary"
	"math"
	"strings"
	"sync"
)

// decodePCMSamples convertit des échantillons PCM bruts (f32le, s16le, s24le packé, s32le) en float32 normalisés [-1, 1].
func decodePCMSamples(raw []byte, channels, bits int, isFloat bool) []float32 {
	if channels <= 0 || bits <= 0 {
		return nil
	}
	bytesPerSample := bits / 8
	if bytesPerSample <= 0 {
		return nil
	}
	frameBytes := channels * bytesPerSample
	if frameBytes <= 0 || len(raw) < frameBytes {
		return nil
	}

	frames := len(raw) / frameBytes
	totalSamples := frames * channels
	out := make([]float32, totalSamples)

	if isFloat && bits == 32 {
		for i := 0; i < totalSamples; i++ {
			u := binary.LittleEndian.Uint32(raw[i*4 : i*4+4])
			out[i] = math.Float32frombits(u)
		}
		return out
	}

	switch bits {
	case 16:
		for i := 0; i < totalSamples; i++ {
			s := int16(binary.LittleEndian.Uint16(raw[i*2 : i*2+2]))
			out[i] = float32(s) / 32768.0
		}
	case 24:
		for i := 0; i < totalSamples; i++ {
			off := i * 3
			// Extension de signe 24 bits little-endian vers int32.
			v := int32(raw[off]) | int32(raw[off+1])<<8 | int32(int8(raw[off+2]))<<16
			out[i] = float32(float64(v) / 8388608.0)
		}
	case 32:
		for i := 0; i < totalSamples; i++ {
			s := int32(binary.LittleEndian.Uint32(raw[i*4 : i*4+4]))
			out[i] = float32(float64(s) / 2147483648.0)
		}
	}
	return out
}

// boundedBuffer conserve au plus max octets récents de façon thread-safe (diagnostic stderr FFmpeg).
type boundedBuffer struct {
	mu  sync.Mutex
	max int
	buf []byte
}

func newBoundedBuffer(maxBytes int) *boundedBuffer {
	return &boundedBuffer{max: maxBytes}
}

func (b *boundedBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.max <= 0 || len(p) == 0 {
		return len(p), nil
	}
	if len(p) >= b.max {
		b.buf = append(b.buf[:0], p[len(p)-b.max:]...)
		return len(p), nil
	}
	overflow := len(b.buf) + len(p) - b.max
	if overflow > 0 {
		b.buf = append(b.buf[:0], b.buf[overflow:]...)
	}
	b.buf = append(b.buf, p...)
	return len(p), nil
}

func (b *boundedBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return strings.TrimSpace(string(b.buf))
}
