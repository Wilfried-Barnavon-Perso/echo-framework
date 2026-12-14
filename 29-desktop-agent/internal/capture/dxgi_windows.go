// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package capture

import (
	"fmt"
	"syscall"
	"unsafe"

	"golang.org/x/sys/windows"
)

var (
	modDXGI                  = syscall.NewLazyDLL("dxgi.dll")
	procCreateDXGIFactory1   = modDXGI.NewProc("CreateDXGIFactory1")
	iidIDXGIFactory1         = windows.GUID{
		Data1: 0x770aae78,
		Data2: 0xf26f,
		Data3: 0x4dba,
		Data4: [8]byte{0xa8, 0x29, 0x25, 0x3c, 0x83, 0xd1, 0xb3, 0x87},
	}
)

type comVtable [16]uintptr

type comObject struct {
	vtbl *comVtable
}

type dxgiOutputDesc struct {
	DeviceName         [32]uint16
	DesktopCoordinates rect
	AttachedToDesktop  int32
	Rotation           uint32
	Monitor            uintptr
}

func comRelease(obj *comObject) {
	if obj == nil {
		return
	}
	_, _, _ = syscall.SyscallN(obj.vtbl[2], uintptr(unsafe.Pointer(obj)))
}

func enumPrimaryAdapterDXGIOutputs() ([]dxgiOutputInfo, error) {
	if err := procCreateDXGIFactory1.Find(); err != nil {
		return nil, fmt.Errorf("dxgi.dll CreateDXGIFactory1 unavailable: %w", err)
	}

	var factory *comObject
	hr, _, _ := procCreateDXGIFactory1.Call(
		uintptr(unsafe.Pointer(&iidIDXGIFactory1)),
		uintptr(unsafe.Pointer(&factory)),
	)
	if int32(hr) < 0 || factory == nil {
		return nil, fmt.Errorf("CreateDXGIFactory1 failed: HRESULT=0x%08x", uint32(hr))
	}
	defer comRelease(factory)

	// IDXGIFactory1::EnumAdapters1 (vtable index 12) sur l'adaptateur principal 0.
	var adapter *comObject
	hr, _, _ = syscall.SyscallN(
		factory.vtbl[12],
		uintptr(unsafe.Pointer(factory)),
		0,
		uintptr(unsafe.Pointer(&adapter)),
	)
	if int32(hr) < 0 || adapter == nil {
		return nil, fmt.Errorf("EnumAdapters1(0) failed: HRESULT=0x%08x", uint32(hr))
	}
	defer comRelease(adapter)

	var outputs []dxgiOutputInfo
	for i := 0; ; i++ {
		var output *comObject
		// IDXGIAdapter1::EnumOutputs (vtable index 7).
		hr, _, _ = syscall.SyscallN(
			adapter.vtbl[7],
			uintptr(unsafe.Pointer(adapter)),
			uintptr(i),
			uintptr(unsafe.Pointer(&output)),
		)
		if hr != 0 || output == nil {
			break
		}

		var desc dxgiOutputDesc
		// IDXGIOutput::GetDesc (vtable index 7).
		descHR, _, _ := syscall.SyscallN(
			output.vtbl[7],
			uintptr(unsafe.Pointer(output)),
			uintptr(unsafe.Pointer(&desc)),
		)
		comRelease(output)
		if descHR != 0 {
			continue
		}

		w := int(desc.DesktopCoordinates.Right - desc.DesktopCoordinates.Left)
		h := int(desc.DesktopCoordinates.Bottom - desc.DesktopCoordinates.Top)
		if desc.AttachedToDesktop != 0 && w > 0 && h > 0 {
			outputs = append(outputs, dxgiOutputInfo{
				Index:  i,
				Name:   windows.UTF16ToString(desc.DeviceName[:]),
				Left:   int(desc.DesktopCoordinates.Left),
				Top:    int(desc.DesktopCoordinates.Top),
				Width:  w,
				Height: h,
			})
		}
	}

	return outputs, nil
}

// ResolveDXGIOutputIndex résout l'index d'output DXGI correspondant à mon sur l'adaptateur principal.
func ResolveDXGIOutputIndex(mon MonitorInfo) (int, bool) {
	outputs, err := enumPrimaryAdapterDXGIOutputs()
	if err != nil {
		return 0, false
	}
	return matchDXGIOutput(mon, outputs)
}
