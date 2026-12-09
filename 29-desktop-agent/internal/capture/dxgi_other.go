// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package capture

// ResolveDXGIOutputIndex n'est supporté que sous Windows.
func ResolveDXGIOutputIndex(_ MonitorInfo) (int, bool) {
	return 0, false
}
