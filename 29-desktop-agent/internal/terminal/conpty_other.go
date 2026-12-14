// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package terminal

import "errors"

func openPTYSession(_ string, _, _ int, _ func(string, []byte), _ func(string, int, string)) (ptySession, error) {
	return nil, errors.New("conpty terminal is only supported on Windows")
}
