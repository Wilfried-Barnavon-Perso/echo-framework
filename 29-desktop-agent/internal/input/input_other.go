// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package input

import (
	"errors"

	"echo-desktop-agent/internal/capture"
)

var errInputWindowsOnly = errors.New("SendInput HID control is only supported on Windows")

// Controller est un stub hors Windows.
type Controller struct{}

// NewController retourne un contrôleur stub hors Windows.
func NewController() *Controller {
	return &Controller{}
}

// Move n'est supporté que sous Windows.
func (c *Controller) Move(_, _ float64, _ capture.MonitorInfo) error {
	return errInputWindowsOnly
}

// Click n'est supporté que sous Windows.
func (c *Controller) Click(_, _ float64, _ string, _ int, _ capture.MonitorInfo) error {
	return errInputWindowsOnly
}

// Drag n'est supporté que sous Windows.
func (c *Controller) Drag(_, _, _, _ float64, _ string, _ capture.MonitorInfo) error {
	return errInputWindowsOnly
}

// Scroll n'est supporté que sous Windows.
func (c *Controller) Scroll(_, _, _, _ float64, _ capture.MonitorInfo) error {
	return errInputWindowsOnly
}

// TypeText n'est supporté que sous Windows.
func (c *Controller) TypeText(_ string) error {
	return errInputWindowsOnly
}

// PressKey n'est supporté que sous Windows.
func (c *Controller) PressKey(_ string) error {
	return errInputWindowsOnly
}

// WriteClipboard n'est supporté que sous Windows.
func (c *Controller) WriteClipboard(_ string) error {
	return errInputWindowsOnly
}

// ReadClipboard n'est supporté que sous Windows.
func (c *Controller) ReadClipboard() (string, error) {
	return "", errInputWindowsOnly
}

// ReleaseAll n'est supporté que sous Windows.
func (c *Controller) ReleaseAll() error {
	return errInputWindowsOnly
}

// HandleUIInput n'est supporté que sous Windows.
func (c *Controller) HandleUIInput(_ map[string]any, _ capture.MonitorInfo) error {
	return errInputWindowsOnly
}
