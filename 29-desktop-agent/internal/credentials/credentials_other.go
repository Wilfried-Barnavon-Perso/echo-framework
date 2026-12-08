// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package credentials

import "errors"

var errDPAPIWindowsOnly = errors.New("chiffrement DPAPI disponible uniquement sous Windows")

// Protect n'est supporté que sous Windows.
func Protect(_ []byte) ([]byte, error) {
	return nil, errDPAPIWindowsOnly
}

// Unprotect n'est supporté que sous Windows.
func Unprotect(_ []byte) ([]byte, error) {
	return nil, errDPAPIWindowsOnly
}
