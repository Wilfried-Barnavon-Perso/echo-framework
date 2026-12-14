// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package terminal

import (
	"bytes"
	"strings"
	"testing"

	"echo-desktop-agent/internal/config"
)

func TestPackAndUnpackTerminalFrame(t *testing.T) {
	payload := []byte("echo hello\r\n\x1b[32mOK\x1b[0m")
	sid := "term-session-01"

	pkt, err := PackTerminalFrame(sid, payload)
	if err != nil {
		t.Fatalf("PackTerminalFrame failed: %v", err)
	}
	if pkt[0] != config.ChanTerminal {
		t.Fatalf("expected channel 0x%02x, got 0x%02x", config.ChanTerminal, pkt[0])
	}
	if int(pkt[1]) != len(sid) {
		t.Fatalf("expected sid_len=%d, got %d", len(sid), pkt[1])
	}

	gotSID, gotPayload, ok := UnpackTerminalFrame(pkt)
	if !ok {
		t.Fatalf("UnpackTerminalFrame returned ok=false")
	}
	if gotSID != sid {
		t.Fatalf("sessionID mismatch: got %q want %q", gotSID, sid)
	}
	if !bytes.Equal(gotPayload, payload) {
		t.Fatalf("payload mismatch: got %q want %q", gotPayload, payload)
	}
}

func TestPackTerminalFrameEmptyPayloadAndUTF8SessionID(t *testing.T) {
	sid := "sess-éàü-42"
	pkt, err := PackTerminalFrame(sid, nil)
	if err != nil {
		t.Fatalf("PackTerminalFrame failed: %v", err)
	}
	gotSID, gotPayload, ok := UnpackTerminalFrame(pkt)
	if !ok || gotSID != sid || len(gotPayload) != 0 {
		t.Fatalf("unexpected unpack: ok=%v sid=%q len=%d", ok, gotSID, len(gotPayload))
	}
}

func TestPackTerminalFrameValidationErrors(t *testing.T) {
	if _, err := PackTerminalFrame("", []byte("x")); err == nil {
		t.Fatalf("expected error for empty sessionID")
	}
	if _, err := PackTerminalFrame(strings.Repeat("a", 129), []byte("x")); err == nil {
		t.Fatalf("expected error for >128 byte sessionID")
	}
	if _, err := PackTerminalFrame(string([]byte{0xff, 0xfe}), []byte("x")); err == nil {
		t.Fatalf("expected error for invalid UTF-8 sessionID")
	}
	maxSID := strings.Repeat("b", 128)
	if pkt, err := PackTerminalFrame(maxSID, []byte("ok")); err != nil {
		t.Fatalf("expected 128-byte sessionID to succeed, got %v", err)
	} else if gotSID, gotPayload, ok := UnpackTerminalFrame(pkt); !ok || gotSID != maxSID || string(gotPayload) != "ok" {
		t.Fatalf("unpack 128-byte sessionID failed: ok=%v sidLen=%d payload=%q", ok, len(gotSID), gotPayload)
	}
}

func TestUnpackTerminalFrameMalformed(t *testing.T) {
	cases := [][]byte{
		nil,
		{},
		{config.ChanTerminal},
		{config.ChanTerminal, 0x01},
		{config.ChanVideo, 0x01, 'a', 'b'},
		{config.ChanTerminal, 0x00, 'a'},
		{config.ChanTerminal, 129, 'a'},
		{config.ChanTerminal, 0x05, 'a', 'b'},
		{config.ChanTerminal, 0x02, 0xff, 0xfe, 'x'},
	}
	for i, c := range cases {
		if sid, payload, ok := UnpackTerminalFrame(c); ok {
			t.Fatalf("case %d: expected ok=false, got sid=%q payload=%v", i, sid, payload)
		}
	}
}
