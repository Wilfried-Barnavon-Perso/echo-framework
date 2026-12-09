// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package input

import (
	"errors"
	"fmt"
	"math"
	"os"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode/utf16"
	"unicode/utf8"
	"unsafe"

	"echo-desktop-agent/internal/capture"
)

const (
	inputMouse = 0
	inputKeybd = 1

	mouseEventMove        = 0x0001
	mouseEventLeftDown    = 0x0002
	mouseEventLeftUp      = 0x0004
	mouseEventRightDown   = 0x0008
	mouseEventRightUp     = 0x0010
	mouseEventMiddleDown  = 0x0020
	mouseEventMiddleUp    = 0x0040
	mouseEventWheel       = 0x0800
	mouseEventHWheel      = 0x1000
	mouseEventVirtualDesk = 0x4000
	mouseEventAbsolute    = 0x8000

	keyEventExtendedKey = 0x0001
	keyEventKeyUp       = 0x0002
	keyEventUnicode     = 0x0004

	smXVirtualScreen  = 76
	smYVirtualScreen  = 77
	smCXVirtualScreen = 78
	smCYVirtualScreen = 79

	cfUnicodeText         = 13
	gmemMoveable          = 0x0002
	maxClipboardReadBytes = 256 * 1024
	wheelDelta            = 120

	gaRoot                  = 2
	processQueryLimitedInfo = 0x1000
	tokenQuery              = 0x0008
	tokenIntegrityLevel     = 25
	errAccessDenied         = syscall.Errno(5)
)

var (
	modUser32   = syscall.NewLazyDLL("user32.dll")
	modKernel32 = syscall.NewLazyDLL("kernel32.dll")
	modAdvapi32 = syscall.NewLazyDLL("advapi32.dll")

	procSendInput                = modUser32.NewProc("SendInput")
	procGetSystemMetrics         = modUser32.NewProc("GetSystemMetrics")
	procMapVirtualKeyW           = modUser32.NewProc("MapVirtualKeyW")
	procOpenClipboard            = modUser32.NewProc("OpenClipboard")
	procCloseClipboard           = modUser32.NewProc("CloseClipboard")
	procEmptyClipboard           = modUser32.NewProc("EmptyClipboard")
	procSetClipboardData         = modUser32.NewProc("SetClipboardData")
	procGetClipboardData         = modUser32.NewProc("GetClipboardData")
	procIsClipboardFormatAvailable = modUser32.NewProc("IsClipboardFormatAvailable")
	procGetForegroundWindow      = modUser32.NewProc("GetForegroundWindow")
	procWindowFromPoint          = modUser32.NewProc("WindowFromPoint")
	procGetWindowThreadProcessId = modUser32.NewProc("GetWindowThreadProcessId")
	procGetAncestor              = modUser32.NewProc("GetAncestor")

	procGlobalAlloc       = modKernel32.NewProc("GlobalAlloc")
	procGlobalFree        = modKernel32.NewProc("GlobalFree")
	procGlobalLock        = modKernel32.NewProc("GlobalLock")
	procGlobalUnlock      = modKernel32.NewProc("GlobalUnlock")
	procGlobalSize        = modKernel32.NewProc("GlobalSize")
	procRtlMoveMemory     = modKernel32.NewProc("RtlMoveMemory")
	procGetCurrentProcess = modKernel32.NewProc("GetCurrentProcess")
	procOpenProcess       = modKernel32.NewProc("OpenProcess")
	procCloseHandle       = modKernel32.NewProc("CloseHandle")

	procOpenProcessToken        = modAdvapi32.NewProc("OpenProcessToken")
	procGetTokenInformation     = modAdvapi32.NewProc("GetTokenInformation")
	procGetSidSubAuthorityCount = modAdvapi32.NewProc("GetSidSubAuthorityCount")
	procGetSidSubAuthority      = modAdvapi32.NewProc("GetSidSubAuthority")

	selfIntegrityOnce sync.Once
	selfIntegrityRID  uint32
	selfIntegrityOK   bool
)

type winSIDAndAttributes struct {
	Sid        uintptr
	Attributes uint32
}

type winTokenMandatoryLabel struct {
	Label winSIDAndAttributes
}

// winMouseInput correspond exactement à INPUT{INPUT_MOUSE, MOUSEINPUT} sur Windows amd64 (40 octets).
type winMouseInput struct {
	inputType uint32
	_         uint32
	dx        int32
	dy        int32
	mouseData uint32
	dwFlags   uint32
	time      uint32
	_         uint32
	extraInfo uintptr
}

// winKeybdInput correspond exactement à INPUT{INPUT_KEYBOARD, KEYBDINPUT} sur Windows amd64 (40 octets).
type winKeybdInput struct {
	inputType uint32
	_         uint32
	wVk       uint16
	wScan     uint16
	dwFlags   uint32
	time      uint32
	_         uint32
	extraInfo uintptr
	_         [8]byte
}

// Controller injecte de façon thread-safe souris, clavier et presse-papier Windows via SendInput.
type Controller struct {
	mu             sync.Mutex
	pressedButtons uint32
	pressedVKs     map[uint16]bool
	activeCodeVK   map[string]uint16
}

// NewController initialise un contrôleur HID Windows.
func NewController() *Controller {
	return &Controller{
		pressedVKs:   make(map[uint16]bool),
		activeCodeVK: make(map[string]uint16),
	}
}

func sendMouseInputs(events ...winMouseInput) error {
	if len(events) == 0 {
		return nil
	}
	r1, _, callErr := procSendInput.Call(
		uintptr(len(events)),
		uintptr(unsafe.Pointer(&events[0])),
		unsafe.Sizeof(events[0]),
	)
	if int(r1) != len(events) {
		return fmt.Errorf("incomplete mouse SendInput (%d/%d): %w", r1, len(events), callErr)
	}
	return nil
}

func sendKeybdInputs(events ...winKeybdInput) error {
	if len(events) == 0 {
		return nil
	}
	r1, _, callErr := procSendInput.Call(
		uintptr(len(events)),
		uintptr(unsafe.Pointer(&events[0])),
		unsafe.Sizeof(events[0]),
	)
	if int(r1) != len(events) {
		return fmt.Errorf("incomplete keyboard SendInput (%d/%d): %w", r1, len(events), callErr)
	}
	return nil
}

func screenToVirtualAbs(x, y int) (int32, int32) {
	vx0, _, _ := procGetSystemMetrics.Call(smXVirtualScreen)
	vy0, _, _ := procGetSystemMetrics.Call(smYVirtualScreen)
	vw, _, _ := procGetSystemMetrics.Call(smCXVirtualScreen)
	vh, _, _ := procGetSystemMetrics.Call(smCYVirtualScreen)

	ox := int(int32(vx0))
	oy := int(int32(vy0))
	w := int(int32(vw))
	h := int(int32(vh))
	if w <= 1 {
		w = 2
	}
	if h <= 1 {
		h = 2
	}

	ax := math.Round(float64(x-ox) * 65535.0 / float64(w-1))
	ay := math.Round(float64(y-oy) * 65535.0 / float64(h-1))
	if ax < 0 {
		ax = 0
	} else if ax > 65535 {
		ax = 65535
	}
	if ay < 0 {
		ay = 0
	} else if ay > 65535 {
		ay = 65535
	}
	return int32(ax), int32(ay)
}

func moveVirtualScreen(x, y int) error {
	ax, ay := screenToVirtualAbs(x, y)
	return sendMouseInputs(winMouseInput{
		inputType: inputMouse,
		dx:        ax,
		dy:        ay,
		dwFlags:   mouseEventMove | mouseEventAbsolute | mouseEventVirtualDesk,
	})
}

func buttonFlags(button string) (downFlag uint32, upFlag uint32, bit uint32, err error) {
	switch strings.ToLower(strings.TrimSpace(button)) {
	case "", "left":
		return mouseEventLeftDown, mouseEventLeftUp, 1, nil
	case "right":
		return mouseEventRightDown, mouseEventRightUp, 2, nil
	case "middle":
		return mouseEventMiddleDown, mouseEventMiddleUp, 4, nil
	default:
		return 0, 0, 0, fmt.Errorf("unknown mouse button: %s", button)
	}
}

func buildKeybdEvent(vk, scan uint16, extended, down bool) winKeybdInput {
	if scan == 0 {
		mapped, _, _ := procMapVirtualKeyW.Call(uintptr(vk), 0)
		scan = uint16(mapped)
	}
	var flags uint32
	if extended {
		flags |= keyEventExtendedKey
	}
	if !down {
		flags |= keyEventKeyUp
	}
	return winKeybdInput{
		inputType: inputKeybd,
		wVk:       vk,
		wScan:     scan,
		dwFlags:   flags,
	}
}

func isIntegrityBlocked(targetRID, selfRID uint32) bool {
	return selfRID > 0 && targetRID > selfRID
}

func queryTokenIntegrityRID(hToken uintptr) (uint32, bool) {
	var needed uint32
	_, _, _ = procGetTokenInformation.Call(hToken, tokenIntegrityLevel, 0, 0, uintptr(unsafe.Pointer(&needed)))
	if needed == 0 {
		return 0, false
	}
	buf := make([]byte, needed)
	r1, _, _ := procGetTokenInformation.Call(
		hToken,
		tokenIntegrityLevel,
		uintptr(unsafe.Pointer(&buf[0])),
		uintptr(needed),
		uintptr(unsafe.Pointer(&needed)),
	)
	if r1 == 0 || len(buf) < int(unsafe.Sizeof(winTokenMandatoryLabel{})) {
		return 0, false
	}
	tml := (*winTokenMandatoryLabel)(unsafe.Pointer(&buf[0]))
	if tml.Label.Sid == 0 {
		return 0, false
	}
	cntPtr, _, _ := procGetSidSubAuthorityCount.Call(tml.Label.Sid)
	if cntPtr == 0 {
		runtime.KeepAlive(buf)
		return 0, false
	}
	var count uint8
	_, _, _ = procRtlMoveMemory.Call(uintptr(unsafe.Pointer(&count)), cntPtr, unsafe.Sizeof(count))
	if count == 0 {
		runtime.KeepAlive(buf)
		return 0, false
	}
	ridPtr, _, _ := procGetSidSubAuthority.Call(tml.Label.Sid, uintptr(count-1))
	if ridPtr == 0 {
		runtime.KeepAlive(buf)
		return 0, false
	}
	var rid uint32
	_, _, _ = procRtlMoveMemory.Call(uintptr(unsafe.Pointer(&rid)), ridPtr, unsafe.Sizeof(rid))
	runtime.KeepAlive(buf)
	return rid, true
}

func getSelfIntegrityRID() (uint32, bool) {
	selfIntegrityOnce.Do(func() {
		hProc, _, _ := procGetCurrentProcess.Call()
		var hTok uintptr
		r1, _, _ := procOpenProcessToken.Call(hProc, tokenQuery, uintptr(unsafe.Pointer(&hTok)))
		if r1 == 0 || hTok == 0 {
			return
		}
		defer procCloseHandle.Call(hTok)
		selfIntegrityRID, selfIntegrityOK = queryTokenIntegrityRID(hTok)
	})
	return selfIntegrityRID, selfIntegrityOK
}

func checkWindowUIPI(hwnd uintptr) error {
	if hwnd == 0 {
		return nil
	}
	if root, _, _ := procGetAncestor.Call(hwnd, gaRoot); root != 0 {
		hwnd = root
	}
	var targetPID uint32
	_, _, _ = procGetWindowThreadProcessId.Call(hwnd, uintptr(unsafe.Pointer(&targetPID)))
	if targetPID == 0 || targetPID == uint32(os.Getpid()) {
		return nil
	}
	hProc, _, openErr := procOpenProcess.Call(processQueryLimitedInfo, 0, uintptr(targetPID))
	if hProc == 0 {
		if errors.Is(openErr, errAccessDenied) {
			return ErrUIPIBlocked
		}
		return nil
	}
	defer procCloseHandle.Call(hProc)

	var hTok uintptr
	r1, _, tokErr := procOpenProcessToken.Call(hProc, tokenQuery, uintptr(unsafe.Pointer(&hTok)))
	if r1 == 0 {
		if errors.Is(tokErr, errAccessDenied) {
			return ErrUIPIBlocked
		}
		return nil
	}
	defer procCloseHandle.Call(hTok)

	targetRID, okT := queryTokenIntegrityRID(hTok)
	selfRID, okS := getSelfIntegrityRID()
	if okT && okS && isIntegrityBlocked(targetRID, selfRID) {
		return ErrUIPIBlocked
	}
	return nil
}

func checkPointUIPI(sx, sy int) error {
	pt := uintptr(uint64(uint32(int32(sy)))<<32 | uint64(uint32(int32(sx))))
	hwnd, _, _ := procWindowFromPoint.Call(pt)
	return checkWindowUIPI(hwnd)
}

func checkForegroundUIPI() error {
	hwnd, _, _ := procGetForegroundWindow.Call()
	return checkWindowUIPI(hwnd)
}

// Move déplace le curseur aux coordonnées normalisées 0..1000 du moniteur actif.
func (c *Controller) Move(normX, normY float64, mon capture.MonitorInfo) error {
	sx, sy := MapNormalizedToMonitor(normX, normY, mon)
	c.mu.Lock()
	defer c.mu.Unlock()
	if err := checkPointUIPI(sx, sy); err != nil {
		return err
	}
	return moveVirtualScreen(sx, sy)
}

// Click clique aux coordonnées normalisées 0..1000 du moniteur actif.
func (c *Controller) Click(normX, normY float64, button string, clicks int, mon capture.MonitorInfo) error {
	downFlag, upFlag, _, err := buttonFlags(button)
	if err != nil {
		return err
	}
	if clicks < 1 {
		clicks = 1
	} else if clicks > 3 {
		clicks = 3
	}
	sx, sy := MapNormalizedToMonitor(normX, normY, mon)
	ax, ay := screenToVirtualAbs(sx, sy)

	c.mu.Lock()
	defer c.mu.Unlock()

	if err := checkPointUIPI(sx, sy); err != nil {
		return err
	}
	if err := moveVirtualScreen(sx, sy); err != nil {
		return err
	}
	for i := 0; i < clicks; i++ {
		if err := sendMouseInputs(
			winMouseInput{inputType: inputMouse, dx: ax, dy: ay, dwFlags: downFlag | mouseEventAbsolute | mouseEventVirtualDesk},
			winMouseInput{inputType: inputMouse, dx: ax, dy: ay, dwFlags: upFlag | mouseEventAbsolute | mouseEventVirtualDesk},
		); err != nil {
			return err
		}
		if i+1 < clicks {
			time.Sleep(25 * time.Millisecond)
		}
	}
	return nil
}

// Drag effectue un glisser-déposer interpolé entre deux coordonnées normalisées 0..1000.
func (c *Controller) Drag(x1, y1, x2, y2 float64, button string, mon capture.MonitorInfo) error {
	downFlag, upFlag, bit, err := buttonFlags(button)
	if err != nil {
		return err
	}
	sx1, sy1 := MapNormalizedToMonitor(x1, y1, mon)
	sx2, sy2 := MapNormalizedToMonitor(x2, y2, mon)

	c.mu.Lock()
	defer c.mu.Unlock()

	if err := checkPointUIPI(sx1, sy1); err != nil {
		return err
	}
	if err := moveVirtualScreen(sx1, sy1); err != nil {
		return err
	}
	ax1, ay1 := screenToVirtualAbs(sx1, sy1)
	if err := sendMouseInputs(winMouseInput{
		inputType: inputMouse,
		dx:        ax1,
		dy:        ay1,
		dwFlags:   downFlag | mouseEventAbsolute | mouseEventVirtualDesk,
	}); err != nil {
		return err
	}
	c.pressedButtons |= bit

	const steps = 8
	for i := 1; i <= steps; i++ {
		t := float64(i) / float64(steps)
		ix := int(math.Round(float64(sx1) + float64(sx2-sx1)*t))
		iy := int(math.Round(float64(sy1) + float64(sy2-sy1)*t))
		_ = moveVirtualScreen(ix, iy)
		time.Sleep(15 * time.Millisecond)
	}

	ax2, ay2 := screenToVirtualAbs(sx2, sy2)
	err = sendMouseInputs(winMouseInput{
		inputType: inputMouse,
		dx:        ax2,
		dy:        ay2,
		dwFlags:   upFlag | mouseEventAbsolute | mouseEventVirtualDesk,
	})
	c.pressedButtons &^= bit
	return err
}

// Scroll effectue un défilement vertical/horizontal à la position normalisée donnée.
func (c *Controller) Scroll(normX, normY, dx, dy float64, mon capture.MonitorInfo) error {
	sx, sy := MapNormalizedToMonitor(normX, normY, mon)

	c.mu.Lock()
	defer c.mu.Unlock()

	if err := checkPointUIPI(sx, sy); err != nil {
		return err
	}
	if err := moveVirtualScreen(sx, sy); err != nil {
		return err
	}
	var events []winMouseInput
	if dy != 0 {
		events = append(events, winMouseInput{
			inputType: inputMouse,
			mouseData: uint32(int32(math.Round(-dy * wheelDelta))),
			dwFlags:   mouseEventWheel,
		})
	}
	if dx != 0 {
		events = append(events, winMouseInput{
			inputType: inputMouse,
			mouseData: uint32(int32(math.Round(dx * wheelDelta))),
			dwFlags:   mouseEventHWheel,
		})
	}
	return sendMouseInputs(events...)
}

// TypeText saisit une chaîne Unicode complète via KEYEVENTF_UNICODE et touches de contrôle réelles.
func (c *Controller) TypeText(text string) error {
	if text == "" {
		return nil
	}
	segs := SplitTypedText(text)
	if len(segs) == 0 {
		return nil
	}

	c.mu.Lock()
	defer c.mu.Unlock()
	if err := checkForegroundUIPI(); err != nil {
		return err
	}

	for _, seg := range segs {
		if seg.Combo != "" {
			if err := c.pressComboLocked(seg.Combo); err != nil {
				return err
			}
			continue
		}
		if seg.Text != "" {
			if err := c.sendUnicodeRunesLocked(seg.Text); err != nil {
				return err
			}
		}
	}
	return nil
}

func (c *Controller) sendUnicodeRunesLocked(text string) error {
	if text == "" {
		return nil
	}
	units := utf16.Encode([]rune(text))
	if len(units) == 0 {
		return nil
	}
	events := make([]winKeybdInput, 0, len(units)*2)
	for _, u := range units {
		events = append(events,
			winKeybdInput{inputType: inputKeybd, wScan: u, dwFlags: keyEventUnicode},
			winKeybdInput{inputType: inputKeybd, wScan: u, dwFlags: keyEventUnicode | keyEventKeyUp},
		)
	}
	return sendKeybdInputs(events...)
}

func (c *Controller) pressComboLocked(combo string) error {
	codes := ParseKeyCombo(combo)
	if len(codes) == 0 {
		return errors.New("empty key combination")
	}

	type resolvedKey struct {
		vk       uint16
		scan     uint16
		extended bool
	}
	keys := make([]resolvedKey, 0, len(codes))
	for _, code := range codes {
		vk, scan, ext, ok := CodeToVK(code)
		if !ok {
			return fmt.Errorf("unknown key: %s", code)
		}
		keys = append(keys, resolvedKey{vk: vk, scan: scan, extended: ext})
	}

	for _, k := range keys {
		if err := sendKeybdInputs(buildKeybdEvent(k.vk, k.scan, k.extended, true)); err != nil {
			return err
		}
	}
	time.Sleep(15 * time.Millisecond)
	for i := len(keys) - 1; i >= 0; i-- {
		k := keys[i]
		_ = sendKeybdInputs(buildKeybdEvent(k.vk, k.scan, k.extended, false))
	}
	return nil
}

// PressKey simule une touche ou combinaison (ex: "Ctrl+Shift+T", "Enter").
func (c *Controller) PressKey(combo string) error {
	c.mu.Lock()
	defer c.mu.Unlock()

	if err := checkForegroundUIPI(); err != nil {
		return err
	}
	return c.pressComboLocked(combo)
}

// WriteClipboard écrit du texte UTF-16 dans le presse-papier Windows (CF_UNICODETEXT).
func (c *Controller) WriteClipboard(text string) error {
	units := utf16.Encode([]rune(text))
	units = append(units, 0)
	byteLen := len(units) * 2

	c.mu.Lock()
	defer c.mu.Unlock()

	opened := false
	for attempt := 0; attempt < 5; attempt++ {
		r1, _, _ := procOpenClipboard.Call(0)
		if r1 != 0 {
			opened = true
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	if !opened {
		return errors.New("unable to open Windows clipboard")
	}
	defer procCloseClipboard.Call()

	_, _, _ = procEmptyClipboard.Call()

	hMem, _, callErr := procGlobalAlloc.Call(gmemMoveable, uintptr(byteLen))
	if hMem == 0 {
		return fmt.Errorf("GlobalAlloc failed: %w", callErr)
	}
	ptr, _, callErr := procGlobalLock.Call(hMem)
	if ptr == 0 {
		_, _, _ = procGlobalFree.Call(hMem)
		return fmt.Errorf("GlobalLock failed: %w", callErr)
	}
	_, _, _ = procRtlMoveMemory.Call(ptr, uintptr(unsafe.Pointer(&units[0])), uintptr(byteLen))
	runtime.KeepAlive(units)
	_, _, _ = procGlobalUnlock.Call(hMem)

	rSet, _, callErr := procSetClipboardData.Call(cfUnicodeText, hMem)
	if rSet == 0 {
		_, _, _ = procGlobalFree.Call(hMem)
		return fmt.Errorf("SetClipboardData failed: %w", callErr)
	}
	return nil
}

func truncateUTF8Bytes(s string, maxBytes int) string {
	if len(s) <= maxBytes {
		return s
	}
	n := maxBytes
	for n > 0 && !utf8.RuneStart(s[n]) {
		n--
	}
	return s[:n]
}

// ReadClipboard lit le texte UTF-16 du presse-papier Windows (CF_UNICODETEXT), plafonné à 256 KiB UTF-8.
func (c *Controller) ReadClipboard() (string, error) {
	c.mu.Lock()
	defer c.mu.Unlock()

	avail, _, _ := procIsClipboardFormatAvailable.Call(cfUnicodeText)
	if avail == 0 {
		return "", nil
	}

	opened := false
	for attempt := 0; attempt < 5; attempt++ {
		r1, _, _ := procOpenClipboard.Call(0)
		if r1 != 0 {
			opened = true
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	if !opened {
		return "", errors.New("unable to open Windows clipboard")
	}
	defer procCloseClipboard.Call()

	hMem, _, _ := procGetClipboardData.Call(cfUnicodeText)
	if hMem == 0 {
		return "", nil
	}

	sz, _, _ := procGlobalSize.Call(hMem)
	if sz < 2 {
		return "", nil
	}
	maxCopy := uintptr(maxClipboardReadBytes * 2)
	if sz < maxCopy {
		maxCopy = sz
	}
	numUnits := int(maxCopy / 2)
	if numUnits <= 0 {
		return "", nil
	}

	ptr, _, callErr := procGlobalLock.Call(hMem)
	if ptr == 0 {
		return "", fmt.Errorf("GlobalLock failed: %w", callErr)
	}
	defer procGlobalUnlock.Call(hMem)

	units := make([]uint16, numUnits)
	_, _, _ = procRtlMoveMemory.Call(uintptr(unsafe.Pointer(&units[0])), ptr, uintptr(numUnits*2))
	runtime.KeepAlive(units)

	end := len(units)
	for i, u := range units {
		if u == 0 {
			end = i
			break
		}
	}
	text := string(utf16.Decode(units[:end]))
	return truncateUTF8Bytes(text, maxClipboardReadBytes), nil
}

func isExtendedVK(vk uint16) bool {
	return vk == 0xA3 || vk == 0xA5 || vk == 0x5B || vk == 0x5C || vk == 0x5D ||
		(vk >= 0x21 && vk <= 0x28) || vk == 0x2C || vk == 0x2D || vk == 0x2E || vk == 0x6F ||
		vk == 0x90 || (vk >= 0xAD && vk <= 0xB3)
}

// ReleaseAll relâche tous les boutons souris et touches maintenus enfoncés.
func (c *Controller) ReleaseAll() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.releaseAllLocked()
}

func (c *Controller) releaseAllLocked() error {
	var mouseEvs []winMouseInput
	if (c.pressedButtons & 1) != 0 {
		mouseEvs = append(mouseEvs, winMouseInput{inputType: inputMouse, dwFlags: mouseEventLeftUp})
	}
	if (c.pressedButtons & 2) != 0 {
		mouseEvs = append(mouseEvs, winMouseInput{inputType: inputMouse, dwFlags: mouseEventRightUp})
	}
	if (c.pressedButtons & 4) != 0 {
		mouseEvs = append(mouseEvs, winMouseInput{inputType: inputMouse, dwFlags: mouseEventMiddleUp})
	}
	c.pressedButtons = 0

	var keyEvs []winKeybdInput
	for vk := range c.pressedVKs {
		keyEvs = append(keyEvs, buildKeybdEvent(vk, 0, isExtendedVK(vk), false))
	}
	c.pressedVKs = make(map[uint16]bool)
	c.activeCodeVK = make(map[string]uint16)

	var firstErr error
	if len(mouseEvs) > 0 {
		if err := sendMouseInputs(mouseEvs...); err != nil {
			firstErr = err
		}
	}
	if len(keyEvs) > 0 {
		if err := sendKeybdInputs(keyEvs...); err != nil && firstErr == nil {
			firstErr = err
		}
	}
	return firstErr
}

func asFloat(v any) (float64, bool) {
	switch n := v.(type) {
	case float64:
		return n, true
	case float32:
		return float64(n), true
	case int:
		return float64(n), true
	case int64:
		return float64(n), true
	default:
		return 0, false
	}
}

func asInt(v any) (int, bool) {
	if f, ok := asFloat(v); ok {
		return int(math.Round(f)), true
	}
	return 0, false
}

// HandleUIInput traite les événements HID interactifs émis par NativeDesktop.svelte.
func (c *Controller) HandleUIInput(payload map[string]any, mon capture.MonitorInfo) error {
	if payload == nil {
		return nil
	}
	evType, _ := payload["type"].(string)
	switch evType {
	case "release":
		return c.ReleaseAll()

	case "mouse":
		px, okX := asInt(payload["x"])
		py, okY := asInt(payload["y"])
		sx, sy := mon.Left, mon.Top
		if okX && okY {
			sx, sy = MapClientPixelToMonitor(px, py, mon)
		}
		ax, ay := screenToVirtualAbs(sx, sy)

		c.mu.Lock()
		defer c.mu.Unlock()

		var events []winMouseInput
		if okX && okY {
			events = append(events, winMouseInput{
				inputType: inputMouse,
				dx:        ax,
				dy:        ay,
				dwFlags:   mouseEventMove | mouseEventAbsolute | mouseEventVirtualDesk,
			})
		}

		if bInt, okB := asInt(payload["buttons"]); okB {
			buttons := uint32(bInt) & 7
			pairs := []struct {
				bit  uint32
				down uint32
				up   uint32
			}{
				{1, mouseEventLeftDown, mouseEventLeftUp},
				{2, mouseEventRightDown, mouseEventRightUp},
				{4, mouseEventMiddleDown, mouseEventMiddleUp},
			}
			for _, p := range pairs {
				wasDown := (c.pressedButtons & p.bit) != 0
				isDown := (buttons & p.bit) != 0
				if isDown && !wasDown {
					events = append(events, winMouseInput{
						inputType: inputMouse,
						dx:        ax,
						dy:        ay,
						dwFlags:   p.down | mouseEventAbsolute | mouseEventVirtualDesk,
					})
				} else if !isDown && wasDown {
					events = append(events, winMouseInput{
						inputType: inputMouse,
						dx:        ax,
						dy:        ay,
						dwFlags:   p.up | mouseEventAbsolute | mouseEventVirtualDesk,
					})
				}
			}
			c.pressedButtons = buttons
		}

		dy, okDY := asFloat(payload["deltaY"])
		if !okDY || dy == 0 {
			if syScroll, okSY := asFloat(payload["scrollY"]); okSY && syScroll != 0 {
				dy = syScroll / 100.0
			}
		}
		if dy != 0 {
			events = append(events, winMouseInput{
				inputType: inputMouse,
				mouseData: uint32(int32(math.Round(-dy * wheelDelta))),
				dwFlags:   mouseEventWheel,
			})
		}

		dx, okDX := asFloat(payload["deltaX"])
		if !okDX || dx == 0 {
			if sxScroll, okSX := asFloat(payload["scrollX"]); okSX && sxScroll != 0 {
				dx = sxScroll / 100.0
			}
		}
		if dx != 0 {
			events = append(events, winMouseInput{
				inputType: inputMouse,
				mouseData: uint32(int32(math.Round(dx * wheelDelta))),
				dwFlags:   mouseEventHWheel,
			})
		}

		return sendMouseInputs(events...)

	case "key":
		code, _ := payload["code"].(string)
		key, _ := payload["key"].(string)
		down, _ := payload["down"].(bool)
		ctrl, _ := payload["ctrl"].(bool)
		alt, _ := payload["alt"].(bool)
		shift, _ := payload["shift"].(bool)
		meta, _ := payload["meta"].(bool)
		altGraph, _ := payload["altGraph"].(bool)

		res := ResolveUIKeyEvent(UIKeyEvent{
			Code:     code,
			Key:      key,
			Down:     down,
			Ctrl:     ctrl,
			Alt:      alt,
			Shift:    shift,
			Meta:     meta,
			AltGraph: altGraph,
		})

		c.mu.Lock()
		defer c.mu.Unlock()
		if c.pressedVKs == nil {
			c.pressedVKs = make(map[uint16]bool)
		}
		if c.activeCodeVK == nil {
			c.activeCodeVK = make(map[string]uint16)
		}

		if !down {
			if code != "" {
				if trackedVK, tracked := c.activeCodeVK[code]; tracked {
					delete(c.activeCodeVK, code)
					delete(c.pressedVKs, trackedVK)
					scan, ext := uint16(0), isExtendedVK(trackedVK)
					if res.Kind == UIKeyVK && res.VK == trackedVK {
						scan, ext = res.Scan, res.Extended
					} else if cVK, cScan, cExt, ok := CodeToVK(code); ok && cVK == trackedVK {
						scan, ext = cScan, cExt
					}
					return sendKeybdInputs(buildKeybdEvent(trackedVK, scan, ext, false))
				}
			}
			if res.Kind != UIKeyVK {
				return nil
			}
			delete(c.pressedVKs, res.VK)
			return sendKeybdInputs(buildKeybdEvent(res.VK, res.Scan, res.Extended, false))
		}

		switch res.Kind {
		case UIKeyIgnore:
			return nil
		case UIKeyUnicode:
			heldLCtrl := c.pressedVKs[0xA2]
			heldRAlt := c.pressedVKs[0xA5]
			altGrActive := (altGraph || (ctrl && alt && !meta)) && (heldLCtrl || heldRAlt)
			if altGrActive {
				var rel []winKeybdInput
				if heldRAlt {
					rel = append(rel, buildKeybdEvent(0xA5, 0x38, true, false))
				}
				if heldLCtrl {
					rel = append(rel, buildKeybdEvent(0xA2, 0x1D, false, false))
				}
				if err := sendKeybdInputs(rel...); err != nil {
					return err
				}
			}
			err := c.sendUnicodeRunesLocked(res.Text)
			if altGrActive {
				var rest []winKeybdInput
				if heldLCtrl {
					rest = append(rest, buildKeybdEvent(0xA2, 0x1D, false, true))
				}
				if heldRAlt {
					rest = append(rest, buildKeybdEvent(0xA5, 0x38, true, true))
				}
				_ = sendKeybdInputs(rest...)
			}
			return err
		case UIKeyVK:
			c.pressedVKs[res.VK] = true
			if code != "" {
				c.activeCodeVK[code] = res.VK
			}
			return sendKeybdInputs(buildKeybdEvent(res.VK, res.Scan, res.Extended, true))
		}
		return nil

	case "text":
		text, _ := payload["text"].(string)
		if text == "" {
			return nil
		}
		c.mu.Lock()
		defer c.mu.Unlock()
		return c.sendUnicodeRunesLocked(text)

	case "paste":
		text, _ := payload["text"].(string)
		if text == "" {
			return nil
		}
		if err := c.WriteClipboard(text); err != nil {
			return c.TypeText(text)
		}
		c.mu.Lock()
		ctrlHeld := c.pressedVKs[0xA2] || c.pressedVKs[0xA3] || c.pressedVKs[0x11]
		c.mu.Unlock()
		if ctrlHeld {
			return c.PressKey("KeyV")
		}
		return c.PressKey("ControlLeft+KeyV")
	}
	return nil
}
