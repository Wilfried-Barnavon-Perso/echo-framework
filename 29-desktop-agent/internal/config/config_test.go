// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package config

import (
	"path/filepath"
	"testing"
)

func TestModesAndPermissions(t *testing.T) {
	if AgentVersion != "6.43.9.2" {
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

func TestInstallScopesAndPaths(t *testing.T) {
	localAppData := filepath.Join(t.TempDir(), "local")
	programFiles := filepath.Join(t.TempDir(), "progfiles")
	t.Setenv("LOCALAPPDATA", localAppData)
	t.Setenv("ProgramFiles", programFiles)
	SetInstallScopeOverride("")
	t.Cleanup(func() {
		SetInstallScopeOverride("")
	})

	if got := ActiveInstallScope(); got != InstallScopeUser {
		t.Fatalf("ActiveInstallScope() default = %q, want %q", got, InstallScopeUser)
	}
	if InstallDir() != DataDir() {
		t.Fatalf("InstallDir() = %q, want DataDir() = %q", InstallDir(), DataDir())
	}

	SetInstallScopeOverride(InstallScopeSystem)
	if got := ActiveInstallScope(); got != InstallScopeSystem {
		t.Fatalf("ActiveInstallScope() override = %q, want %q", got, InstallScopeSystem)
	}
	sysDir := SystemInstallDir()
	dataDir := DataDir()
	if InstallDir() != sysDir {
		t.Fatalf("InstallDir() = %q, want SystemInstallDir() = %q", InstallDir(), sysDir)
	}
	if filepath.Dir(InstalledExePath()) != sysDir {
		t.Fatalf("InstalledExePath() = %q not in %q", InstalledExePath(), sysDir)
	}
	if filepath.Dir(FFmpegPath()) != sysDir {
		t.Fatalf("FFmpegPath() = %q not in %q", FFmpegPath(), sysDir)
	}
	if filepath.Dir(CredentialsPath()) != dataDir {
		t.Fatalf("CredentialsPath() = %q not in DataDir %q", CredentialsPath(), dataDir)
	}
	if filepath.Dir(IPCFilePath()) != dataDir {
		t.Fatalf("IPCFilePath() = %q not in DataDir %q", IPCFilePath(), dataDir)
	}
	if filepath.Dir(SettingsFilePath()) != dataDir {
		t.Fatalf("SettingsFilePath() = %q not in DataDir %q", SettingsFilePath(), dataDir)
	}

	if scope, ok := DetectScopeFromExePath(InstalledExePathForScope(InstallScopeSystem)); !ok || scope != InstallScopeSystem {
		t.Fatalf("DetectScopeFromExePath(system) = (%q, %v), want (%q, true)", scope, ok, InstallScopeSystem)
	}
	if scope, ok := DetectScopeFromExePath(InstalledExePathForScope(InstallScopeUser)); !ok || scope != InstallScopeUser {
		t.Fatalf("DetectScopeFromExePath(user) = (%q, %v), want (%q, true)", scope, ok, InstallScopeUser)
	}
}
