// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package tray

import (
	"bytes"
	"context"
	"fmt"
	"image/color"
	"image/png"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"

	"echo-desktop-agent/internal/assets"
	"echo-desktop-agent/internal/config"
	"echo-desktop-agent/internal/installer"
	"echo-desktop-agent/internal/protocol"
)

const (
	wmUser          = 0x0400
	wmApp           = 0x8000
	wmTrayIcon      = wmUser + 1
	wmUpdateTray    = wmUser + 2
	wmAuthAlert     = wmUser + 3
	wmQuitTray      = wmUser + 4
	wmDoQuit        = wmApp + 3
	wmHotKey        = 0x0312
	wmCommand       = 0x0111
	wmDestroy       = 0x0002
	wmRButtonUp     = 0x0205
	wmLButtonDblClk = 0x0203

	nimAdd     = 0x00000000
	nimModify  = 0x00000001
	nimDelete  = 0x00000002
	nifMessage = 0x00000001
	nifIcon    = 0x00000002
	nifTip     = 0x00000004
	nifInfo    = 0x00000010
	niifInfo   = 0x00000001
	niifWarn   = 0x00000002

	mfString    = 0x00000000
	mfPopup     = 0x00000010
	mfSeparator = 0x00000800
	mfChecked   = 0x00000008
	mfGrayed    = 0x00000001

	tpmRightAlign  = 0x0008
	tpmBottomAlign = 0x0020
	tpmReturnCmd   = 0x0100

	modAlt      = 0x0001
	modControl  = 0x0002
	modShift    = 0x0004
	modNorepeat = 0x4000
	vkKeyP      = 0x50

	hotkeyKillSwitchID = 1

	cmdTogglePause      = 1001
	cmdModeLocalOnly    = 1002
	cmdModeUserView     = 1003
	cmdModeAgentView    = 1004
	cmdModeUserControl  = 1005
	cmdModeAgentControl = 1006
	cmdPairDialog       = 1007
	cmdAutoStart        = 1008
	cmdQuit             = 1009
	cmdUninstall        = 1010
	cmdInstallUpdate    = 1011
	cmdAbout             = 1012
	cmdAutoUpdate        = 1013
	cmdModeRemoteConsole = 1014
	cmdToggleClipboard   = 1015
	cmdMonitorBase       = 2000
)

var (
	modUser32  = syscall.NewLazyDLL("user32.dll")
	modShell32 = syscall.NewLazyDLL("shell32.dll")
	modGdi32   = syscall.NewLazyDLL("gdi32.dll")
	modKernel  = syscall.NewLazyDLL("kernel32.dll")

	procGetModuleHandleW        = modKernel.NewProc("GetModuleHandleW")
	procRegisterClassExW        = modUser32.NewProc("RegisterClassExW")
	procCreateWindowExW         = modUser32.NewProc("CreateWindowExW")
	procDestroyWindow           = modUser32.NewProc("DestroyWindow")
	procDefWindowProcW          = modUser32.NewProc("DefWindowProcW")
	procGetMessageW             = modUser32.NewProc("GetMessageW")
	procTranslateMessage        = modUser32.NewProc("TranslateMessage")
	procDispatchMessageW        = modUser32.NewProc("DispatchMessageW")
	procPostMessageW            = modUser32.NewProc("PostMessageW")
	procPostQuitMessage         = modUser32.NewProc("PostQuitMessage")
	procRegisterWindowMessageW  = modUser32.NewProc("RegisterWindowMessageW")
	procRegisterHotKey          = modUser32.NewProc("RegisterHotKey")
	procUnregisterHotKey        = modUser32.NewProc("UnregisterHotKey")
	procCreatePopupMenu         = modUser32.NewProc("CreatePopupMenu")
	procDestroyMenu             = modUser32.NewProc("DestroyMenu")
	procEndMenu                 = modUser32.NewProc("EndMenu")
	procAppendMenuW             = modUser32.NewProc("AppendMenuW")
	procTrackPopupMenu          = modUser32.NewProc("TrackPopupMenu")
	procSetForegroundWindow     = modUser32.NewProc("SetForegroundWindow")
	procGetCursorPos            = modUser32.NewProc("GetCursorPos")
	procCreateIconIndirect      = modUser32.NewProc("CreateIconIndirect")
	procDestroyIcon             = modUser32.NewProc("DestroyIcon")
	procShellNotifyIconW        = modShell32.NewProc("Shell_NotifyIconW")
	procCreateDIBSection        = modGdi32.NewProc("CreateDIBSection")
	procCreateBitmap            = modGdi32.NewProc("CreateBitmap")
	procDeleteObject            = modGdi32.NewProc("DeleteObject")
	procMessageBoxW             = modUser32.NewProc("MessageBoxW")
)

type wndClassExW struct {
	cbSize        uint32
	style         uint32
	lpfnWndProc   uintptr
	cbClsExtra    int32
	cbWndExtra    int32
	hInstance     uintptr
	hIcon         uintptr
	hCursor       uintptr
	hbrBackground uintptr
	lpszMenuName  *uint16
	lpszClassName *uint16
	hIconSm       uintptr
}

type point struct {
	x int32
	y int32
}

type msgWin struct {
	hwnd    uintptr
	message uint32
	wParam  uintptr
	lParam  uintptr
	time    uint32
	pt      point
}

type notifyIconDataW struct {
	cbSize           uint32
	hWnd             uintptr
	uID              uint32
	uFlags           uint32
	uCallbackMessage uint32
	hIcon            uintptr
	szTip            [128]uint16
	dwState          uint32
	dwStateMask      uint32
	szInfo           [256]uint16
	uVersion         uint32
	szInfoTitle      [64]uint16
	dwInfoFlags      uint32
	guidItem         [16]byte
	hBalloonIcon     uintptr
}

type iconInfo struct {
	fIcon    int32
	xHotspot uint32
	yHotspot uint32
	hbmMask  uintptr
	hbmColor uintptr
}

type bitmapInfoHeader struct {
	biSize          uint32
	biWidth         int32
	biHeight        int32
	biPlanes        uint16
	biBitCount      uint16
	biCompression   uint32
	biSizeImage     uint32
	biXPelsPerMeter int32
	biYPelsPerMeter int32
	biClrUsed       uint32
	biClrImportant  uint32
}

type bitmapInfo struct {
	bmiHeader bitmapInfoHeader
	bmiColors [1]uint32
}

type trayRuntime struct {
	client             *protocol.Client
	onPairInput        func(input string) error
	hwnd               uintptr
	wmTaskbarCreated   uint32
	iconGray           uintptr
	iconBlue           uintptr
	iconTeal           uintptr
	iconCyan           uintptr
	iconAmber          uintptr
	iconViolet         uintptr
	iconEmerald        uintptr
	mu                 sync.Mutex
	uninstalling       bool
	updating           bool
	pendingAutoUpdate  bool
	pendingBalloonTit  string
	pendingBalloonMsg  string
	pendingBalloonFlag uint32
}

var (
	activeTrayMu sync.Mutex
	activeTray   *trayRuntime
)

func copyUTF16(dst []uint16, s string) {
	u, _ := windows.UTF16FromString(s)
	n := len(dst) - 1
	if len(u) < n {
		copy(dst, u)
	} else if n > 0 {
		copy(dst[:n], u[:n])
		dst[n] = 0
	}
}

func createFallbackColoredIcon(r, g, b byte) uintptr {
	const size = 16
	var bmi bitmapInfo
	bmi.bmiHeader.biSize = uint32(unsafe.Sizeof(bmi.bmiHeader))
	bmi.bmiHeader.biWidth = size
	bmi.bmiHeader.biHeight = -size
	bmi.bmiHeader.biPlanes = 1
	bmi.bmiHeader.biBitCount = 32

	var bits unsafe.Pointer
	hColor, _, _ := procCreateDIBSection.Call(0, uintptr(unsafe.Pointer(&bmi)), 0, uintptr(unsafe.Pointer(&bits)), 0, 0)
	if hColor == 0 || bits == nil {
		return 0
	}
	defer procDeleteObject.Call(hColor)

	px := unsafe.Slice((*byte)(bits), size*size*4)
	cx, cy := 7.5, 7.5
	for y := 0; y < size; y++ {
		for x := 0; x < size; x++ {
			dx := float64(x) - cx
			dy := float64(y) - cy
			dist := dx*dx + dy*dy
			off := (y*size + x) * 4
			if dist <= 52.0 {
				if dist >= 34.0 {
					// Bordure blanche nette
					px[off+0] = 255
					px[off+1] = 255
					px[off+2] = 255
					px[off+3] = 255
				} else {
					px[off+0] = b
					px[off+1] = g
					px[off+2] = r
					px[off+3] = 255
				}
			} else {
				px[off+0] = 0
				px[off+1] = 0
				px[off+2] = 0
				px[off+3] = 0
			}
		}
	}

	hMask, _, _ := procCreateBitmap.Call(size, size, 1, 1, 0)
	if hMask == 0 {
		return 0
	}
	defer procDeleteObject.Call(hMask)

	ii := iconInfo{fIcon: 1, hbmMask: hMask, hbmColor: hColor}
	hIcon, _, _ := procCreateIconIndirect.Call(uintptr(unsafe.Pointer(&ii)))
	return hIcon
}

func createEchoStatusIcon(r, g, b byte) uintptr {
	const size = 32
	img, err := png.Decode(bytes.NewReader(assets.TrayLogoPNG))
	if err != nil {
		return createFallbackColoredIcon(r, g, b)
	}
	bounds := img.Bounds()
	if bounds.Dx() != size || bounds.Dy() != size {
		return createFallbackColoredIcon(r, g, b)
	}

	var bmi bitmapInfo
	bmi.bmiHeader.biSize = uint32(unsafe.Sizeof(bmi.bmiHeader))
	bmi.bmiHeader.biWidth = size
	bmi.bmiHeader.biHeight = -size
	bmi.bmiHeader.biPlanes = 1
	bmi.bmiHeader.biBitCount = 32

	var bits unsafe.Pointer
	hColor, _, _ := procCreateDIBSection.Call(0, uintptr(unsafe.Pointer(&bmi)), 0, uintptr(unsafe.Pointer(&bits)), 0, 0)
	if hColor == 0 || bits == nil {
		return createFallbackColoredIcon(r, g, b)
	}
	defer procDeleteObject.Call(hColor)

	px := unsafe.Slice((*byte)(bits), size*size*4)
	maskBits := make([]byte, (size/8)*size)
	maskStride := size / 8

	const badgeCX = 24.5
	const badgeCY = 24.5
	const badgeOuterR = 6.2
	const badgeWhiteR = 5.5
	const badgeInnerR = 4.4

	for y := 0; y < size; y++ {
		for x := 0; x < size; x++ {
			c := color.NRGBAModel.Convert(img.At(bounds.Min.X+x, bounds.Min.Y+y)).(color.NRGBA)
			pr, pg, pb, pa := c.R, c.G, c.B, c.A

			d := math.Hypot(float64(x)-badgeCX, float64(y)-badgeCY)
			if d <= badgeOuterR {
				if d <= badgeInnerR {
					pr, pg, pb, pa = r, g, b, 255
				} else if d <= badgeWhiteR {
					pr, pg, pb, pa = 255, 255, 255, 255
				} else {
					pr, pg, pb, pa = 15, 23, 42, 255
				}
			}

			off := (y*size + x) * 4
			px[off+0] = pb
			px[off+1] = pg
			px[off+2] = pr
			px[off+3] = pa
			if pa == 0 {
				maskBits[y*maskStride+(x/8)] |= 1 << uint(7-(x%8))
			}
		}
	}

	hMask, _, _ := procCreateBitmap.Call(size, size, 1, 1, uintptr(unsafe.Pointer(&maskBits[0])))
	if hMask == 0 {
		return createFallbackColoredIcon(r, g, b)
	}
	defer procDeleteObject.Call(hMask)

	ii := iconInfo{fIcon: 1, hbmMask: hMask, hbmColor: hColor}
	hIcon, _, _ := procCreateIconIndirect.Call(uintptr(unsafe.Pointer(&ii)))
	if hIcon == 0 {
		return createFallbackColoredIcon(r, g, b)
	}
	return hIcon
}

func (tr *trayRuntime) pickIconAndTip(st protocol.AgentStatus) (uintptr, string) {
	devName := st.DeviceName
	if devName == "" {
		devName = "ECHO Desktop"
	}
	if st.AuthError == "expired" {
		return tr.iconGray, fmt.Sprintf("%s — Token expired (re-pairing required)", devName)
	}
	if st.AuthError == "revoked" {
		return tr.iconGray, fmt.Sprintf("%s — Device revoked", devName)
	}
	if st.Paused || !st.Connected {
		if st.Paused {
			return tr.iconGray, fmt.Sprintf("%s — Paused", devName)
		}
		return tr.iconGray, fmt.Sprintf("%s — Disconnected", devName)
	}
	label := config.ModeLabel(st.Mode)
	switch st.Mode {
	case config.ModeRemoteConsole:
		return tr.iconTeal, fmt.Sprintf("%s — %s", devName, label)
	case config.ModeUserView:
		return tr.iconCyan, fmt.Sprintf("%s — %s", devName, label)
	case config.ModeAgentView:
		return tr.iconAmber, fmt.Sprintf("%s — %s", devName, label)
	case config.ModeUserControl:
		return tr.iconViolet, fmt.Sprintf("%s — %s", devName, label)
	case config.ModeAgentControl:
		return tr.iconEmerald, fmt.Sprintf("%s — %s", devName, label)
	default:
		return tr.iconBlue, fmt.Sprintf("%s — %s", devName, label)
	}
}

func (tr *trayRuntime) updateNotifyIcon(action uint32) {
	st := tr.client.Status()
	icon, tip := tr.pickIconAndTip(st)
	var nid notifyIconDataW
	nid.cbSize = uint32(unsafe.Sizeof(nid))
	nid.hWnd = tr.hwnd
	nid.uID = 1
	nid.uFlags = nifMessage | nifIcon | nifTip
	nid.uCallbackMessage = wmTrayIcon
	nid.hIcon = icon
	copyUTF16(nid.szTip[:], tip)
	_, _, _ = procShellNotifyIconW.Call(uintptr(action), uintptr(unsafe.Pointer(&nid)))
}

func (tr *trayRuntime) showBalloon(title, text string, flags uint32) {
	st := tr.client.Status()
	icon, tip := tr.pickIconAndTip(st)
	var nid notifyIconDataW
	nid.cbSize = uint32(unsafe.Sizeof(nid))
	nid.hWnd = tr.hwnd
	nid.uID = 1
	nid.uFlags = nifMessage | nifIcon | nifTip | nifInfo
	nid.uCallbackMessage = wmTrayIcon
	nid.hIcon = icon
	nid.dwInfoFlags = flags
	copyUTF16(nid.szTip[:], tip)
	copyUTF16(nid.szInfoTitle[:], title)
	copyUTF16(nid.szInfo[:], text)
	_, _, _ = procShellNotifyIconW.Call(nimModify, uintptr(unsafe.Pointer(&nid)))
}

func (tr *trayRuntime) postBalloon(title, text string, flags uint32) {
	tr.mu.Lock()
	tr.pendingBalloonTit = title
	tr.pendingBalloonMsg = text
	tr.pendingBalloonFlag = flags
	tr.mu.Unlock()
	if tr.hwnd != 0 {
		_, _, _ = procPostMessageW.Call(tr.hwnd, wmAuthAlert, 0, 0)
	}
}

func appendMenuStr(menu uintptr, flags uint32, id uintptr, label string) {
	p, _ := windows.UTF16PtrFromString(label)
	_, _, _ = procAppendMenuW.Call(menu, uintptr(flags), id, uintptr(unsafe.Pointer(p)))
}

func (tr *trayRuntime) showContextMenu() {
	st := tr.client.Status()
	hMenu, _, _ := procCreatePopupMenu.Call()
	if hMenu == 0 {
		return
	}
	defer procDestroyMenu.Call(hMenu)

	stateLabel := "Disconnected"
	if st.AuthError == "expired" {
		stateLabel = "Token expired"
	} else if st.AuthError == "revoked" {
		stateLabel = "Revoked"
	} else if st.Paused {
		stateLabel = "Paused"
	} else if st.Connected {
		stateLabel = "Connected"
	}
	devLabel := st.DeviceName
	if devLabel == "" {
		devLabel = "Device"
	}
	appendMenuStr(hMenu, mfString|mfGrayed, 0, fmt.Sprintf("ECHO Desktop v%s — %s (%s)", config.AgentVersion, devLabel, stateLabel))
	_, _, _ = procAppendMenuW.Call(hMenu, mfSeparator, 0, 0)

	upd := tr.client.AvailableUpdate()
	if upd.Version != "" {
		tr.mu.Lock()
		isUpdating := tr.updating
		tr.mu.Unlock()
		if isUpdating {
			appendMenuStr(hMenu, mfString|mfGrayed, 0, fmt.Sprintf("Updating to v%s…", upd.Version))
		} else {
			appendMenuStr(hMenu, mfString, cmdInstallUpdate, fmt.Sprintf("Install update (v%s)…", upd.Version))
		}
		_, _, _ = procAppendMenuW.Call(hMenu, mfSeparator, 0, 0)
	}

	if st.Paused {
		appendMenuStr(hMenu, mfString, cmdTogglePause, "Connect")
	} else {
		appendMenuStr(hMenu, mfString, cmdTogglePause, "Disconnect (Pause)")
	}

	_, _, _ = procAppendMenuW.Call(hMenu, mfSeparator, 0, 0)
	localFlags := uint32(mfString)
	remoteConsoleFlags := uint32(mfString)
	userViewFlags := uint32(mfString)
	agentViewFlags := uint32(mfString)
	userCtrlFlags := uint32(mfString)
	agentCtrlFlags := uint32(mfString)
	switch st.Mode {
	case config.ModeRemoteConsole:
		remoteConsoleFlags |= mfChecked
	case config.ModeUserView:
		userViewFlags |= mfChecked
	case config.ModeAgentView:
		agentViewFlags |= mfChecked
	case config.ModeUserControl:
		userCtrlFlags |= mfChecked
	case config.ModeAgentControl:
		agentCtrlFlags |= mfChecked
	default:
		localFlags |= mfChecked
	}
	appendMenuStr(hMenu, localFlags, cmdModeLocalOnly, "Local Only")
	appendMenuStr(hMenu, remoteConsoleFlags, cmdModeRemoteConsole, "Remote Console")
	appendMenuStr(hMenu, userViewFlags, cmdModeUserView, "User View")
	appendMenuStr(hMenu, agentViewFlags, cmdModeAgentView, "Agent View")
	appendMenuStr(hMenu, userCtrlFlags, cmdModeUserControl, "User Control")
	appendMenuStr(hMenu, agentCtrlFlags, cmdModeAgentControl, "Agent Control")

	cbFlags := uint32(mfString)
	if !config.AllowsViewerStream(st.Mode) {
		cbFlags |= mfGrayed
	} else if st.ClipboardEnabled {
		cbFlags |= mfChecked
	}
	appendMenuStr(hMenu, cbFlags, cmdToggleClipboard, "Clipboard sharing")

	hMonMenu, _, _ := procCreatePopupMenu.Call()
	if hMonMenu != 0 {
		if len(st.Monitors) == 0 {
			appendMenuStr(hMonMenu, mfString|mfGrayed, 0, "No display detected")
		} else {
			for _, m := range st.Monitors {
				mFlags := uint32(mfString)
				if m.ID == st.MonitorID {
					mFlags |= mfChecked
				}
				label := fmt.Sprintf("#%d %s (%dx%d)", m.ID, m.Name, m.Width, m.Height)
				appendMenuStr(hMonMenu, mFlags, uintptr(cmdMonitorBase+m.ID), label)
			}
		}
		appendMenuStr(hMenu, mfPopup, hMonMenu, "Active Monitor")
	}

	_, _, _ = procAppendMenuW.Call(hMenu, mfSeparator, 0, 0)
	appendMenuStr(hMenu, mfString, cmdPairDialog, "Pair / Re-pair…")

	autoFlags := uint32(mfString)
	if installer.IsAutoStartEnabled() {
		autoFlags |= mfChecked
	}
	appendMenuStr(hMenu, autoFlags, cmdAutoStart, "Start with Windows")

	autoUpdFlags := uint32(mfString)
	if installer.IsAutoUpdateEnabled() {
		autoUpdFlags |= mfChecked
	}
	appendMenuStr(hMenu, autoUpdFlags, cmdAutoUpdate, "Automatic updates")

	_, _, _ = procAppendMenuW.Call(hMenu, mfSeparator, 0, 0)
	appendMenuStr(hMenu, mfString, cmdAbout, "About ECHO Desktop Agent…")
	appendMenuStr(hMenu, mfString, cmdUninstall, "Uninstall ECHO Desktop Agent…")
	_, _, _ = procAppendMenuW.Call(hMenu, mfSeparator, 0, 0)
	appendMenuStr(hMenu, mfString, cmdQuit, "Quit")

	var pt point
	_, _, _ = procGetCursorPos.Call(uintptr(unsafe.Pointer(&pt)))
	_, _, _ = procSetForegroundWindow.Call(tr.hwnd)
	cmdID, _, _ := procTrackPopupMenu.Call(
		hMenu,
		tpmRightAlign|tpmBottomAlign|tpmReturnCmd,
		uintptr(pt.x),
		uintptr(pt.y),
		0,
		tr.hwnd,
		0,
	)
	if cmdID != 0 {
		tr.handleMenuCommand(int(cmdID))
	}
}

func (tr *trayRuntime) handleMenuCommand(id int) {
	switch id {
	case cmdTogglePause:
		st := tr.client.Status()
		tr.client.SetPaused(!st.Paused)
	case cmdModeLocalOnly:
		tr.client.SetLocalMode(config.ModeLocalOnly)
	case cmdModeRemoteConsole:
		tr.client.SetLocalMode(config.ModeRemoteConsole)
	case cmdModeUserView:
		tr.client.SetLocalMode(config.ModeUserView)
	case cmdModeAgentView:
		tr.client.SetLocalMode(config.ModeAgentView)
	case cmdModeUserControl:
		tr.client.SetLocalMode(config.ModeUserControl)
	case cmdModeAgentControl:
		tr.client.SetLocalMode(config.ModeAgentControl)
	case cmdToggleClipboard:
		st := tr.client.Status()
		if config.AllowsViewerStream(st.Mode) {
			tr.client.SetLocalClipboardEnabled(!st.ClipboardEnabled)
		}
	case cmdPairDialog:
		go tr.openPairPrompt()
	case cmdAutoStart:
		if err := installer.SetAutoStart(!installer.IsAutoStartEnabled()); err != nil {
			tr.postBalloon("ECHO Desktop — Settings error", err.Error(), niifWarn)
		}
	case cmdAutoUpdate:
		next := !installer.IsAutoUpdateEnabled()
		if err := installer.SetAutoUpdateEnabled(next); err != nil {
			tr.postBalloon("ECHO Desktop — Settings error", err.Error(), niifWarn)
		} else if next {
			tr.triggerOrDeferAutoUpdate()
		} else {
			tr.mu.Lock()
			tr.pendingAutoUpdate = false
			tr.mu.Unlock()
		}
	case cmdUninstall:
		go tr.confirmAndUninstall()
	case cmdInstallUpdate:
		go tr.handleInstallUpdate(false)
	case cmdAbout:
		go tr.showAbout()
	case cmdQuit:
		_, _, _ = procPostQuitMessage.Call(0)
	default:
		if id > cmdMonitorBase {
			tr.client.SetLocalMonitor(id - cmdMonitorBase)
		}
	}
}

func isIdleLocalMode(st protocol.AgentStatus) bool {
	return !st.Paused && (st.Mode == "" || st.Mode == config.ModeLocalOnly)
}

func (tr *trayRuntime) canAutoApply(upd protocol.UpdateInfo) bool {
	if upd.Version == "" || !installer.IsRunningFromInstallDir() || !installer.CanModifyInstallDir() {
		return false
	}
	s := installer.LoadSettings()
	return s.AutoUpdate && !installer.ShouldSkipAutoUpdate(s, upd.SHA256)
}

func (tr *trayRuntime) triggerOrDeferAutoUpdate() bool {
	upd := tr.client.AvailableUpdate()
	if !tr.canAutoApply(upd) {
		tr.mu.Lock()
		tr.pendingAutoUpdate = false
		tr.mu.Unlock()
		return false
	}
	if isIdleLocalMode(tr.client.Status()) {
		tr.mu.Lock()
		tr.pendingAutoUpdate = false
		busy := tr.updating || tr.uninstalling
		tr.mu.Unlock()
		if !busy {
			go tr.handleInstallUpdate(true)
		}
		return true
	}
	tr.mu.Lock()
	tr.pendingAutoUpdate = true
	tr.mu.Unlock()
	return true
}

func (tr *trayRuntime) handleInstallUpdate(isAuto bool) {
	tr.mu.Lock()
	if tr.updating || tr.uninstalling {
		tr.mu.Unlock()
		return
	}
	tr.updating = true
	if !isAuto {
		tr.pendingAutoUpdate = false
	}
	tr.mu.Unlock()

	resetUpdating := func() {
		tr.mu.Lock()
		tr.updating = false
		tr.mu.Unlock()
		if tr.hwnd != 0 {
			_, _, _ = procPostMessageW.Call(tr.hwnd, wmUpdateTray, 0, 0)
		}
	}

	upd := tr.client.AvailableUpdate()
	if upd.Version == "" {
		resetUpdating()
		return
	}

	if !installer.CanModifyInstallDir() {
		if isAuto {
			resetUpdating()
			return
		}
		cancelled, err := installer.RelaunchElevated(nil)
		if err == nil && !cancelled {
			if tr.hwnd != 0 {
				_, _, _ = procPostMessageW.Call(tr.hwnd, wmDoQuit, 0, 0)
			}
			time.AfterFunc(time.Second, func() {
				os.Exit(0)
			})
			return
		}
		resetUpdating()
		tr.postBalloon("ECHO Desktop — Update failed", "Administrator privileges are required to update the system installation.", niifWarn)
		return
	}

	creds := tr.client.Credentials()
	downloadURL, err := installer.BuildAgentDownloadURL(creds.WSURL)
	if err != nil {
		resetUpdating()
		tr.postBalloon("ECHO Desktop — Update failed", err.Error(), niifWarn)
		return
	}

	tmpPath := filepath.Join(config.InstallDir(), fmt.Sprintf("EchoDesktopAgent.exe.new.%d", os.Getpid()))
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()

	actualSHA, err := installer.DownloadAndVerifyUpdate(ctx, downloadURL, creds.Token, upd.SHA256, tmpPath)
	if err != nil {
		resetUpdating()
		tr.postBalloon("ECHO Desktop — Update failed", err.Error(), niifWarn)
		return
	}

	var prevAutoSHA string
	if isAuto {
		s := installer.LoadSettings()
		if !s.AutoUpdate || installer.ShouldSkipAutoUpdate(s, actualSHA) {
			_ = os.Remove(tmpPath)
			resetUpdating()
			return
		}
		if !isIdleLocalMode(tr.client.Status()) {
			_ = os.Remove(tmpPath)
			tr.mu.Lock()
			tr.pendingAutoUpdate = true
			tr.mu.Unlock()
			resetUpdating()
			return
		}
		prevAutoSHA = s.LastAutoUpdateSHA256
		_ = installer.RecordAutoUpdateApplied(actualSHA, upd.Version)
	}

	tr.client.SetPaused(true)
	time.Sleep(150 * time.Millisecond)

	if err := installer.ApplySelfUpdate(tmpPath, upd.Version); err != nil {
		if isAuto {
			_ = installer.RollbackAutoUpdateApplied(prevAutoSHA)
		}
		tr.client.SetPaused(false)
		resetUpdating()
		tr.postBalloon("ECHO Desktop — Update failed", err.Error(), niifWarn)
		return
	}

	if tr.hwnd != 0 {
		_, _, _ = procPostMessageW.Call(tr.hwnd, wmDoQuit, 0, 0)
	}
	time.AfterFunc(time.Second, func() {
		os.Exit(0)
	})
}

// showAbout affiche la boîte "About" (version, build, auteur, licence).
func (tr *trayRuntime) showAbout() {
	const (
		mbOK              = 0x00000000
		mbIconInformation = 0x00000040
		mbTopMost         = 0x00040000
	)
	scopeLabel := "User"
	if config.ActiveInstallScope() == config.InstallScopeSystem {
		if installer.IsElevated() {
			scopeLabel = "System (Elevated)"
		} else {
			scopeLabel = "System (Standard)"
		}
	}
	text := fmt.Sprintf(
		"ECHO Desktop Agent\n\nVersion: %s\nBuild: %s (%s/%s, %s)\nInstall: %s\nLocation: %s\nAuthor: %s\nLicense: %s\n\n%s",
		config.AgentVersion, config.AgentBuildDate, runtime.GOOS, runtime.GOARCH, runtime.Version(),
		scopeLabel, config.InstallDir(),
		config.AgentAuthor, config.AgentLicense, config.AgentCopyright,
	)
	msgPtr, _ := windows.UTF16PtrFromString(text)
	titlePtr, _ := windows.UTF16PtrFromString("About ECHO Desktop Agent")
	_, _, _ = procMessageBoxW.Call(0, uintptr(unsafe.Pointer(msgPtr)), uintptr(unsafe.Pointer(titlePtr)), mbOK|mbIconInformation|mbTopMost)
}

func (tr *trayRuntime) confirmAndUninstall() {
	tr.mu.Lock()
	if tr.uninstalling {
		tr.mu.Unlock()
		return
	}
	tr.uninstalling = true
	tr.mu.Unlock()
	defer func() {
		tr.mu.Lock()
		tr.uninstalling = false
		tr.mu.Unlock()
	}()

	const (
		mbYesNo        = 0x00000004
		mbIconQuestion = 0x00000020
		mbDefButton2   = 0x00000100
		mbTopMost      = 0x00040000
		mbOK           = 0x00000000
		mbIconError    = 0x00000010
		idYes          = 6
	)

	msgPtr, _ := windows.UTF16PtrFromString("Are you sure you want to uninstall ECHO Desktop Agent?\n\nThis will remove the application, local credentials, and system entries.")
	titlePtr, _ := windows.UTF16PtrFromString("Uninstall ECHO Desktop Agent")
	ret, _, _ := procMessageBoxW.Call(
		0,
		uintptr(unsafe.Pointer(msgPtr)),
		uintptr(unsafe.Pointer(titlePtr)),
		mbYesNo|mbIconQuestion|mbDefButton2|mbTopMost,
	)
	if ret != idYes {
		return
	}

	if err := installer.UninstallFromRunningInstance(); err != nil {
		errPtr, _ := windows.UTF16PtrFromString(fmt.Sprintf("Uninstall failed: %v", err))
		errTitPtr, _ := windows.UTF16PtrFromString("ECHO Desktop Agent — Error")
		_, _, _ = procMessageBoxW.Call(
			0,
			uintptr(unsafe.Pointer(errPtr)),
			uintptr(unsafe.Pointer(errTitPtr)),
			mbOK|mbIconError|mbTopMost,
		)
		return
	}

	tr.client.SetPaused(true)
	if tr.hwnd != 0 {
		_, _, _ = procPostMessageW.Call(tr.hwnd, wmDoQuit, 0, 0)
	}
	time.AfterFunc(time.Second, func() {
		os.Exit(0)
	})
}

func (tr *trayRuntime) openPairPrompt() {
	selfExe, _ := os.Executable()
	escapedExe := strings.ReplaceAll(selfExe, "'", "''")
	iconSnippet := ""
	if escapedExe != "" {
		iconSnippet = fmt.Sprintf("try { $form.Icon = [System.Drawing.Icon]::ExtractAssociatedIcon('%s') } catch {}", escapedExe)
	}

	psScript := fmt.Sprintf(`
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form = New-Object System.Windows.Forms.Form
$form.Text = 'ECHO Desktop Agent — Pairing'
$form.Size = New-Object System.Drawing.Size(520, 235)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.TopMost = $true
%s

$lbl = New-Object System.Windows.Forms.Label
$lbl.Location = New-Object System.Drawing.Point(14, 14)
$lbl.Size = New-Object System.Drawing.Size(480, 34)
$lbl.Text = "Paste the echo-desktop://pair?... link or enter the server pairing URL and ecp_v1 code:"
$form.Controls.Add($lbl)

$lblUri = New-Object System.Windows.Forms.Label
$lblUri.Location = New-Object System.Drawing.Point(14, 52)
$lblUri.Size = New-Object System.Drawing.Size(175, 20)
$lblUri.Text = 'echo-desktop:// link or server URL:'
$form.Controls.Add($lblUri)

$tbMain = New-Object System.Windows.Forms.TextBox
$tbMain.Location = New-Object System.Drawing.Point(195, 50)
$tbMain.Size = New-Object System.Drawing.Size(295, 22)
$form.Controls.Add($tbMain)

$lblCode = New-Object System.Windows.Forms.Label
$lblCode.Location = New-Object System.Drawing.Point(14, 86)
$lblCode.Size = New-Object System.Drawing.Size(175, 20)
$lblCode.Text = 'Code (if URL only):'
$form.Controls.Add($lblCode)

$tbCode = New-Object System.Windows.Forms.TextBox
$tbCode.Location = New-Object System.Drawing.Point(195, 84)
$tbCode.Size = New-Object System.Drawing.Size(295, 22)
$form.Controls.Add($tbCode)

$btnOk = New-Object System.Windows.Forms.Button
$btnOk.Location = New-Object System.Drawing.Point(315, 134)
$btnOk.Size = New-Object System.Drawing.Size(84, 28)
$btnOk.Text = 'Pair'
$btnOk.DialogResult = [System.Windows.Forms.DialogResult]::OK
$form.AcceptButton = $btnOk
$form.Controls.Add($btnOk)

$btnCancel = New-Object System.Windows.Forms.Button
$btnCancel.Location = New-Object System.Drawing.Point(406, 134)
$btnCancel.Size = New-Object System.Drawing.Size(84, 28)
$btnCancel.Text = 'Cancel'
$btnCancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
$form.CancelButton = $btnCancel
$form.Controls.Add($btnCancel)

if ($form.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
  $u = $tbMain.Text.Trim()
  $c = $tbCode.Text.Trim()
  if ($u -ne '') {
    if ($u.StartsWith('echo-desktop://')) {
      [Console]::Out.WriteLine($u)
    } elseif ($c -ne '') {
      [Console]::Out.WriteLine($u + '|' + $c)
    } else {
      [Console]::Out.WriteLine($u)
    }
  }
}
`, iconSnippet)
	cmd := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-WindowStyle", "Hidden", "-Command", psScript)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}
	out, err := cmd.Output()
	if err != nil {
		return
	}
	raw := strings.TrimSpace(string(out))
	if raw == "" || tr.onPairInput == nil {
		return
	}
	if err := tr.onPairInput(raw); err != nil {
		tr.postBalloon("ECHO pairing failed", err.Error(), niifWarn)
		return
	}
	tr.postBalloon("ECHO Desktop Agent", "Device paired successfully.", niifInfo)
}

var trayWndProcCB = syscall.NewCallback(func(hwnd uintptr, msg uint32, wParam, lParam uintptr) uintptr {
	activeTrayMu.Lock()
	tr := activeTray
	activeTrayMu.Unlock()

	if tr == nil {
		r, _, _ := procDefWindowProcW.Call(hwnd, uintptr(msg), wParam, lParam)
		return r
	}

	if tr.wmTaskbarCreated != 0 && msg == tr.wmTaskbarCreated {
		tr.updateNotifyIcon(nimAdd)
		return 0
	}

	switch msg {
	case wmTrayIcon:
		ev := uint32(lParam & 0xFFFF)
		if ev == wmRButtonUp {
			tr.showContextMenu()
			return 0
		}
		if ev == wmLButtonDblClk {
			st := tr.client.Status()
			if !st.Paused && st.Mode != config.ModeLocalOnly {
				tr.client.TriggerKillSwitch()
				tr.showBalloon("Kill-Switch activated", "Agent paused (disconnected). Resume connection from the Tray menu to reconnect.", niifInfo)
			} else {
				tr.showContextMenu()
			}
			return 0
		}
	case wmHotKey:
		if wParam == hotkeyKillSwitchID {
			tr.client.TriggerKillSwitch()
			tr.showBalloon("Kill-Switch (Ctrl+Alt+Shift+P)", "Agent paused (disconnected). Resume connection from the Tray menu to reconnect.", niifInfo)
			return 0
		}
	case wmUpdateTray:
		tr.updateNotifyIcon(nimModify)
		return 0
	case wmAuthAlert:
		tr.mu.Lock()
		tit := tr.pendingBalloonTit
		txt := tr.pendingBalloonMsg
		flg := tr.pendingBalloonFlag
		tr.mu.Unlock()
		if txt != "" {
			tr.showBalloon(tit, txt, flg)
		}
		return 0
	case wmQuitTray, wmDoQuit:
		_, _, _ = procEndMenu.Call()
		_, _, _ = procDestroyWindow.Call(hwnd)
		_, _, _ = procPostQuitMessage.Call(0)
		return 0
	case wmCommand:
		tr.handleMenuCommand(int(wParam & 0xFFFF))
		return 0
	case wmDestroy:
		_, _, _ = procPostQuitMessage.Call(0)
		return 0
	}

	r, _, _ := procDefWindowProcW.Call(hwnd, uintptr(msg), wParam, lParam)
	return r
})

// Run lance la boucle de messages Win32 du System Tray jusqu'à Quitter ou annulation de ctx.
func Run(ctx context.Context, client *protocol.Client, onPairInput func(input string) error) error {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()

	hInst, _, _ := procGetModuleHandleW.Call(0)
	clsName, _ := windows.UTF16PtrFromString("EchoDesktopTrayWindowClass")
	winTitle, _ := windows.UTF16PtrFromString("ECHO Desktop Agent")
	tbMsgName, _ := windows.UTF16PtrFromString("TaskbarCreated")

	tr := &trayRuntime{
		client:      client,
		onPairInput: onPairInput,
		iconGray:    createEchoStatusIcon(107, 114, 128),
		iconBlue:    createEchoStatusIcon(59, 130, 246),
		iconTeal:    createEchoStatusIcon(20, 184, 166),
		iconCyan:    createEchoStatusIcon(6, 182, 212),
		iconAmber:   createEchoStatusIcon(245, 158, 11),
		iconViolet:  createEchoStatusIcon(139, 92, 246),
		iconEmerald: createEchoStatusIcon(16, 185, 129),
	}
	tbMsg, _, _ := procRegisterWindowMessageW.Call(uintptr(unsafe.Pointer(tbMsgName)))
	tr.wmTaskbarCreated = uint32(tbMsg)

	defer func() {
		activeTrayMu.Lock()
		if activeTray == tr {
			activeTray = nil
		}
		activeTrayMu.Unlock()
		for _, ic := range []uintptr{tr.iconGray, tr.iconBlue, tr.iconTeal, tr.iconCyan, tr.iconAmber, tr.iconViolet, tr.iconEmerald} {
			if ic != 0 {
				_, _, _ = procDestroyIcon.Call(ic)
			}
		}
	}()

	activeTrayMu.Lock()
	activeTray = tr
	activeTrayMu.Unlock()

	wc := wndClassExW{
		cbSize:        uint32(unsafe.Sizeof(wndClassExW{})),
		lpfnWndProc:   trayWndProcCB,
		hInstance:     hInst,
		lpszClassName: clsName,
	}
	_, _, _ = procRegisterClassExW.Call(uintptr(unsafe.Pointer(&wc)))

	hwnd, _, callErr := procCreateWindowExW.Call(
		0,
		uintptr(unsafe.Pointer(clsName)),
		uintptr(unsafe.Pointer(winTitle)),
		0,
		0, 0, 0, 0,
		0, 0, hInst, 0,
	)
	if hwnd == 0 {
		return fmt.Errorf("CreateWindowExW tray failed: %w", callErr)
	}
	tr.hwnd = hwnd
	defer procDestroyWindow.Call(hwnd)

	tr.updateNotifyIcon(nimAdd)
	defer func() {
		var nid notifyIconDataW
		nid.cbSize = uint32(unsafe.Sizeof(nid))
		nid.hWnd = hwnd
		nid.uID = 1
		_, _, _ = procShellNotifyIconW.Call(nimDelete, uintptr(unsafe.Pointer(&nid)))
	}()

	if updatedVer := installer.ConsumePendingUpdateNotice(config.AgentVersion); updatedVer != "" {
		tr.postBalloon(
			"ECHO Desktop — Updated",
			fmt.Sprintf("Automatically updated to v%s.", updatedVer),
			niifInfo,
		)
	}

	_, _, _ = procRegisterHotKey.Call(hwnd, hotkeyKillSwitchID, modControl|modAlt|modShift|modNorepeat, vkKeyP)
	defer procUnregisterHotKey.Call(hwnd, hotkeyKillSwitchID)

	client.SetCallbacks(
		func(st protocol.AgentStatus) {
			if tr.hwnd != 0 {
				_, _, _ = procPostMessageW.Call(tr.hwnd, wmUpdateTray, 0, 0)
			}
			if isIdleLocalMode(st) {
				tr.mu.Lock()
				pending := tr.pendingAutoUpdate
				tr.mu.Unlock()
				if pending {
					tr.triggerOrDeferAutoUpdate()
				}
			}
		},
		func(reason string) {
			switch reason {
			case "expired":
				tr.postBalloon("ECHO Desktop — Token expired", "Inactive > 90 days. Click \"Pair / Re-pair…\".", niifWarn)
			case "revoked":
				tr.postBalloon("ECHO Desktop — Device revoked", "This device has been revoked from ECHO.", niifWarn)
			case "replaced":
				tr.postBalloon("ECHO Desktop — Session replaced", "Another instance took over (agent paused).", niifWarn)
			}
		},
	)
	client.SetOnRemoteModeChange(func(_ string, newMode string) {
		flags := uint32(niifInfo)
		if newMode == config.ModeAgentControl {
			flags = niifWarn
		}
		tr.postBalloon(
			"ECHO Desktop — Mode changed",
			fmt.Sprintf("New mode enabled from ECHO: %s.", config.ModeLabel(newMode)),
			flags,
		)
	})

	var notifiedVerMu sync.Mutex
	notifiedVer := ""
	notifyUpdate := func(upd protocol.UpdateInfo) {
		if upd.Version == "" {
			return
		}
		notifiedVerMu.Lock()
		already := notifiedVer == upd.Version
		if !already {
			notifiedVer = upd.Version
		}
		notifiedVerMu.Unlock()
		if already {
			return
		}
		if tr.hwnd != 0 {
			_, _, _ = procPostMessageW.Call(tr.hwnd, wmUpdateTray, 0, 0)
		}
		if tr.triggerOrDeferAutoUpdate() {
			return
		}
		tr.postBalloon(
			"ECHO Desktop — Update available",
			fmt.Sprintf("Version %s is available. Open the tray menu to install it.", upd.Version),
			niifInfo,
		)
	}
	client.SetOnUpdateAvailable(notifyUpdate)
	if upd := client.AvailableUpdate(); upd.Version != "" {
		notifyUpdate(upd)
	}

	go func() {
		<-ctx.Done()
		if tr.hwnd != 0 {
			_, _, _ = procPostMessageW.Call(tr.hwnd, wmQuitTray, 0, 0)
		}
	}()

	var msg msgWin
	for {
		ret, _, _ := procGetMessageW.Call(uintptr(unsafe.Pointer(&msg)), 0, 0, 0)
		if int32(ret) <= 0 {
			break
		}
		_, _, _ = procTranslateMessage.Call(uintptr(unsafe.Pointer(&msg)))
		_, _, _ = procDispatchMessageW.Call(uintptr(unsafe.Pointer(&msg)))
	}
	return nil
}
