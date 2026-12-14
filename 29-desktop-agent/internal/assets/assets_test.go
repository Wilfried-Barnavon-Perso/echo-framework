// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package assets

import (
	"bytes"
	"image/png"
	"testing"
)

func TestTrayLogoPNG(t *testing.T) {
	if len(TrayLogoPNG) == 0 {
		t.Fatal("TrayLogoPNG is empty")
	}
	cfg, err := png.DecodeConfig(bytes.NewReader(TrayLogoPNG))
	if err != nil {
		t.Fatalf("PNG header decoding failed: %v", err)
	}
	if cfg.Width != 32 || cfg.Height != 32 {
		t.Fatalf("expected PNG dimensions 32x32, got %dx%d", cfg.Width, cfg.Height)
	}
	if _, err := png.Decode(bytes.NewReader(TrayLogoPNG)); err != nil {
		t.Fatalf("full PNG decoding failed: %v", err)
	}
}

func TestAppIconICO(t *testing.T) {
	wantHeader := []byte{0x00, 0x00, 0x01, 0x00, 0x06, 0x00}
	if len(AppIconICO) < len(wantHeader) {
		t.Fatalf("AppIconICO too short (%d bytes)", len(AppIconICO))
	}
	if !bytes.Equal(AppIconICO[:len(wantHeader)], wantHeader) {
		t.Fatalf("expected ICO header %x, got %x", wantHeader, AppIconICO[:len(wantHeader)])
	}
}
