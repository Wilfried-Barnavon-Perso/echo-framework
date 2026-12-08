// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package capture

import (
	"errors"
	"image"
)

var errCaptureWindowsOnly = errors.New("capture écran GDI disponible uniquement sous Windows")

// InitDPIAwareness est sans effet hors Windows.
func InitDPIAwareness() {}

// ListMonitors n'est supporté que sous Windows.
func ListMonitors() ([]MonitorInfo, error) {
	return nil, errCaptureWindowsOnly
}

// CaptureMonitor n'est supporté que sous Windows.
func CaptureMonitor(_ MonitorInfo, _ bool) (*image.RGBA, error) {
	return nil, errCaptureWindowsOnly
}
