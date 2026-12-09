// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package installer

import "errors"

var errInstallerWindowsOnly = errors.New("installer is only supported on Windows")

// IsRunningFromInstallDir retourne false hors Windows.
func IsRunningFromInstallDir() bool {
	return false
}

// InstallSelf n'est supporté que sous Windows.
func InstallSelf(_ bool) (string, error) {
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

// CleanupOldBinary est sans effet hors Windows.
func CleanupOldBinary() {}

// KillPreviousInstances est sans effet hors Windows.
func KillPreviousInstances() {}

// ApplySelfUpdate n'est supporté que sous Windows.
func ApplySelfUpdate(_, _ string) error {
	return errInstallerWindowsOnly
}
