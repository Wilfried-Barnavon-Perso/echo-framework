// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package installer

import (
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"golang.org/x/sys/windows"

	"echo-desktop-agent/internal/config"
)

func TestBuildTaskDialogConfigBytes(t *testing.T) {
	titlePtr, _ := windows.UTF16PtrFromString("Title")
	mainPtr, _ := windows.UTF16PtrFromString("Main")
	contentPtr, _ := windows.UTF16PtrFromString("Content")
	btn1Ptr, _ := windows.UTF16PtrFromString("User")
	btn2Ptr, _ := windows.UTF16PtrFromString("System")

	flags := uint32(tdfUseCommandLinks | tdfAllowDialogCancellation)
	cfgBuf, buttonsBuf := buildTaskDialogConfigBytes(
		titlePtr,
		mainPtr,
		contentPtr,
		flags,
		tdcbfCancelButton,
		[]taskDialogButtonSpec{
			{id: tdBtnUser, textPtr: btn1Ptr},
			{id: tdBtnSystem, textPtr: btn2Ptr},
		},
		tdBtnUser,
	)

	if len(cfgBuf) != taskDialogConfigSize64 {
		t.Fatalf("cfgBuf len = %d, want %d", len(cfgBuf), taskDialogConfigSize64)
	}
	if len(buttonsBuf) != 2*taskDialogButtonSize64 {
		t.Fatalf("buttonsBuf len = %d, want %d", len(buttonsBuf), 2*taskDialogButtonSize64)
	}
	if got := binary.LittleEndian.Uint32(cfgBuf[0:4]); got != taskDialogConfigSize64 {
		t.Fatalf("cbSize = %d, want %d", got, taskDialogConfigSize64)
	}
	if got := binary.LittleEndian.Uint32(cfgBuf[20:24]); got != flags {
		t.Fatalf("dwFlags = 0x%x, want 0x%x", got, flags)
	}
	if got := binary.LittleEndian.Uint32(cfgBuf[24:28]); got != tdcbfCancelButton {
		t.Fatalf("dwCommonButtons = 0x%x, want 0x%x", got, tdcbfCancelButton)
	}
	if got := binary.LittleEndian.Uint32(cfgBuf[60:64]); got != 2 {
		t.Fatalf("cButtons = %d, want 2", got)
	}
	if got := int32(binary.LittleEndian.Uint32(cfgBuf[72:76])); got != tdBtnUser {
		t.Fatalf("nDefaultButton = %d, want %d", got, tdBtnUser)
	}
	if got := int32(binary.LittleEndian.Uint32(buttonsBuf[0:4])); got != tdBtnUser {
		t.Fatalf("btn[0].nButtonID = %d, want %d", got, tdBtnUser)
	}
	if got := int32(binary.LittleEndian.Uint32(buttonsBuf[12:16])); got != tdBtnSystem {
		t.Fatalf("btn[1].nButtonID = %d, want %d", got, tdBtnSystem)
	}
}

func TestBuildScheduledTaskXML(t *testing.T) {
	xmlStr, err := buildScheduledTaskXML(
		"S-1-5-21-100-200-300-1001",
		`C:\Program Files\ECHO & Co\DesktopAgent\EchoDesktopAgent.exe`,
		`C:\Program Files\ECHO & Co\DesktopAgent`,
	)
	if err != nil {
		t.Fatalf("buildScheduledTaskXML error: %v", err)
	}

	checks := []string{
		"<UserId>S-1-5-21-100-200-300-1001</UserId>",
		"<LogonType>InteractiveToken</LogonType>",
		"<RunLevel>HighestAvailable</RunLevel>",
		"<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
		"<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
		"<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
		"<AllowStartOnDemand>true</AllowStartOnDemand>",
		"ECHO &amp; Co",
	}
	for _, want := range checks {
		if !strings.Contains(xmlStr, want) {
			t.Fatalf("XML missing %q:\n%s", want, xmlStr)
		}
	}
}

func TestDetectInstalledScopeDiskIsolation(t *testing.T) {
	localAppData := filepath.Join(t.TempDir(), "local")
	programFiles := filepath.Join(t.TempDir(), "progfiles")
	t.Setenv("LOCALAPPDATA", localAppData)
	t.Setenv("ProgramFiles", programFiles)

	userExe := config.InstalledExePathForScope(config.InstallScopeUser)
	if err := os.MkdirAll(filepath.Dir(userExe), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(userExe, []byte("dummy-user"), 0o644); err != nil {
		t.Fatal(err)
	}
	if got := DetectInstalledScope(); got != config.InstallScopeUser {
		t.Fatalf("DetectInstalledScope() with user exe = %q, want %q", got, config.InstallScopeUser)
	}

	sysExe := config.InstalledExePathForScope(config.InstallScopeSystem)
	if err := os.MkdirAll(filepath.Dir(sysExe), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(sysExe, []byte("dummy-sys"), 0o644); err != nil {
		t.Fatal(err)
	}
	if got := DetectInstalledScope(); got != config.InstallScopeSystem {
		t.Fatalf("DetectInstalledScope() with system exe = %q, want %q", got, config.InstallScopeSystem)
	}
}
