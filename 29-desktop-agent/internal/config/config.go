// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package config

import (
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
)

// AgentVersion est la version embarquée de l'agent (surchargeable via -ldflags).
var AgentVersion = "6.43.9.1"

// AgentBuildDate est l'horodatage UTC du build (injecté via -ldflags, "dev" en build local).
var AgentBuildDate = "dev"

// Métadonnées légales affichées dans la boîte "About".
const (
	AgentAuthor    = "Wilfried BARNAVON"
	AgentLicense   = "Apache License 2.0"
	AgentCopyright = "© 2025-2026 Wilfried BARNAVON"
)

// Constantes SSOT alignées sur echo_constants.py (B2 — ECHO Remote Desktop).
const (
	ChanVideo    byte = 0x01
	ChanAudio    byte = 0x02
	ChanClip     byte = 0x03
	ChanTerminal byte = 0x04

	TerminalMaxSessions = 8

	ModeLocalOnly     = "local_only"
	ModeRemoteConsole = "remote_console"
	ModeUserView      = "user_view"
	ModeAgentView    = "agent_view"
	ModeUserControl  = "user_control"
	ModeAgentControl = "agent_control"

	PairURIScheme       = "echo-desktop"
	PairingFileName     = "echo-pairing.json"
	InstallerFileName   = "EchoDesktopAgent-Setup.exe"
	InstalledExeName    = "EchoDesktopAgent.exe"
	CredentialsFileName = "credentials.dpapi"
	IPCFileName         = "ipc.json"
	FFmpegExeName       = "ffmpeg.exe"
	FFmpegSHA256Name    = "ffmpeg.exe.sha256"
	SettingsFileName    = "settings.json"

	InstallScopeUser    = "user"
	InstallScopeSystem  = "system"
	ScheduledTaskFolder = `\ECHO`
	ScheduledTaskName   = "EchoDesktopAgent"
	ScheduledTaskPath   = `\ECHO\EchoDesktopAgent`

	ScreenshotMaxDim          = 1536
	ScreenshotCropMaxDim      = 768
	ClipChunkBytes            = 256 * 1024
	ClipMaxBytes              = 30 * 1024 * 1024
	LiveMinFPS                = 1
	LiveDefaultFPS            = 12
	LiveMaxFPS                = 24
	LiveMaxWindow             = 6
	ObserveMinFPS             = 0.01
	ObserveDefaultFPS         = 1.0
	ObserveMaxFPS             = 24.0
	ObserveMinDurationSec     = 0.5
	ObserveDefaultDurationSec = 3.0
	ObserveMaxDurationSec     = 120.0
	WaitMaxMs                 = 10000
	DefaultHeartbeatSec       = 25

	WSCloseAuthInvalidOrExpired = 4001
	WSCloseRevoked              = 4003
	WSCloseReplaced             = 4009
	WSCloseLocalOnly            = 4023
)

// ObserveActions liste les actions autorisées en mode d'observation IA.
var ObserveActions = map[string]bool{
	"screenshot":     true,
	"list_monitors":  true,
	"select_monitor": true,
	"observe_clip":   true,
	"record_start":   true,
	"record_stop":    true,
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
	"clipboard_read":  true,
}

var (
	installScopeMu       sync.RWMutex
	installScopeOverride string
)

// NormalizeInstallScope normalise un scope d'installation ("user" ou "system").
func NormalizeInstallScope(raw string) (string, bool) {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case InstallScopeUser:
		return InstallScopeUser, true
	case InstallScopeSystem:
		return InstallScopeSystem, true
	default:
		return "", false
	}
}

// UserInstallDir retourne le répertoire d'installation par utilisateur (%LOCALAPPDATA%\ECHO\DesktopAgent).
func UserInstallDir() string {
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

// SystemInstallDir retourne le répertoire d'installation système (%ProgramFiles%\ECHO\DesktopAgent).
func SystemInstallDir() string {
	base := strings.TrimSpace(os.Getenv("ProgramFiles"))
	if base == "" && runtime.GOOS == "windows" {
		base = strings.TrimSpace(os.Getenv("ProgramW6432"))
	}
	if base == "" {
		if runtime.GOOS == "windows" {
			base = filepath.Join("C:\\", "Program Files")
		} else {
			base = "/opt"
		}
	}
	return filepath.Join(base, "ECHO", "DesktopAgent")
}

// DataDir retourne le répertoire persistant des données utilisateur (%LOCALAPPDATA%\ECHO\DesktopAgent).
func DataDir() string {
	return UserInstallDir()
}

// InstallDirForScope retourne le répertoire d'installation correspondant au scope donné.
func InstallDirForScope(scope string) string {
	if scope == InstallScopeSystem {
		return SystemInstallDir()
	}
	return UserInstallDir()
}

// InstalledExePathForScope retourne le chemin complet de l'exécutable pour un scope donné.
func InstalledExePathForScope(scope string) string {
	return filepath.Join(InstallDirForScope(scope), InstalledExeName)
}

func canonicalDirPath(dir string) string {
	clean := filepath.Clean(strings.TrimSpace(dir))
	if resolved, err := filepath.EvalSymlinks(clean); err == nil && resolved != "" {
		return filepath.Clean(resolved)
	}
	return clean
}

// DetectScopeFromExePath déduit le scope d'installation à partir du chemin d'un exécutable.
func DetectScopeFromExePath(exePath string) (string, bool) {
	trimmed := strings.TrimSpace(exePath)
	if trimmed == "" {
		return "", false
	}
	parent := canonicalDirPath(filepath.Dir(trimmed))
	if strings.EqualFold(parent, canonicalDirPath(SystemInstallDir())) {
		return InstallScopeSystem, true
	}
	if strings.EqualFold(parent, canonicalDirPath(UserInstallDir())) {
		return InstallScopeUser, true
	}
	return "", false
}

// SetInstallScopeOverride force explicitement le scope actif pour le processus courant.
func SetInstallScopeOverride(scope string) {
	installScopeMu.Lock()
	defer installScopeMu.Unlock()
	if norm, ok := NormalizeInstallScope(scope); ok {
		installScopeOverride = norm
		return
	}
	installScopeOverride = ""
}

// GetInstallScopeOverride retourne la surcharge explicite de scope ou une chaîne vide.
func GetInstallScopeOverride() string {
	installScopeMu.RLock()
	defer installScopeMu.RUnlock()
	return installScopeOverride
}

// ActiveInstallScope détermine le scope d'installation actif (surcharge, exécutable courant, puis user).
func ActiveInstallScope() string {
	if ov := GetInstallScopeOverride(); ov != "" {
		return ov
	}
	if exePath, err := os.Executable(); err == nil && exePath != "" {
		if scope, ok := DetectScopeFromExePath(exePath); ok {
			return scope
		}
	}
	return InstallScopeUser
}

// InstallDir retourne le répertoire d'installation actif selon le scope détecté ou surchargé.
func InstallDir() string {
	return InstallDirForScope(ActiveInstallScope())
}

// InstalledExePath retourne le chemin complet de l'exécutable installé.
func InstalledExePath() string {
	return filepath.Join(InstallDir(), InstalledExeName)
}

// CredentialsPath retourne le chemin du fichier de secrets chiffré DPAPI.
func CredentialsPath() string {
	return filepath.Join(DataDir(), CredentialsFileName)
}

// IPCFilePath retourne le chemin du fichier d'état IPC local.
func IPCFilePath() string {
	return filepath.Join(DataDir(), IPCFileName)
}

// FFmpegPath retourne le chemin complet du binaire ffmpeg.exe extrait localement.
func FFmpegPath() string {
	return filepath.Join(InstallDir(), FFmpegExeName)
}

// FFmpegSHA256Path retourne le chemin du fichier marqueur SHA-256 du binaire ffmpeg.exe.
func FFmpegSHA256Path() string {
	return filepath.Join(InstallDir(), FFmpegSHA256Name)
}

// SettingsFilePath retourne le chemin du fichier JSON des préférences locales de l'agent.
func SettingsFilePath() string {
	return filepath.Join(DataDir(), SettingsFileName)
}

// IsValidMode vérifie si le mode est un des 6 niveaux canoniques supportés.
func IsValidMode(mode string) bool {
	switch mode {
	case ModeLocalOnly, ModeRemoteConsole, ModeUserView, ModeAgentView, ModeUserControl, ModeAgentControl:
		return true
	default:
		return false
	}
}

// ParseMode normalise un mode canonique ou un alias legacy vers la constante canonique.
func ParseMode(raw string) (string, bool) {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case ModeLocalOnly, "private":
		return ModeLocalOnly, true
	case ModeRemoteConsole, "remote-console":
		return ModeRemoteConsole, true
	case ModeUserView:
		return ModeUserView, true
	case ModeAgentView, "observe":
		return ModeAgentView, true
	case ModeUserControl:
		return ModeUserControl, true
	case ModeAgentControl, "control":
		return ModeAgentControl, true
	default:
		return "", false
	}
}

// NormalizeMode retourne un mode canonique valide avec repli vers ModeLocalOnly.
func NormalizeMode(raw string) string {
	if mode, ok := ParseMode(raw); ok {
		return mode
	}
	return ModeLocalOnly
}

// ModeLabel retourne le libellé canonique Option A correspondant au mode.
func ModeLabel(mode string) string {
	switch NormalizeMode(mode) {
	case ModeRemoteConsole:
		return "Remote Console"
	case ModeUserView:
		return "User View"
	case ModeAgentView:
		return "Agent View"
	case ModeUserControl:
		return "User Control"
	case ModeAgentControl:
		return "Agent Control"
	default:
		return "Local Only"
	}
}

// AllowsTerminal indique si l'accès au terminal distant est autorisé dans ce mode.
func AllowsTerminal(mode string) bool {
	return IsValidMode(mode) && mode != ModeLocalOnly
}

// AllowsViewerStream indique si la diffusion vidéo/audio vers le viewer est autorisée.
func AllowsViewerStream(mode string) bool {
	return IsValidMode(mode) && mode != ModeLocalOnly && mode != ModeRemoteConsole
}

// AllowsUIInput indique si le contrôle clavier/souris humain depuis l'UI est autorisé.
func AllowsUIInput(mode string) bool {
	return mode == ModeUserControl
}

// AllowsAIObserve indique si l'observation par l'agent IA est autorisée.
func AllowsAIObserve(mode string) bool {
	return mode == ModeAgentView || mode == ModeUserControl || mode == ModeAgentControl
}

// AllowsAIControl indique si les actions mutantes de l'agent IA sont autorisées.
func AllowsAIControl(mode string) bool {
	return mode == ModeAgentControl
}

// OSInfoString retourne la chaîne synthétique d'identification OS/architecture.
func OSInfoString() string {
	return osPlatformLabel() + " " + runtime.GOARCH
}

// ClampLiveFPS borne le framerate du flux live entre LiveMinFPS et LiveMaxFPS (LiveDefaultFPS si <= 0).
func ClampLiveFPS(fps int) int {
	if fps <= 0 {
		return LiveDefaultFPS
	}
	if fps < LiveMinFPS {
		return LiveMinFPS
	}
	if fps > LiveMaxFPS {
		return LiveMaxFPS
	}
	return fps
}
