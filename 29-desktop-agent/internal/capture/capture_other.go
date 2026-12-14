// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package capture

import (
	"errors"
	"image"
)

var errCaptureWindowsOnly = errors.New("GDI screen capture is only supported on Windows")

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

// StreamCapturer n'est supporté que sous Windows.
type StreamCapturer struct{}

// NewStreamCapturer instancie un capteur stub hors Windows.
func NewStreamCapturer() *StreamCapturer {
	return &StreamCapturer{}
}

// CaptureBGRA n'est supporté que sous Windows.
func (s *StreamCapturer) CaptureBGRA(_ MonitorInfo, _ bool) ([]byte, int, int, bool, error) {
	return nil, 0, 0, false, errCaptureWindowsOnly
}

// Close est sans effet hors Windows.
func (s *StreamCapturer) Close() {}
