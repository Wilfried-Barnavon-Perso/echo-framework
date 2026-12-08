// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package config

import (
	"os"
	"path/filepath"
	"runtime"
)

// AgentVersion est la version embarquée de l'agent (surchargeable via -ldflags).
var AgentVersion = "6.38.2.1"

// Constantes SSOT alignées sur echo_constants.py (B2 — ECHO Remote Desktop).
const (
	ChanVideo byte = 0x01
	ChanAudio byte = 0x02

	ModePrivate = "private"
	ModeObserve = "observe"
	ModeControl = "control"

	PairURIScheme       = "echo-desktop"
	PairingFileName     = "echo-pairing.json"
	InstallerFileName   = "EchoDesktopAgent-Setup.exe"
	InstalledExeName    = "EchoDesktopAgent.exe"
	CredentialsFileName = "credentials.dpapi"
	IPCFileName         = "ipc.json"

	CaptureAudioMaxSec  = 20
	WaitMaxMs           = 10000
	DefaultHeartbeatSec = 25

	WSCloseAuthInvalidOrExpired = 4001
	WSCloseRevoked              = 4003
	WSCloseReplaced             = 4009
)

// ObserveActions liste les actions autorisées à partir du mode observe.
var ObserveActions = map[string]bool{
	"screenshot":     true,
	"list_monitors":  true,
	"select_monitor": true,
	"capture_audio":  true,
}

// MutatingActions liste les actions nécessitant le mode control.
var MutatingActions = map[string]bool{
	"click":           true,
	"move":            true,
	"drag":            true,
	"type_text":       true,
	"press_key":       true,
	"scroll":          true,
	"wait":            true,
	"clipboard_write": true,
}

// InstallDir retourne le répertoire d'installation utilisateur (%LOCALAPPDATA%\ECHO\DesktopAgent).
func InstallDir() string {
	base := os.Getenv("LOCALAPPDATA")
	if base == "" {
		if cfgDir, err := os.UserConfigDir(); err == nil && cfgDir != "" {
			base = cfgDir
		} else {
			base = os.TempDir()
		}
	}
	return filepath.Join(base, "ECHO", "DesktopAgent")
}

// InstalledExePath retourne le chemin complet de l'exécutable installé.
func InstalledExePath() string {
	return filepath.Join(InstallDir(), InstalledExeName)
}

// CredentialsPath retourne le chemin du fichier de secrets chiffré DPAPI.
func CredentialsPath() string {
	return filepath.Join(InstallDir(), CredentialsFileName)
}

// IPCFilePath retourne le chemin du fichier d'état IPC local.
func IPCFilePath() string {
	return filepath.Join(InstallDir(), IPCFileName)
}

// IsValidMode vérifie si le mode est un des 3 niveaux souverains supportés.
func IsValidMode(mode string) bool {
	return mode == ModePrivate || mode == ModeObserve || mode == ModeControl
}

// OSInfoString retourne la chaîne synthétique d'identification OS/architecture.
func OSInfoString() string {
	return osPlatformLabel() + " " + runtime.GOARCH
}
