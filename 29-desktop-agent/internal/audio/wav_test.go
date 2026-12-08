// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package audio

import (
	"encoding/binary"
	"math"
	"testing"
)

func TestDownsampleAndEncodeWAVMono16k(t *testing.T) {
	const srcRate = 48000
	const channels = 2
	const durSec = 1

	pcm := make([]float32, srcRate*channels*durSec)
	for i := 0; i < srcRate*durSec; i++ {
		val := float32(0.5 * math.Sin(2*math.Pi*440.0*float64(i)/float64(srcRate)))
		pcm[i*2] = val
		pcm[i*2+1] = val
	}

	mono := DownsampleAndMono16k(pcm, srcRate, channels)
	if len(mono) != TargetSampleRate*durSec {
		t.Fatalf("expected %d samples, got %d", TargetSampleRate*durSec, len(mono))
	}

	var peak int16
	for _, s := range mono {
		if s > peak {
			peak = s
		}
	}
	if peak < 14000 || peak > 18000 {
		t.Fatalf("unexpected amplitude peak: %d", peak)
	}

	wav := EncodeWAVMono16k(mono)
	if len(wav) != 44+2*len(mono) {
		t.Fatalf("unexpected WAV size: got %d want %d", len(wav), 44+2*len(mono))
	}
	if string(wav[0:4]) != "RIFF" || string(wav[8:12]) != "WAVE" {
		t.Fatalf("invalid RIFF/WAVE header")
	}
	if channelsOut := binary.LittleEndian.Uint16(wav[22:24]); channelsOut != 1 {
		t.Fatalf("expected 1 channel, got %d", channelsOut)
	}
	if rateOut := binary.LittleEndian.Uint32(wav[24:28]); rateOut != 16000 {
		t.Fatalf("expected 16000 Hz, got %d", rateOut)
	}
	if bitsOut := binary.LittleEndian.Uint16(wav[34:36]); bitsOut != 16 {
		t.Fatalf("expected 16 bits, got %d", bitsOut)
	}
}
