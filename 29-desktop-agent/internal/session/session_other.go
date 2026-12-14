// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package session

// IsLocked retourne toujours false sur les plateformes non-Windows.
func IsLocked() bool { return false }
