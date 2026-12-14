// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package installer

import (
	"encoding/base64"
	"encoding/binary"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
	"unicode/utf16"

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
		`<?xml version="1.0" encoding="UTF-16"?>`,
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

func TestEncodeUTF16LEWithBOM(t *testing.T) {
	input := "ECHO — Test UTF-16LE éàü"
	got := encodeUTF16LEWithBOM(input)
	if len(got) < 2 || got[0] != 0xFF || got[1] != 0xFE {
		t.Fatalf("missing UTF-16LE BOM: %v", got)
	}
	payload := got[2:]
	if len(payload)%2 != 0 {
		t.Fatalf("odd UTF-16LE payload length: %d", len(payload))
	}
	u16 := make([]uint16, len(payload)/2)
	for i := range u16 {
		u16[i] = binary.LittleEndian.Uint16(payload[i*2:])
	}
	if decoded := string(utf16.Decode(u16)); decoded != input {
		t.Fatalf("decoded = %q, want %q", decoded, input)
	}
}

func TestSchtasksRealXMLParsing(t *testing.T) {
	sid, err := currentUserSID()
	if err != nil {
		t.Fatalf("currentUserSID error: %v", err)
	}
	xmlStr, err := buildScheduledTaskXML(sid, `C:\Windows\System32\notepad.exe`, `C:\Windows\System32`)
	if err != nil {
		t.Fatalf("buildScheduledTaskXML error: %v", err)
	}
	xmlStr = strings.Replace(xmlStr, "<RunLevel>HighestAvailable</RunLevel>", "<RunLevel>LeastPrivilege</RunLevel>", 1)

	xmlPath := filepath.Join(t.TempDir(), "echo-task-test.xml")
	if err := os.WriteFile(xmlPath, encodeUTF16LEWithBOM(xmlStr), 0o600); err != nil {
		t.Fatalf("write xml error: %v", err)
	}

	const taskName = `\ECHO_UNIT_TEST_TMP`
	t.Cleanup(func() {
		_, _ = runSchtasks("/Delete", "/TN", taskName, "/F")
	})

	if out, err := runSchtasks("/Create", "/TN", taskName, "/XML", xmlPath, "/F"); err != nil {
		t.Fatalf("schtasks /Create failed: %v (%s)", err, decodeSchtasksOutput(out))
	}
	qOut, err := runSchtasks("/Query", "/TN", taskName, "/XML")
	if err != nil {
		t.Fatalf("schtasks /Query /XML failed: %v (%s)", err, decodeSchtasksOutput(qOut))
	}
	decoded := decodeSchtasksOutput(qOut)
	if !strings.Contains(decoded, "<Task") {
		t.Fatalf("decoded XML missing <Task:\n%s", decoded)
	}
	if !strings.Contains(decoded, `<Command>C:\Windows\System32\notepad.exe</Command>`) {
		t.Fatalf("decoded XML missing expected <Command>:\n%s", decoded)
	}
	if strings.Contains(strings.ToLower(decoded), "<enabled>false</enabled>") {
		t.Fatalf("decoded XML unexpectedly disabled:\n%s", decoded)
	}
}

func TestDeferredCleanupWithLock(t *testing.T) {
	base := t.TempDir()
	echoDir := filepath.Join(base, "ECHO")
	agentDir := filepath.Join(echoDir, "DesktopAgent")
	if err := os.MkdirAll(agentDir, 0o755); err != nil {
		t.Fatal(err)
	}
	lockPath := filepath.Join(agentDir, "locked.bin")
	f, err := os.OpenFile(lockPath, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		t.Fatal(err)
	}

	psScript := buildDeferredCleanupPS([]string{agentDir})
	if psScript == "" {
		_ = f.Close()
		t.Fatal("buildDeferredCleanupPS returned empty script")
	}
	encoded := base64.StdEncoding.EncodeToString(encodeUTF16LE(psScript))
	cmd := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", encoded)
	cmd.Dir = os.TempDir()
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}
	if err := cmd.Start(); err != nil {
		_ = f.Close()
		t.Fatalf("failed to start deferred cleanup powershell: %v", err)
	}

	time.Sleep(400 * time.Millisecond)
	if _, statErr := os.Stat(agentDir); os.IsNotExist(statErr) {
		_ = f.Close()
		_ = cmd.Wait()
		t.Fatalf("agentDir %s was deleted while locked", agentDir)
	}

	_ = f.Close()
	if err := cmd.Wait(); err != nil {
		t.Fatalf("deferred cleanup powershell exited with error: %v", err)
	}

	if _, err := os.Stat(agentDir); !os.IsNotExist(err) {
		t.Fatalf("agentDir %s still exists after deferred cleanup", agentDir)
	}
	if _, err := os.Stat(echoDir); !os.IsNotExist(err) {
		t.Fatalf("echoDir %s still exists after deferred cleanup", echoDir)
	}
}
