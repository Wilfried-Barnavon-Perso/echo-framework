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
		t.Fatal("TrayLogoPNG est vide")
	}
	cfg, err := png.DecodeConfig(bytes.NewReader(TrayLogoPNG))
	if err != nil {
		t.Fatalf("décodage en-tête PNG échoué: %v", err)
	}
	if cfg.Width != 32 || cfg.Height != 32 {
		t.Fatalf("dimensions PNG attendues 32x32, reçu %dx%d", cfg.Width, cfg.Height)
	}
	if _, err := png.Decode(bytes.NewReader(TrayLogoPNG)); err != nil {
		t.Fatalf("décodage complet PNG échoué: %v", err)
	}
}

func TestAppIconICO(t *testing.T) {
	wantHeader := []byte{0x00, 0x00, 0x01, 0x00, 0x06, 0x00}
	if len(AppIconICO) < len(wantHeader) {
		t.Fatalf("AppIconICO trop court (%d octets)", len(AppIconICO))
	}
	if !bytes.Equal(AppIconICO[:len(wantHeader)], wantHeader) {
		t.Fatalf("en-tête ICO attendu %x, reçu %x", wantHeader, AppIconICO[:len(wantHeader)])
	}
}
