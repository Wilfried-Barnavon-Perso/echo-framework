// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package audio

import (
	"encoding/binary"
	"math"
)

const TargetSampleRate = 16000

// DownsampleAndMono16k convertit un flux PCM float32 entrelacé en mono 16 kHz PCM int16.
func DownsampleAndMono16k(pcmFloat32 []float32, srcRate, srcChannels int) []int16 {
	if len(pcmFloat32) == 0 || srcRate <= 0 || srcChannels <= 0 {
		return nil
	}
	srcFrames := len(pcmFloat32) / srcChannels
	if srcFrames <= 0 {
		return nil
	}

	mono := make([]float64, srcFrames)
	invCh := 1.0 / float64(srcChannels)
	for i := 0; i < srcFrames; i++ {
		var sum float64
		base := i * srcChannels
		for c := 0; c < srcChannels; c++ {
			sum += float64(pcmFloat32[base+c])
		}
		mono[i] = sum * invCh
	}

	dstFrames := int(math.Round(float64(srcFrames) * float64(TargetSampleRate) / float64(srcRate)))
	if dstFrames <= 0 {
		return nil
	}
	out := make([]int16, dstFrames)
	ratio := float64(srcRate) / float64(TargetSampleRate)

	for i := 0; i < dstFrames; i++ {
		pos := float64(i) * ratio
		idx0 := int(pos)
		if idx0 >= srcFrames-1 {
			idx0 = srcFrames - 1
		}
		idx1 := idx0 + 1
		if idx1 >= srcFrames {
			idx1 = srcFrames - 1
		}
		frac := pos - float64(idx0)
		v := mono[idx0]*(1.0-frac) + mono[idx1]*frac
		if v > 1.0 {
			v = 1.0
		} else if v < -1.0 {
			v = -1.0
		}
		out[i] = int16(math.Round(v * 32767.0))
	}
	return out
}

// EncodeWAVMono16k encapsule des échantillons int16 mono 16 kHz dans un conteneur RIFF/WAVE 44 octets standard.
func EncodeWAVMono16k(samples []int16) []byte {
	dataLen := len(samples) * 2
	buf := make([]byte, 44+dataLen)

	copy(buf[0:4], "RIFF")
	binary.LittleEndian.PutUint32(buf[4:8], uint32(36+dataLen))
	copy(buf[8:12], "WAVE")
	copy(buf[12:16], "fmt ")
	binary.LittleEndian.PutUint32(buf[16:20], 16)                    // Subchunk1Size (PCM)
	binary.LittleEndian.PutUint16(buf[20:22], 1)                     // AudioFormat (PCM = 1)
	binary.LittleEndian.PutUint16(buf[22:24], 1)                     // NumChannels (Mono = 1)
	binary.LittleEndian.PutUint32(buf[24:28], TargetSampleRate)      // SampleRate (16000)
	binary.LittleEndian.PutUint32(buf[28:32], TargetSampleRate*2)    // ByteRate
	binary.LittleEndian.PutUint16(buf[32:34], 2)                     // BlockAlign
	binary.LittleEndian.PutUint16(buf[34:36], 16)                    // BitsPerSample
	copy(buf[36:40], "data")
	binary.LittleEndian.PutUint32(buf[40:44], uint32(dataLen))

	for i, s := range samples {
		binary.LittleEndian.PutUint16(buf[44+i*2:46+i*2], uint16(s))
	}
	return buf
}
