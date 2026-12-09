// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package terminal

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

type conptySession struct {
	sid        string
	mu         sync.Mutex
	writeMu    sync.Mutex
	hPC        windows.Handle
	hJob       windows.Handle
	hProcess   windows.Handle
	hThread    windows.Handle
	inWrite    windows.Handle
	outRead    windows.Handle
	closed     bool
	exitReason string
	procExited chan struct{}
	readDone   chan struct{}
	exitOnce   sync.Once
	closeOnce  sync.Once
	onOutput   func(sid string, data []byte)
	onExit     func(sid string, exitCode int, reason string)
}

func resolvePowerShellPath() string {
	if p, err := exec.LookPath("powershell.exe"); err == nil && strings.TrimSpace(p) != "" {
		return p
	}
	sysRoot := os.Getenv("SystemRoot")
	if strings.TrimSpace(sysRoot) == "" {
		sysRoot = `C:\Windows`
	}
	return filepath.Join(sysRoot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
}

func buildUTF16EnvBlock(environ []string) ([]uint16, *uint16) {
	if len(environ) == 0 {
		return nil, nil
	}
	var block []uint16
	for _, kv := range environ {
		if kv == "" {
			continue
		}
		u16, err := windows.UTF16FromString(kv)
		if err != nil {
			continue
		}
		block = append(block, u16...)
	}
	if len(block) == 0 {
		return nil, nil
	}
	block = append(block, 0)
	return block, &block[0]
}

func openPTYSession(
	sid string,
	cols, rows int,
	onOutput func(sid string, data []byte),
	onExit func(sid string, exitCode int, reason string),
) (ptySession, error) {
	c, r := ClampSize(cols, rows)

	var inRead, inWrite, outRead, outWrite windows.Handle
	if err := windows.CreatePipe(&inRead, &inWrite, nil, 0); err != nil {
		return nil, fmt.Errorf("CreatePipe(in): %w", err)
	}
	if err := windows.CreatePipe(&outRead, &outWrite, nil, 0); err != nil {
		_ = windows.CloseHandle(inRead)
		_ = windows.CloseHandle(inWrite)
		return nil, fmt.Errorf("CreatePipe(out): %w", err)
	}

	var hPC windows.Handle
	coord := windows.Coord{X: int16(c), Y: int16(r)}
	if err := windows.CreatePseudoConsole(coord, inRead, outWrite, 0, &hPC); err != nil {
		_ = windows.CloseHandle(inRead)
		_ = windows.CloseHandle(inWrite)
		_ = windows.CloseHandle(outRead)
		_ = windows.CloseHandle(outWrite)
		return nil, fmt.Errorf("CreatePseudoConsole: %w", err)
	}

	// Fermer immédiatement inRead et outWrite côté parent afin que la fermeture de ConPTY rompe le pipe proprement.
	_ = windows.CloseHandle(inRead)
	_ = windows.CloseHandle(outWrite)

	cleanupOnErr := func() {
		if hPC != 0 {
			windows.ClosePseudoConsole(hPC)
		}
		if inWrite != 0 {
			_ = windows.CloseHandle(inWrite)
		}
		if outRead != 0 {
			_ = windows.CloseHandle(outRead)
		}
	}

	attrList, err := windows.NewProcThreadAttributeList(1)
	if err != nil {
		cleanupOnErr()
		return nil, fmt.Errorf("NewProcThreadAttributeList: %w", err)
	}
	defer attrList.Delete()

	hpconVal := *(*unsafe.Pointer)(unsafe.Pointer(&hPC))
	if err := attrList.Update(windows.PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, hpconVal, unsafe.Sizeof(hPC)); err != nil {
		cleanupOnErr()
		return nil, fmt.Errorf("ProcThreadAttributeList.Update: %w", err)
	}

	var si windows.StartupInfoEx
	si.Cb = uint32(unsafe.Sizeof(si))
	si.Flags = windows.STARTF_USESTDHANDLES
	si.ProcThreadAttributeList = attrList.List()

	psPath := resolvePowerShellPath()
	cmdLineStr := fmt.Sprintf(
		`"%s" -NoLogo -NoExit -Command "[Console]::InputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); $OutputEncoding = [Console]::OutputEncoding"`,
		psPath,
	)
	appPtr, err := windows.UTF16PtrFromString(psPath)
	if err != nil {
		cleanupOnErr()
		return nil, fmt.Errorf("UTF16PtrFromString(app): %w", err)
	}
	cmdPtr, err := windows.UTF16PtrFromString(cmdLineStr)
	if err != nil {
		cleanupOnErr()
		return nil, fmt.Errorf("UTF16PtrFromString(cmd): %w", err)
	}

	envBlock, envPtr := buildUTF16EnvBlock(os.Environ())

	var pi windows.ProcessInformation
	flags := uint32(windows.EXTENDED_STARTUPINFO_PRESENT | windows.CREATE_UNICODE_ENVIRONMENT)
	err = windows.CreateProcess(
		appPtr,
		cmdPtr,
		nil,
		nil,
		false,
		flags,
		envPtr,
		nil,
		&si.StartupInfo,
		&pi,
	)
	runtime.KeepAlive(envBlock)
	if err != nil {
		cleanupOnErr()
		return nil, fmt.Errorf("CreateProcess(powershell): %w", err)
	}

	hJob, err := windows.CreateJobObject(nil, nil)
	if err != nil {
		_ = windows.TerminateProcess(pi.Process, 1)
		_ = windows.CloseHandle(pi.Process)
		_ = windows.CloseHandle(pi.Thread)
		cleanupOnErr()
		return nil, fmt.Errorf("CreateJobObject: %w", err)
	}

	var jobInfo windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION
	jobInfo.BasicLimitInformation.LimitFlags = windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
	if _, err := windows.SetInformationJobObject(
		hJob,
		windows.JobObjectExtendedLimitInformation,
		uintptr(unsafe.Pointer(&jobInfo)),
		uint32(unsafe.Sizeof(jobInfo)),
	); err != nil {
		_ = windows.CloseHandle(hJob)
		_ = windows.TerminateProcess(pi.Process, 1)
		_ = windows.CloseHandle(pi.Process)
		_ = windows.CloseHandle(pi.Thread)
		cleanupOnErr()
		return nil, fmt.Errorf("SetInformationJobObject: %w", err)
	}

	if err := windows.AssignProcessToJobObject(hJob, pi.Process); err != nil {
		_ = windows.CloseHandle(hJob)
		_ = windows.TerminateProcess(pi.Process, 1)
		_ = windows.CloseHandle(pi.Process)
		_ = windows.CloseHandle(pi.Thread)
		cleanupOnErr()
		return nil, fmt.Errorf("AssignProcessToJobObject: %w", err)
	}

	sess := &conptySession{
		sid:        sid,
		hPC:        hPC,
		hJob:       hJob,
		hProcess:   pi.Process,
		hThread:    pi.Thread,
		inWrite:    inWrite,
		outRead:    outRead,
		procExited: make(chan struct{}),
		readDone:   make(chan struct{}),
		onOutput:   onOutput,
		onExit:     onExit,
	}

	go sess.readLoop()
	go sess.waitLoop()
	return sess, nil
}

func (s *conptySession) readLoop() {
	defer close(s.readDone)
	buf := make([]byte, 4096)
	for {
		s.mu.Lock()
		h := s.outRead
		closed := s.closed
		s.mu.Unlock()
		if closed || h == 0 {
			return
		}

		var n uint32
		err := windows.ReadFile(h, buf, &n, nil)
		if n > 0 && s.onOutput != nil {
			chunk := make([]byte, n)
			copy(chunk, buf[:n])
			s.onOutput(s.sid, chunk)
		}
		if err != nil || n == 0 {
			return
		}
	}
}

func (s *conptySession) waitLoop() {
	s.mu.Lock()
	hProc := s.hProcess
	s.mu.Unlock()

	var exitCode uint32
	if hProc != 0 {
		_, _ = windows.WaitForSingleObject(hProc, windows.INFINITE)
		_ = windows.GetExitCodeProcess(hProc, &exitCode)
	}
	close(s.procExited)

	s.mu.Lock()
	reason := s.exitReason
	s.mu.Unlock()
	if reason == "" {
		reason = "exited"
	}

	s.exitOnce.Do(func() {
		if s.onExit != nil {
			s.onExit(s.sid, int(exitCode), reason)
		}
	})

	go func() {
		_ = s.Close()
	}()
}

func (s *conptySession) Write(p []byte) error {
	if len(p) == 0 {
		return nil
	}
	s.writeMu.Lock()
	defer s.writeMu.Unlock()

	s.mu.Lock()
	h := s.inWrite
	closed := s.closed
	s.mu.Unlock()
	if closed || h == 0 {
		return errors.New("terminal session is closed")
	}

	off := 0
	for off < len(p) {
		var written uint32
		if err := windows.WriteFile(h, p[off:], &written, nil); err != nil {
			return err
		}
		if written == 0 {
			return errors.New("short write to ConPTY input pipe")
		}
		off += int(written)
	}
	return nil
}

func (s *conptySession) Resize(cols, rows int) error {
	c, r := ClampSize(cols, rows)
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closed || s.hPC == 0 {
		return errors.New("terminal session is closed")
	}
	return windows.ResizePseudoConsole(s.hPC, windows.Coord{X: int16(c), Y: int16(r)})
}

func (s *conptySession) Close() error {
	s.closeOnce.Do(func() {
		s.mu.Lock()
		s.closed = true
		if s.exitReason == "" {
			s.exitReason = "closed"
		}
		hJob := s.hJob
		s.hJob = 0
		hPC := s.hPC
		s.hPC = 0
		inWrite := s.inWrite
		s.inWrite = 0
		outRead := s.outRead
		s.outRead = 0
		s.mu.Unlock()

		// Ordre strict anti-deadlock :
		// 1. Terminer le Job Object (tue toute l'arborescence enfant) et fermer hJob.
		if hJob != 0 {
			_ = windows.TerminateJobObject(hJob, 0)
			_ = windows.CloseHandle(hJob)
		}
		// 2. Fermer le PseudoConsole (débloque le pipe de sortie côté conhost).
		if hPC != 0 {
			windows.ClosePseudoConsole(hPC)
		}
		// 3. Fermer inWrite et outRead.
		if inWrite != 0 {
			_ = windows.CloseHandle(inWrite)
		}
		if outRead != 0 {
			_ = windows.CloseHandle(outRead)
		}

		// Attendre brièvement que waitLoop ait fini WaitForSingleObject avant CloseHandle(hProcess).
		select {
		case <-s.procExited:
		case <-time.After(500 * time.Millisecond):
		}

		// 4. Fermer hProcess et hThread.
		s.mu.Lock()
		hProc := s.hProcess
		s.hProcess = 0
		hThread := s.hThread
		s.hThread = 0
		s.mu.Unlock()

		if hProc != 0 {
			_ = windows.CloseHandle(hProc)
		}
		if hThread != 0 {
			_ = windows.CloseHandle(hThread)
		}

		// 5. Attendre la goroutine de lecture avec timeout de sécurité.
		select {
		case <-s.readDone:
		case <-time.After(500 * time.Millisecond):
		}
	})
	return nil
}
