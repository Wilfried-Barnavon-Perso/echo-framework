// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package installer

import (
	"errors"

	"echo-desktop-agent/internal/config"
)

var errInstallerWindowsOnly = errors.New("installer is only supported on Windows")

// IsElevated retourne false hors Windows.
func IsElevated() bool {
	return false
}

// CanModifyInstallDir retourne false hors Windows.
func CanModifyInstallDir() bool {
	return false
}

// RelaunchElevated n'est supporté que sous Windows.
func RelaunchElevated(_ []string) (bool, error) {
	return false, errInstallerWindowsOnly
}

// DetectInstalledScope retourne une chaîne vide hors Windows.
func DetectInstalledScope() string {
	return ""
}

// RunningInstallScope retourne une chaîne vide hors Windows.
func RunningInstallScope() string {
	return ""
}

// IsRunningFromInstallDir retourne false hors Windows.
func IsRunningFromInstallDir() bool {
	return false
}

// InstallSelf n'est supporté que sous Windows.
func InstallSelf(_ bool) (string, error) {
	return "", errInstallerWindowsOnly
}

// InstallSelfForScope n'est supporté que sous Windows.
func InstallSelfForScope(_ string, _ bool) (string, error) {
	return "", errInstallerWindowsOnly
}

// SetAutoStart n'est supporté que sous Windows.
func SetAutoStart(_ bool) error {
	return errInstallerWindowsOnly
}

// IsAutoStartEnabled retourne false hors Windows.
func IsAutoStartEnabled() bool {
	return false
}

// RunScheduledTask retourne false hors Windows.
func RunScheduledTask() bool {
	return false
}

// UninstallSelf n'est supporté que sous Windows.
func UninstallSelf() error {
	return errInstallerWindowsOnly
}

// UninstallFromRunningInstance est sans effet hors Windows.
func UninstallFromRunningInstance() error {
	return nil
}

// ConfirmInstallDialog retourne true par défaut hors Windows.
func ConfirmInstallDialog(_ bool, _, _ string) bool {
	return true
}

// PromptInstallOptions retourne le scope utilisateur par défaut hors Windows.
func PromptInstallOptions(existingScope, _ string) (bool, string) {
	if norm, ok := config.NormalizeInstallScope(existingScope); ok {
		return true, norm
	}
	return true, config.InstallScopeUser
}

// CleanupOldBinary est sans effet hors Windows.
func CleanupOldBinary() {}

// KillPreviousInstances est sans effet hors Windows.
func KillPreviousInstances() {}

// ApplySelfUpdate n'est supporté que sous Windows.
func ApplySelfUpdate(_, _ string) error {
	return errInstallerWindowsOnly
}

// ShowErrorDialog est sans effet hors Windows.
func ShowErrorDialog(_, _ string) {}
