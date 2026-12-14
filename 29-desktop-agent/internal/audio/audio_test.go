// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package audio

import (
	"encoding/binary"
	"math"
	"strings"
	"testing"
)

func almostEqualFloat32(a, b, tol float32) bool {
	diff := a - b
	if diff < 0 {
		diff = -diff
	}
	return diff <= tol
}

func TestDecodePCMSamples16Bit(t *testing.T) {
	// 2 canaux, 2 frames = 4 échantillons : 0, +32767, -32768, +16384
	samples := []int16{0, 32767, -32768, 16384}
	raw := make([]byte, len(samples)*2)
	for i, s := range samples {
		binary.LittleEndian.PutUint16(raw[i*2:i*2+2], uint16(s))
	}

	got := decodePCMSamples(raw, 2, 16, false)
	want := []float32{
		0.0,
		float32(32767) / 32768.0,
		-1.0,
		0.5,
	}
	if len(got) != len(want) {
		t.Fatalf("len=%d, want %d", len(got), len(want))
	}
	for i := range want {
		if !almostEqualFloat32(got[i], want[i], 1e-6) {
			t.Fatalf("sample[%d]=%v, want %v", i, got[i], want[i])
		}
	}
}

func TestDecodePCMSamples24BitPacked(t *testing.T) {
	// 24 bits LE signé packé :
	// 0x000000 -> 0.0
	// 0x7FFFFF (+8388607) -> +8388607 / 8388608.0
	// 0x800000 (-8388608) -> -1.0
	// 0xFFFFFF (-1) -> -1 / 8388608.0
	// 0x400000 (+4194304) -> +0.5
	// 0xC00000 (-4194304) -> -0.5
	raw := []byte{
		0x00, 0x00, 0x00,
		0xFF, 0xFF, 0x7F,
		0x00, 0x00, 0x80,
		0xFF, 0xFF, 0xFF,
		0x00, 0x00, 0x40,
		0x00, 0x00, 0xC0,
	}

	got := decodePCMSamples(raw, 2, 24, false)
	want := []float32{
		0.0,
		float32(8388607.0 / 8388608.0),
		-1.0,
		float32(-1.0 / 8388608.0),
		0.5,
		-0.5,
	}
	if len(got) != len(want) {
		t.Fatalf("len=%d, want %d", len(got), len(want))
	}
	for i := range want {
		if !almostEqualFloat32(got[i], want[i], 1e-7) {
			t.Fatalf("sample[%d]=%v, want %v", i, got[i], want[i])
		}
	}
}

func TestDecodePCMSamples32BitInt(t *testing.T) {
	samples := []int32{0, 2147483647, -2147483648, -1073741824}
	raw := make([]byte, len(samples)*4)
	for i, s := range samples {
		binary.LittleEndian.PutUint32(raw[i*4:i*4+4], uint32(s))
	}

	got := decodePCMSamples(raw, 2, 32, false)
	want := []float32{
		0.0,
		1.0,
		-1.0,
		-0.5,
	}
	if len(got) != len(want) {
		t.Fatalf("len=%d, want %d", len(got), len(want))
	}
	for i := range want {
		if !almostEqualFloat32(got[i], want[i], 1e-6) {
			t.Fatalf("sample[%d]=%v, want %v", i, got[i], want[i])
		}
	}
}

func TestDecodePCMSamples32BitFloat(t *testing.T) {
	want := []float32{0.0, 0.25, -0.75, 1.0}
	raw := make([]byte, len(want)*4)
	for i, f := range want {
		binary.LittleEndian.PutUint32(raw[i*4:i*4+4], math.Float32bits(f))
	}

	got := decodePCMSamples(raw, 2, 32, true)
	if len(got) != len(want) {
		t.Fatalf("len=%d, want %d", len(got), len(want))
	}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("sample[%d]=%v, want %v", i, got[i], want[i])
		}
	}
}

func TestDecodePCMSamplesSilenceAndEdges(t *testing.T) {
	silence := make([]byte, 24) // 4 frames stereo 24-bit ou 3 frames stereo 32-bit
	for _, tc := range []struct {
		bits    int
		isFloat bool
		wantLen int
	}{
		{16, false, 12},
		{24, false, 8},
		{32, false, 6},
		{32, true, 6},
	} {
		got := decodePCMSamples(silence, 2, tc.bits, tc.isFloat)
		if len(got) != tc.wantLen {
			t.Fatalf("bits=%d isFloat=%v len=%d, want %d", tc.bits, tc.isFloat, len(got), tc.wantLen)
		}
		for i, v := range got {
			if v != 0 {
				t.Fatalf("bits=%d sample[%d]=%v, want 0", tc.bits, i, v)
			}
		}
	}

	if got := decodePCMSamples(nil, 2, 16, false); got != nil {
		t.Fatalf("expected nil on empty raw, got %v", got)
	}
	if got := decodePCMSamples(silence, 0, 16, false); got != nil {
		t.Fatalf("expected nil on 0 channels, got %v", got)
	}
	if got := decodePCMSamples(silence, 2, 0, false); got != nil {
		t.Fatalf("expected nil on 0 bits, got %v", got)
	}
}

func TestBoundedBuffer(t *testing.T) {
	b := newBoundedBuffer(8)
	_, _ = b.Write([]byte("12345"))
	_, _ = b.Write([]byte("67890"))
	if got := b.String(); got != "34567890" {
		t.Fatalf("got %q, want %q", got, "34567890")
	}
	_, _ = b.Write([]byte(strings.Repeat("x", 20) + "end"))
	if got := b.String(); got != "xxxxxend" {
		t.Fatalf("got %q, want %q", got, "xxxxxend")
	}
}
