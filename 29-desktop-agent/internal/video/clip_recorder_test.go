// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package video

import (
	"bytes"
	"context"
	"encoding/binary"
	"image"
	"image/color"
	"math"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"echo-desktop-agent/internal/config"
	"echo-desktop-agent/internal/ffmpegbin"
)

func makeBMFFBox(boxType string, payload []byte) []byte {
	size := uint32(8 + len(payload))
	buf := make([]byte, size)
	binary.BigEndian.PutUint32(buf[0:4], size)
	copy(buf[4:8], boxType)
	copy(buf[8:], payload)
	return buf
}

func makeBMFFBox64(boxType string, payload []byte) []byte {
	size := uint64(16 + len(payload))
	buf := make([]byte, size)
	binary.BigEndian.PutUint32(buf[0:4], 1)
	copy(buf[4:8], boxType)
	binary.BigEndian.PutUint64(buf[8:16], size)
	copy(buf[16:], payload)
	return buf
}

func TestClampObserveFPS(t *testing.T) {
	if got := ClampObserveFPS(0.001); got != 0.01 {
		t.Fatalf("ClampObserveFPS(0.001) = %v, want 0.01", got)
	}
	if got := ClampObserveFPS(30); got != 24.0 {
		t.Fatalf("ClampObserveFPS(30) = %v, want 24.0", got)
	}
	if got := ClampObserveFPS(1.234); got != 1.23 {
		t.Fatalf("ClampObserveFPS(1.234) = %v, want 1.23", got)
	}
	if got := ClampObserveFPS(0); got != config.ObserveDefaultFPS {
		t.Fatalf("ClampObserveFPS(0) = %v, want %v", got, config.ObserveDefaultFPS)
	}
	if got := ClampObserveFPS(math.NaN()); got != config.ObserveDefaultFPS {
		t.Fatalf("ClampObserveFPS(NaN) = %v, want %v", got, config.ObserveDefaultFPS)
	}
}

func TestClampObserveDuration(t *testing.T) {
	if got := ClampObserveDuration(0.1, false); got != config.ObserveMinDurationSec {
		t.Fatalf("ClampObserveDuration(0.1, false) = %v, want %v", got, config.ObserveMinDurationSec)
	}
	if got := ClampObserveDuration(200, false); got != config.ObserveMaxDurationSec {
		t.Fatalf("ClampObserveDuration(200, false) = %v, want %v", got, config.ObserveMaxDurationSec)
	}
	if got := ClampObserveDuration(0, false); got != config.ObserveDefaultDurationSec {
		t.Fatalf("ClampObserveDuration(0, false) = %v, want %v", got, config.ObserveDefaultDurationSec)
	}
	if got := ClampObserveDuration(0, true); got != 0.0 {
		t.Fatalf("ClampObserveDuration(0, true) = %v, want 0.0", got)
	}
	if got := ClampObserveDuration(-5, true); got != 0.0 {
		t.Fatalf("ClampObserveDuration(-5, true) = %v, want 0.0", got)
	}
	if got := ClampObserveDuration(150, true); got != config.ObserveMaxDurationSec {
		t.Fatalf("ClampObserveDuration(150, true) = %v, want %v", got, config.ObserveMaxDurationSec)
	}
}

func TestPackClipChunk(t *testing.T) {
	reqID := "0123456789abcdef0123456789abcdef"
	payload := []byte{0xDE, 0xAD, 0xBE, 0xEF}
	pkt := PackClipChunk(reqID, 42, payload)

	if len(pkt) != 37+len(payload) {
		t.Fatalf("unexpected packet len: got %d want %d", len(pkt), 37+len(payload))
	}
	if pkt[0] != config.ChanClip {
		t.Fatalf("byte 0 = 0x%02x, want 0x%02x", pkt[0], config.ChanClip)
	}
	if string(pkt[1:33]) != reqID {
		t.Fatalf("bytes 1..32 = %q, want %q", string(pkt[1:33]), reqID)
	}
	if seq := binary.BigEndian.Uint32(pkt[33:37]); seq != 42 {
		t.Fatalf("seq = %d, want 42", seq)
	}
	if !bytes.Equal(pkt[37:], payload) {
		t.Fatalf("payload mismatch: %x", pkt[37:])
	}

	// reqID court -> paddé à 32 octets avec zéros ; reqID long -> tronqué à 32 octets.
	shortPkt := PackClipChunk("abc", 1, nil)
	if len(shortPkt) != 37 || string(shortPkt[1:4]) != "abc" || shortPkt[4] != 0 || shortPkt[32] != 0 {
		t.Fatalf("short reqID padding failed: %x", shortPkt[1:33])
	}
	longPkt := PackClipChunk(strings.Repeat("x", 40), 7, nil)
	if string(longPkt[1:33]) != strings.Repeat("x", 32) {
		t.Fatalf("long reqID truncation failed")
	}
}

func TestReadCappedFMP4_TruncatesAtCompleteMoofMdatPair(t *testing.T) {
	ftyp := makeBMFFBox("ftyp", []byte("isom0000"))
	moov := makeBMFFBox("moov", []byte("moovheader00"))
	moof1 := makeBMFFBox("moof", []byte("moof1"))
	mdat1 := makeBMFFBox("mdat", []byte("mdat1-payload"))
	moof2 := makeBMFFBox("moof", []byte("moof2"))
	mdat2 := makeBMFFBox("mdat", []byte("mdat2-payload-bigger"))

	var stream bytes.Buffer
	stream.Write(ftyp)
	stream.Write(moov)
	stream.Write(moof1)
	stream.Write(mdat1)
	stream.Write(moof2)
	stream.Write(mdat2)

	capLimit := len(ftyp) + len(moov) + len(moof1) + len(mdat1) + len(moof2) + 2
	capCalled := false
	got, truncated, err := readCappedFMP4(&stream, capLimit, func() {
		capCalled = true
	})
	if err != nil {
		t.Fatalf("readCappedFMP4 failed: %v", err)
	}
	if !truncated || !capCalled {
		t.Fatalf("expected truncated=true and onCapReached called (truncated=%v, capCalled=%v)", truncated, capCalled)
	}
	if stream.Len() != 0 {
		t.Fatalf("expected remaining stream to be fully drained, %d bytes left", stream.Len())
	}

	var want bytes.Buffer
	want.Write(ftyp)
	want.Write(moov)
	want.Write(moof1)
	want.Write(mdat1)
	if !bytes.Equal(got, want.Bytes()) {
		t.Fatalf("unexpected truncated fMP4 output: got %d bytes, want %d bytes", len(got), want.Len())
	}
}

func TestReadCappedFMP4_Size64BitBoxAndInvalidBox(t *testing.T) {
	ftyp := makeBMFFBox("ftyp", []byte("isom"))
	moov := makeBMFFBox("moov", []byte("moov"))
	moof := makeBMFFBox("moof", []byte("m1"))
	mdat64 := makeBMFFBox64("mdat", []byte("64bit-mdat-payload"))

	var stream bytes.Buffer
	stream.Write(ftyp)
	stream.Write(moov)
	stream.Write(moof)
	stream.Write(mdat64)

	got, truncated, err := readCappedFMP4(&stream, 1024*1024, nil)
	if err != nil {
		t.Fatalf("readCappedFMP4 64-bit box failed: %v", err)
	}
	if truncated {
		t.Fatal("did not expect truncation")
	}
	if !bytes.Contains(got, []byte("64bit-mdat-payload")) {
		t.Fatal("missing 64-bit mdat payload")
	}

	// Taille < 8 rejetée
	bad := []byte{0, 0, 0, 4, 'f', 't', 'y', 'p'}
	if _, _, err := readCappedFMP4(bytes.NewReader(bad), 1024, nil); err == nil {
		t.Fatal("expected error for BMFF box size < 8")
	}
}

func TestClipManager_ExclusiveSlotAbortsPrevious(t *testing.T) {
	if _, err := ffmpegbin.FindFFmpeg(); err != nil {
		t.Skip("ffmpeg absent")
	}

	mgr := NewClipManager()
	defer mgr.Abort()

	var frameCount atomic.Int32
	captureFn := func() (*image.RGBA, error) {
		n := frameCount.Add(1)
		return makeSolidRGBA(160, 120, color.RGBA{R: uint8(n * 15), G: 80, B: 180, A: 255}), nil
	}

	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()

	// Démarre un 1er enregistrement manuel
	if err := mgr.Start(ctx, captureFn, 2.0, false, 10.0); err != nil {
		t.Fatalf("first Start failed: %v", err)
	}

	// Un second Start/Observe doit avorter le précédent et produire un nouveau clip valide.
	res, err := mgr.Observe(ctx, captureFn, 0.5, 4.0, false)
	if err != nil {
		t.Fatalf("Observe replacing previous Start failed: %v", err)
	}
	if len(res.Data) == 0 {
		t.Fatal("expected non-empty fMP4 clip")
	}

	// Aucun enregistrement actif après Observe
	if _, err := mgr.Stop(0); err == nil {
		t.Fatal("expected error calling Stop when no recording is active")
	}
}

func TestClipManager_ObserveIntegrationFMP4(t *testing.T) {
	if _, err := ffmpegbin.FindFFmpeg(); err != nil {
		t.Skip("ffmpeg absent")
	}

	mgr := NewClipManager()
	defer mgr.Abort()

	var frameIdx atomic.Int32
	captureFn := func() (*image.RGBA, error) {
		i := frameIdx.Add(1)
		return makeSolidRGBA(192, 108, color.RGBA{R: uint8((i * 37) % 255), G: 120, B: 220, A: 255}), nil
	}

	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()

	// Inclut audio=true : utilise Named Pipe + WASAPI sous Windows ou repli propre en vidéo seule si absent.
	res, err := mgr.Observe(ctx, captureFn, 0.6, 5.0, true)
	if err != nil {
		t.Fatalf("Observe failed: %v", err)
	}
	for _, box := range []string{"ftyp", "moov", "moof", "mdat"} {
		if !bytes.Contains(res.Data, []byte(box)) {
			t.Fatalf("fMP4 output missing box %q (len=%d)", box, len(res.Data))
		}
	}
}
