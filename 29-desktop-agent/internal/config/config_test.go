// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package config

import "testing"

func TestModesAndPermissions(t *testing.T) {
	if AgentVersion != "6.42.4.2" {
		t.Fatalf("unexpected AgentVersion: %q", AgentVersion)
	}
	if ChanTerminal != 0x04 {
		t.Fatalf("unexpected ChanTerminal: 0x%02x", ChanTerminal)
	}
	if TerminalMaxSessions != 8 {
		t.Fatalf("unexpected TerminalMaxSessions: %d", TerminalMaxSessions)
	}

	validModes := []string{
		ModeLocalOnly,
		ModeRemoteConsole,
		ModeUserView,
		ModeAgentView,
		ModeUserControl,
		ModeAgentControl,
	}
	for _, m := range validModes {
		if !IsValidMode(m) {
			t.Fatalf("IsValidMode(%q) = false, want true", m)
		}
	}
	if IsValidMode("invalid_mode") {
		t.Fatalf("IsValidMode(\"invalid_mode\") = true, want false")
	}

	if parsed, ok := ParseMode(" remote_console "); !ok || parsed != ModeRemoteConsole {
		t.Fatalf("ParseMode(remote_console) = (%q, %v)", parsed, ok)
	}
	if ModeLabel(ModeRemoteConsole) != "Remote Console" {
		t.Fatalf("ModeLabel(remote_console) = %q", ModeLabel(ModeRemoteConsole))
	}

	if AllowsTerminal(ModeLocalOnly) {
		t.Fatalf("AllowsTerminal(local_only) must be false")
	}
	for _, m := range []string{ModeRemoteConsole, ModeUserView, ModeAgentView, ModeUserControl, ModeAgentControl} {
		if !AllowsTerminal(m) {
			t.Fatalf("AllowsTerminal(%q) must be true", m)
		}
	}

	if AllowsViewerStream(ModeLocalOnly) || AllowsViewerStream(ModeRemoteConsole) {
		t.Fatalf("AllowsViewerStream must be false for local_only and remote_console")
	}
	for _, m := range []string{ModeUserView, ModeAgentView, ModeUserControl, ModeAgentControl} {
		if !AllowsViewerStream(m) {
			t.Fatalf("AllowsViewerStream(%q) must be true", m)
		}
	}

	if !MutatingActions["clipboard_read"] {
		t.Fatalf("MutatingActions[\"clipboard_read\"] must be true")
	}
}
