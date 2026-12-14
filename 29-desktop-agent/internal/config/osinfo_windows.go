// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package config

import (
	"fmt"

	"golang.org/x/sys/windows"
)

func osPlatformLabel() string {
	v := windows.RtlGetVersion()
	if v != nil && v.MajorVersion == 10 {
		if v.BuildNumber >= 22000 {
			return fmt.Sprintf("Windows 11 (build %d)", v.BuildNumber)
		}
		return fmt.Sprintf("Windows 10 (build %d)", v.BuildNumber)
	}
	if v != nil && v.MajorVersion > 0 {
		return fmt.Sprintf("Windows %d.%d", v.MajorVersion, v.MinorVersion)
	}
	return "Windows 11/10"
}
