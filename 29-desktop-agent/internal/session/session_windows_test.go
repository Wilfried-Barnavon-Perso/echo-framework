// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package session

import (
	"os"
	"testing"
)

func TestIsLockedFalseOnUnlockedDevSession(t *testing.T) {
	if os.Getenv("ECHO_SKIP_SESSION_TEST") != "" {
		t.Skip("ECHO_SKIP_SESSION_TEST is set")
	}
	if IsLocked() {
		t.Fatalf("expected IsLocked() == false on unlocked dev session")
	}
}
