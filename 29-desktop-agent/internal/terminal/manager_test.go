// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package terminal

import (
	"bytes"
	"fmt"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"echo-desktop-agent/internal/config"
)

type fakePTYSession struct {
	sid       string
	mu        sync.Mutex
	written   bytes.Buffer
	cols      int
	rows      int
	closed    bool
	onOutput  func(string, []byte)
	onExit    func(string, int, string)
	closeOnce sync.Once
}

func (f *fakePTYSession) Write(p []byte) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.written.Write(p)
	if f.onOutput != nil {
		out := make([]byte, len(p))
		copy(out, p)
		f.onOutput(f.sid, out)
	}
	return nil
}

func (f *fakePTYSession) Resize(cols, rows int) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.cols, f.rows = ClampSize(cols, rows)
	return nil
}

func (f *fakePTYSession) Close() error {
	f.closeOnce.Do(func() {
		f.mu.Lock()
		f.closed = true
		f.mu.Unlock()
		if f.onExit != nil {
			f.onExit(f.sid, 0, "closed")
		}
	})
	return nil
}

func TestClampSize(t *testing.T) {
	cases := []struct {
		inC, inR     int
		wantC, wantR int
	}{
		{0, 0, 120, 32},
		{-10, -5, 120, 32},
		{10, 2, 20, 5},
		{20, 5, 20, 5},
		{100, 30, 100, 30},
		{999, 999, 500, 200},
	}
	for _, tc := range cases {
		c, r := ClampSize(tc.inC, tc.inR)
		if c != tc.wantC || r != tc.wantR {
			t.Fatalf("ClampSize(%d, %d) = (%d, %d), want (%d, %d)", tc.inC, tc.inR, c, r, tc.wantC, tc.wantR)
		}
	}
}

func TestManagerLifecycleAndMaxSessions(t *testing.T) {
	var outMu sync.Mutex
	outMap := make(map[string][]byte)
	exitCh := make(chan string, 16)

	var createdMu sync.Mutex
	created := make(map[string]*fakePTYSession)

	mgr := newManagerWithFactory(
		config.TerminalMaxSessions,
		func(sid string, data []byte) {
			outMu.Lock()
			outMap[sid] = append(outMap[sid], data...)
			outMu.Unlock()
		},
		func(sid string, _ int, _ string) {
			exitCh <- sid
		},
		func(sid string, cols, rows int, onOut func(string, []byte), onExit func(string, int, string)) (ptySession, error) {
			f := &fakePTYSession{
				sid:      sid,
				cols:     cols,
				rows:     rows,
				onOutput: onOut,
				onExit:   onExit,
			}
			createdMu.Lock()
			created[sid] = f
			createdMu.Unlock()
			return f, nil
		},
	)

	for i := 0; i < config.TerminalMaxSessions; i++ {
		sid := fmt.Sprintf("term-%d", i)
		if err := mgr.Open(sid, 0, 0); err != nil {
			t.Fatalf("Open(%s) failed: %v", sid, err)
		}
	}
	if mgr.Count() != config.TerminalMaxSessions {
		t.Fatalf("expected Count()=%d, got %d", config.TerminalMaxSessions, mgr.Count())
	}
	if err := mgr.Open("term-overflow", 80, 24); err == nil {
		t.Fatalf("expected error opening > %d sessions", config.TerminalMaxSessions)
	}
	if err := mgr.Open("term-0", 80, 24); err == nil {
		t.Fatalf("expected error opening duplicate session")
	}

	if err := mgr.Write("term-0", []byte("ping")); err != nil {
		t.Fatalf("Write failed: %v", err)
	}
	if err := mgr.Resize("term-0", 100, 30); err != nil {
		t.Fatalf("Resize failed: %v", err)
	}
	createdMu.Lock()
	f0 := created["term-0"]
	createdMu.Unlock()
	f0.mu.Lock()
	if f0.cols != 100 || f0.rows != 30 {
		t.Fatalf("expected resize 100x30, got %dx%d", f0.cols, f0.rows)
	}
	f0.mu.Unlock()

	outMu.Lock()
	if string(outMap["term-0"]) != "ping" {
		t.Fatalf("expected output 'ping', got %q", outMap["term-0"])
	}
	outMu.Unlock()

	if err := mgr.Close("term-0"); err != nil {
		t.Fatalf("Close failed: %v", err)
	}
	if mgr.Count() != config.TerminalMaxSessions-1 {
		t.Fatalf("expected Count()=%d after Close, got %d", config.TerminalMaxSessions-1, mgr.Count())
	}

	// Vérifier qu'une nouvelle session peut être ouverte après Close.
	if err := mgr.Open("term-reopened", 90, 25); err != nil {
		t.Fatalf("Open after Close failed: %v", err)
	}
	mgr.CloseAll()
	if mgr.Count() != 0 {
		t.Fatalf("expected Count()=0 after CloseAll, got %d", mgr.Count())
	}

	// Vérifier Close sur session inconnue (idempotent).
	if err := mgr.Close("does-not-exist"); err != nil {
		t.Fatalf("expected idempotent Close on missing session, got %v", err)
	}
}

func TestWindowsConPTYSmoke(t *testing.T) {
	if runtime.GOOS != "windows" {
		t.Skip("ConPTY smoke test requires Windows")
	}

	var outMu sync.Mutex
	var outBuf bytes.Buffer
	gotMarker := make(chan struct{})
	var markerOnce sync.Once

	exitCh := make(chan struct {
		sid    string
		code   int
		reason string
	}, 2)

	mgr := NewManager(
		func(sid string, data []byte) {
			outMu.Lock()
			outBuf.Write(data)
			hasMarker := strings.Contains(outBuf.String(), "ECHO_CONPTY_OK")
			outMu.Unlock()
			if hasMarker {
				markerOnce.Do(func() { close(gotMarker) })
			}
		},
		func(sid string, code int, reason string) {
			exitCh <- struct {
				sid    string
				code   int
				reason string
			}{sid: sid, code: code, reason: reason}
		},
	)
	defer mgr.CloseAll()

	const sid = "smoke-conpty-1"
	if err := mgr.Open(sid, 120, 32); err != nil {
		t.Fatalf("Open ConPTY failed: %v", err)
	}
	if mgr.Count() != 1 {
		t.Fatalf("expected Count()=1, got %d", mgr.Count())
	}

	if err := mgr.Resize(sid, 100, 30); err != nil {
		t.Fatalf("Resize(100, 30) failed: %v", err)
	}

	if err := mgr.Write(sid, []byte("echo ECHO_CONPTY_OK\r\n")); err != nil {
		t.Fatalf("Write failed: %v", err)
	}

	select {
	case <-gotMarker:
	case <-time.After(15 * time.Second):
		outMu.Lock()
		dump := outBuf.String()
		outMu.Unlock()
		t.Fatalf("timeout waiting for ECHO_CONPTY_OK in ConPTY output; captured=%q", dump)
	}

	if err := mgr.Close(sid); err != nil {
		t.Fatalf("Close failed: %v", err)
	}
	if mgr.Count() != 0 {
		t.Fatalf("expected Count()=0 after Close, got %d", mgr.Count())
	}

	select {
	case ev := <-exitCh:
		if ev.sid != sid {
			t.Fatalf("unexpected exit sid: %q", ev.sid)
		}
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for onExit after Close")
	}
}
