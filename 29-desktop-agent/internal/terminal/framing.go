// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package terminal

import (
	"errors"
	"fmt"
	"unicode/utf8"

	"echo-desktop-agent/internal/config"
)

const (
	// MaxSessionIDBytes borne la longueur UTF-8 d'un identifiant de session terminal (encodée sur 1 octet).
	MaxSessionIDBytes = 128
)

var (
	// ErrInvalidSessionID signale un session_id vide, trop long ou non UTF-8.
	ErrInvalidSessionID = errors.New("invalid terminal session_id")
)

// ValidateSessionID vérifie qu'un identifiant de session est valide UTF-8 et tient dans 1..128 octets.
func ValidateSessionID(sessionID string) error {
	if len(sessionID) < 1 || len(sessionID) > MaxSessionIDBytes || !utf8.ValidString(sessionID) {
		return fmt.Errorf("%w: length must be 1..%d UTF-8 bytes", ErrInvalidSessionID, MaxSessionIDBytes)
	}
	return nil
}

// PackTerminalFrame encode une trame binaire canal 0x04 : [0x04][1B sid_len][sid_bytes UTF-8][payload].
func PackTerminalFrame(sessionID string, payload []byte) ([]byte, error) {
	if err := ValidateSessionID(sessionID); err != nil {
		return nil, err
	}
	sidLen := len(sessionID)
	pkt := make([]byte, 2+sidLen+len(payload))
	pkt[0] = config.ChanTerminal
	pkt[1] = byte(sidLen)
	copy(pkt[2:2+sidLen], sessionID)
	copy(pkt[2+sidLen:], payload)
	return pkt, nil
}

// UnpackTerminalFrame décode une trame binaire canal 0x04 : [0x04][1B sid_len][sid_bytes UTF-8][payload].
func UnpackTerminalFrame(pkt []byte) (sessionID string, payload []byte, ok bool) {
	if len(pkt) < 3 || pkt[0] != config.ChanTerminal {
		return "", nil, false
	}
	sidLen := int(pkt[1])
	if sidLen < 1 || sidLen > MaxSessionIDBytes || len(pkt) < 2+sidLen {
		return "", nil, false
	}
	sid := string(pkt[2 : 2+sidLen])
	if !utf8.ValidString(sid) {
		return "", nil, false
	}
	return sid, pkt[2+sidLen:], true
}
