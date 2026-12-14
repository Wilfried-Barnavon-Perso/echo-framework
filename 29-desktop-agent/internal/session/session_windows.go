// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package session

import (
	"strings"
	"unsafe"

	"golang.org/x/sys/windows"
)

var (
	modUser32Session              = windows.NewLazySystemDLL("user32.dll")
	procOpenInputDesktop          = modUser32Session.NewProc("OpenInputDesktop")
	procGetUserObjectInformationW = modUser32Session.NewProc("GetUserObjectInformationW")
	procCloseDesktop              = modUser32Session.NewProc("CloseDesktop")
)

const (
	desktopReadObjects = 0x0001
	uoiName            = 2
)

// IsLocked indique si la session interactive Windows courante est verrouillée ou basculée sur un bureau sécurisé.
func IsLocked() bool {
	h, _, _ := procOpenInputDesktop.Call(0, 0, desktopReadObjects)
	if h == 0 {
		return true
	}
	defer procCloseDesktop.Call(h)

	var buf [256]uint16
	var needed uint32
	ret, _, _ := procGetUserObjectInformationW.Call(
		h,
		uoiName,
		uintptr(unsafe.Pointer(&buf[0])),
		uintptr(uint32(len(buf)*2)),
		uintptr(unsafe.Pointer(&needed)),
	)
	if ret == 0 {
		return true
	}
	return !strings.EqualFold(windows.UTF16ToString(buf[:]), "Default")
}
