// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package capture

import (
	"bytes"
	"errors"
	"fmt"
	"image"
	"sort"
	"sync"
	"syscall"
	"unsafe"

	"golang.org/x/sys/windows"
)

const (
	srcCopy           = 0x00CC0020
	biRGB             = 0
	dibRGBColors      = 0
	monitorInfoPrim   = 0x00000001
	cursorShowing     = 0x00000001
	diNormal          = 0x0003
	smCxScreen        = 0
	smCyScreen        = 1
	dpiAwareCtxPerMon = ^uintptr(3) // -4: DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
)

var (
	modUser32   = syscall.NewLazyDLL("user32.dll")
	modGdi32    = syscall.NewLazyDLL("gdi32.dll")
	modShcore   = syscall.NewLazyDLL("shcore.dll")

	procSetProcessDpiAwarenessCtx = modUser32.NewProc("SetProcessDpiAwarenessContext")
	procSetProcessDPIAware        = modUser32.NewProc("SetProcessDPIAware")
	procSetProcessDpiAwareness    = modShcore.NewProc("SetProcessDpiAwareness")
	procEnumDisplayMonitors       = modUser32.NewProc("EnumDisplayMonitors")
	procGetMonitorInfoW           = modUser32.NewProc("GetMonitorInfoW")
	procGetSystemMetrics          = modUser32.NewProc("GetSystemMetrics")
	procGetDC                     = modUser32.NewProc("GetDC")
	procReleaseDC                 = modUser32.NewProc("ReleaseDC")
	procGetCursorInfo             = modUser32.NewProc("GetCursorInfo")
	procGetIconInfo               = modUser32.NewProc("GetIconInfo")
	procDrawIconEx                = modUser32.NewProc("DrawIconEx")

	procCreateCompatibleDC = modGdi32.NewProc("CreateCompatibleDC")
	procDeleteDC           = modGdi32.NewProc("DeleteDC")
	procCreateDIBSection   = modGdi32.NewProc("CreateDIBSection")
	procSelectObject       = modGdi32.NewProc("SelectObject")
	procDeleteObject       = modGdi32.NewProc("DeleteObject")
	procBitBlt             = modGdi32.NewProc("BitBlt")
	procGdiFlush           = modGdi32.NewProc("GdiFlush")
)

type rect struct {
	Left   int32
	Top    int32
	Right  int32
	Bottom int32
}

type point struct {
	X int32
	Y int32
}

type monitorInfoExW struct {
	cbSize    uint32
	rcMonitor rect
	rcWork    rect
	dwFlags   uint32
	szDevice  [32]uint16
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

type cursorInfo struct {
	cbSize      uint32
	flags       uint32
	hCursor     uintptr
	ptScreenPos point
}

type iconInfo struct {
	fIcon    int32
	xHotspot uint32
	yHotspot uint32
	hbmMask  uintptr
	hbmColor uintptr
}

var (
	enumMu       sync.Mutex
	enumResults  []MonitorInfo
	enumCallback = syscall.NewCallback(monitorEnumProc)
)

func monitorEnumProc(hMonitor uintptr, _ uintptr, _ uintptr, _ uintptr) uintptr {
	var mi monitorInfoExW
	mi.cbSize = uint32(unsafe.Sizeof(mi))
	r1, _, _ := procGetMonitorInfoW.Call(hMonitor, uintptr(unsafe.Pointer(&mi)))
	if r1 != 0 {
		w := int(mi.rcMonitor.Right - mi.rcMonitor.Left)
		h := int(mi.rcMonitor.Bottom - mi.rcMonitor.Top)
		if w > 0 && h > 0 {
			name := windows.UTF16ToString(mi.szDevice[:])
			if name == "" {
				name = fmt.Sprintf("DISPLAY%d", len(enumResults)+1)
			}
			enumResults = append(enumResults, MonitorInfo{
				Name:    name,
				Width:   w,
				Height:  h,
				Left:    int(mi.rcMonitor.Left),
				Top:     int(mi.rcMonitor.Top),
				Primary: (mi.dwFlags & monitorInfoPrim) != 0,
			})
		}
	}
	return 1
}

// InitDPIAwareness active Per-Monitor DPI Awareness V2 avant toute capture ou lecture de métriques.
func InitDPIAwareness() {
	if err := procSetProcessDpiAwarenessCtx.Find(); err == nil {
		if r1, _, _ := procSetProcessDpiAwarenessCtx.Call(dpiAwareCtxPerMon); r1 != 0 {
			return
		}
	}
	if err := procSetProcessDpiAwareness.Find(); err == nil {
		if r1, _, _ := procSetProcessDpiAwareness.Call(2); r1 == 0 {
			return
		}
	}
	if err := procSetProcessDPIAware.Find(); err == nil {
		_, _, _ = procSetProcessDPIAware.Call()
	}
}

// ListMonitors énumère les écrans actifs avec coordonnées virtuelles exactes (principal d'abord).
func ListMonitors() ([]MonitorInfo, error) {
	enumMu.Lock()
	enumResults = nil
	r1, _, callErr := procEnumDisplayMonitors.Call(0, 0, enumCallback, 0)
	collected := append([]MonitorInfo(nil), enumResults...)
	enumResults = nil
	enumMu.Unlock()

	if r1 == 0 && len(collected) == 0 {
		w, _, _ := procGetSystemMetrics.Call(smCxScreen)
		h, _, _ := procGetSystemMetrics.Call(smCyScreen)
		if int(w) > 0 && int(h) > 0 {
			return []MonitorInfo{{
				ID:      1,
				Name:    `\\.\DISPLAY1`,
				Width:   int(w),
				Height:  int(h),
				Left:    0,
				Top:     0,
				Primary: true,
			}}, nil
		}
		return nil, fmt.Errorf("EnumDisplayMonitors failed: %w", callErr)
	}

	sort.SliceStable(collected, func(i, j int) bool {
		if collected[i].Primary != collected[j].Primary {
			return collected[i].Primary
		}
		if collected[i].Left != collected[j].Left {
			return collected[i].Left < collected[j].Left
		}
		return collected[i].Top < collected[j].Top
	})
	for i := range collected {
		collected[i].ID = i + 1
	}
	return collected, nil
}

// CaptureMonitor capture l'écran spécifié en RGBA via GDI DIBSection top-down.
func CaptureMonitor(mon MonitorInfo, drawCursor bool) (*image.RGBA, error) {
	if mon.Width <= 0 || mon.Height <= 0 {
		return nil, errors.New("invalid monitor dimensions")
	}

	hdcScreen, _, callErr := procGetDC.Call(0)
	if hdcScreen == 0 {
		return nil, fmt.Errorf("GetDC(0) failed: %w", callErr)
	}
	defer procReleaseDC.Call(0, hdcScreen)

	hdcMem, _, callErr := procCreateCompatibleDC.Call(hdcScreen)
	if hdcMem == 0 {
		return nil, fmt.Errorf("CreateCompatibleDC failed: %w", callErr)
	}
	defer procDeleteDC.Call(hdcMem)

	var bmi bitmapInfo
	bmi.bmiHeader.biSize = uint32(unsafe.Sizeof(bmi.bmiHeader))
	bmi.bmiHeader.biWidth = int32(mon.Width)
	bmi.bmiHeader.biHeight = -int32(mon.Height) // Top-down DIB
	bmi.bmiHeader.biPlanes = 1
	bmi.bmiHeader.biBitCount = 32
	bmi.bmiHeader.biCompression = biRGB

	var bitsPtr unsafe.Pointer
	hBitmap, _, callErr := procCreateDIBSection.Call(
		hdcMem,
		uintptr(unsafe.Pointer(&bmi)),
		dibRGBColors,
		uintptr(unsafe.Pointer(&bitsPtr)),
		0,
		0,
	)
	if hBitmap == 0 || bitsPtr == nil {
		return nil, fmt.Errorf("CreateDIBSection failed: %w", callErr)
	}
	defer procDeleteObject.Call(hBitmap)

	oldObj, _, _ := procSelectObject.Call(hdcMem, hBitmap)
	defer procSelectObject.Call(hdcMem, oldObj)

	r1, _, callErr := procBitBlt.Call(
		hdcMem,
		0,
		0,
		uintptr(mon.Width),
		uintptr(mon.Height),
		hdcScreen,
		uintptr(int32(mon.Left)),
		uintptr(int32(mon.Top)),
		srcCopy,
	)
	if r1 == 0 {
		return nil, fmt.Errorf("BitBlt failed: %w", callErr)
	}

	if drawCursor {
		drawCursorOnDC(hdcMem, mon)
	}
	_, _, _ = procGdiFlush.Call()

	totalBytes := mon.Width * mon.Height * 4
	src := unsafe.Slice((*byte)(bitsPtr), totalBytes)
	img := image.NewRGBA(image.Rect(0, 0, mon.Width, mon.Height))
	dst := img.Pix

	// Conversion BGRA -> RGBA avec alpha opaque (255).
	for i := 0; i < totalBytes; i += 4 {
		dst[i+0] = src[i+2]
		dst[i+1] = src[i+1]
		dst[i+2] = src[i+0]
		dst[i+3] = 255
	}
	return img, nil
}

// StreamCapturer réutilise les objets GDI (DC, DIBSection) et tampons BGRA entre les trames du flux live.
type StreamCapturer struct {
	mu        sync.Mutex
	monID     int
	width     int
	height    int
	hdcScreen uintptr
	hdcMem    uintptr
	hBitmap   uintptr
	oldObj    uintptr
	bitsPtr   unsafe.Pointer
	curBuf    []byte
	prevBuf   []byte
	hasPrev   bool
}

// NewStreamCapturer instancie un capteur GDI réutilisable sans allocation par image.
func NewStreamCapturer() *StreamCapturer {
	return &StreamCapturer{}
}

func (s *StreamCapturer) releaseLocked() {
	if s.hdcMem != 0 && s.oldObj != 0 {
		_, _, _ = procSelectObject.Call(s.hdcMem, s.oldObj)
		s.oldObj = 0
	}
	if s.hBitmap != 0 {
		_, _, _ = procDeleteObject.Call(s.hBitmap)
		s.hBitmap = 0
	}
	s.bitsPtr = nil
	if s.hdcMem != 0 {
		_, _, _ = procDeleteDC.Call(s.hdcMem)
		s.hdcMem = 0
	}
	if s.hdcScreen != 0 {
		_, _, _ = procReleaseDC.Call(0, s.hdcScreen)
		s.hdcScreen = 0
	}
	s.monID = 0
	s.width = 0
	s.height = 0
	s.hasPrev = false
}

func (s *StreamCapturer) ensureResourcesLocked(mon MonitorInfo) error {
	if s.hdcScreen != 0 && s.hdcMem != 0 && s.hBitmap != 0 && s.bitsPtr != nil &&
		s.monID == mon.ID && s.width == mon.Width && s.height == mon.Height {
		return nil
	}

	s.releaseLocked()

	hdcScreen, _, callErr := procGetDC.Call(0)
	if hdcScreen == 0 {
		return fmt.Errorf("GetDC(0) failed: %w", callErr)
	}
	s.hdcScreen = hdcScreen

	hdcMem, _, callErr := procCreateCompatibleDC.Call(hdcScreen)
	if hdcMem == 0 {
		s.releaseLocked()
		return fmt.Errorf("CreateCompatibleDC failed: %w", callErr)
	}
	s.hdcMem = hdcMem

	var bmi bitmapInfo
	bmi.bmiHeader.biSize = uint32(unsafe.Sizeof(bmi.bmiHeader))
	bmi.bmiHeader.biWidth = int32(mon.Width)
	bmi.bmiHeader.biHeight = -int32(mon.Height) // Top-down DIB
	bmi.bmiHeader.biPlanes = 1
	bmi.bmiHeader.biBitCount = 32
	bmi.bmiHeader.biCompression = biRGB

	var bitsPtr unsafe.Pointer
	hBitmap, _, callErr := procCreateDIBSection.Call(
		hdcMem,
		uintptr(unsafe.Pointer(&bmi)),
		dibRGBColors,
		uintptr(unsafe.Pointer(&bitsPtr)),
		0,
		0,
	)
	if hBitmap == 0 || bitsPtr == nil {
		s.releaseLocked()
		return fmt.Errorf("CreateDIBSection failed: %w", callErr)
	}
	s.hBitmap = hBitmap
	s.bitsPtr = bitsPtr
	s.oldObj, _, _ = procSelectObject.Call(hdcMem, hBitmap)

	s.monID = mon.ID
	s.width = mon.Width
	s.height = mon.Height
	s.hasPrev = false

	totalBytes := mon.Width * mon.Height * 4
	if cap(s.curBuf) < totalBytes {
		s.curBuf = make([]byte, totalBytes)
	} else {
		s.curBuf = s.curBuf[:totalBytes]
	}
	if cap(s.prevBuf) < totalBytes {
		s.prevBuf = make([]byte, totalBytes)
	} else {
		s.prevBuf = s.prevBuf[:totalBytes]
	}
	return nil
}

// CaptureBGRA capture l'écran directement en BGRA sans boucle de conversion et détecte les trames inchangées.
func (s *StreamCapturer) CaptureBGRA(mon MonitorInfo, drawCursor bool) ([]byte, int, int, bool, error) {
	if s == nil {
		return nil, 0, 0, false, errors.New("nil StreamCapturer")
	}
	if mon.Width <= 0 || mon.Height <= 0 {
		return nil, 0, 0, false, errors.New("invalid monitor dimensions")
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	if err := s.ensureResourcesLocked(mon); err != nil {
		return nil, 0, 0, false, err
	}

	r1, _, callErr := procBitBlt.Call(
		s.hdcMem,
		0,
		0,
		uintptr(mon.Width),
		uintptr(mon.Height),
		s.hdcScreen,
		uintptr(int32(mon.Left)),
		uintptr(int32(mon.Top)),
		srcCopy,
	)
	if r1 == 0 {
		s.releaseLocked()
		return nil, 0, 0, false, fmt.Errorf("BitBlt failed: %w", callErr)
	}

	if drawCursor {
		drawCursorOnDC(s.hdcMem, mon)
	}
	_, _, _ = procGdiFlush.Call()

	totalBytes := mon.Width * mon.Height * 4
	src := unsafe.Slice((*byte)(s.bitsPtr), totalBytes)
	copy(s.curBuf, src)

	changed := !s.hasPrev || !bytes.Equal(s.curBuf, s.prevBuf)
	if changed {
		copy(s.prevBuf, s.curBuf)
		s.hasPrev = true
	}
	return s.curBuf, mon.Width, mon.Height, changed, nil
}

// Close libère les objets GDI et tampons associés au capteur.
func (s *StreamCapturer) Close() {
	if s == nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	s.releaseLocked()
	s.curBuf = nil
	s.prevBuf = nil
}

func drawCursorOnDC(hdcMem uintptr, mon MonitorInfo) {
	var ci cursorInfo
	ci.cbSize = uint32(unsafe.Sizeof(ci))
	r1, _, _ := procGetCursorInfo.Call(uintptr(unsafe.Pointer(&ci)))
	if r1 == 0 || (ci.flags&cursorShowing) == 0 || ci.hCursor == 0 {
		return
	}

	cx := int(ci.ptScreenPos.X) - mon.Left
	cy := int(ci.ptScreenPos.Y) - mon.Top

	var ii iconInfo
	r2, _, _ := procGetIconInfo.Call(ci.hCursor, uintptr(unsafe.Pointer(&ii)))
	if r2 != 0 {
		if ii.hbmMask != 0 {
			defer procDeleteObject.Call(ii.hbmMask)
		}
		if ii.hbmColor != 0 {
			defer procDeleteObject.Call(ii.hbmColor)
		}
		cx -= int(ii.xHotspot)
		cy -= int(ii.yHotspot)
	}

	if cx < -64 || cy < -64 || cx > mon.Width+64 || cy > mon.Height+64 {
		return
	}
	_, _, _ = procDrawIconEx.Call(
		hdcMem,
		uintptr(int32(cx)),
		uintptr(int32(cy)),
		ci.hCursor,
		0,
		0,
		0,
		0,
		diNormal,
	)
}
