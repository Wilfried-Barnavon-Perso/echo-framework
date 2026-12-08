// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package protocol

import (
	"context"
	"image"
	"image/color"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/gorilla/websocket"

	"echo-desktop-agent/internal/capture"
	"echo-desktop-agent/internal/config"
	"echo-desktop-agent/internal/credentials"
	"echo-desktop-agent/internal/video"
)

type mockBackend struct {
	mu           sync.Mutex
	releaseCount int
	clickCount   int
}

func (m *mockBackend) ListMonitors() ([]capture.MonitorInfo, error) {
	return []capture.MonitorInfo{{ID: 1, Name: "MOCK1", Width: 64, Height: 64, Primary: true}}, nil
}

func (m *mockBackend) CaptureMonitor(mon capture.MonitorInfo, _ bool) (*image.RGBA, error) {
	img := image.NewRGBA(image.Rect(0, 0, mon.Width, mon.Height))
	for y := 0; y < mon.Height; y++ {
		for x := 0; x < mon.Width; x++ {
			img.SetRGBA(x, y, color.RGBA{R: 50, G: 100, B: 150, A: 255})
		}
	}
	return img, nil
}

func (m *mockBackend) DetectEncoders() []string { return []string{"jpeg"} }

func (m *mockBackend) NewVideoStreamer(encoders []string, preferH264 bool, onH264 func(packet []byte, isKey bool)) VideoStreamer {
	return video.NewStreamEncoder(encoders, preferH264, onH264)
}

func (m *mockBackend) CaptureAudioWAV(_ context.Context, d int) ([]byte, int, error) {
	return []byte("RIFFmock"), d, nil
}

func (m *mockBackend) StartLiveAudio(_ context.Context, _ func([]byte)) (AudioStream, error) {
	return nil, nil
}

func (m *mockBackend) Move(_, _ float64, _ capture.MonitorInfo) error { return nil }

func (m *mockBackend) Click(_, _ float64, _ string, _ int, _ capture.MonitorInfo) error {
	m.mu.Lock()
	m.clickCount++
	m.mu.Unlock()
	return nil
}

func (m *mockBackend) Drag(_, _, _, _ float64, _ string, _ capture.MonitorInfo) error { return nil }
func (m *mockBackend) Scroll(_, _, _, _ float64, _ capture.MonitorInfo) error         { return nil }
func (m *mockBackend) TypeText(_ string) error                                        { return nil }
func (m *mockBackend) PressKey(_ string) error                                        { return nil }
func (m *mockBackend) WriteClipboard(_ string) error                                  { return nil }

func (m *mockBackend) ReleaseAll() error {
	m.mu.Lock()
	m.releaseCount++
	m.mu.Unlock()
	return nil
}

func (m *mockBackend) getReleaseCount() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.releaseCount
}

func (m *mockBackend) HandleUIInput(_ map[string]any, _ capture.MonitorInfo) error { return nil }

func TestProtocolClientLifecycleAndThreeModeLock(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	testErrCh := make(chan error, 1)
	doneServer := make(chan struct{})

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			testErrCh <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		// 1. Handshake hello -> ready
		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			testErrCh <- err
			return
		}
		if hello["type"] != "hello" || hello["token"] != "ecd_v1.u1.d1.tok" {
			t.Errorf("unexpected hello: %+v", hello)
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": "private", "monitor_id": 1})

		// Lit le state_sync initial confirmant mode=private
		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			testErrCh <- err
			return
		}
		if initSync["type"] != "state_sync" || initSync["mode"] != config.ModePrivate {
			t.Errorf("expected initial private state_sync, got %+v", initSync)
		}

		// 2. Ping -> Pong
		_ = conn.WriteJSON(map[string]any{"type": "ping", "ts": 123})
		var pong map[string]any
		if err := conn.ReadJSON(&pong); err != nil || pong["type"] != "pong" {
			t.Fatalf("expected pong, got %+v (err=%v)", pong, err)
		}

		// 3. Mode private: screenshot refusé (423 desktop_private)
		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r1", "action": "screenshot", "params": map[string]any{}})
		var r1 map[string]any
		_ = conn.ReadJSON(&r1)
		if r1["ok"] != false || r1["error_code"] != "desktop_private" || int(r1["http_status"].(float64)) != 423 {
			t.Fatalf("expected 423 desktop_private, got %+v", r1)
		}

		// 4. Passage en observe -> screenshot + list_monitors OK, click refusé (423 desktop_observe_only)
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": "observe"})
		var syncObs map[string]any
		_ = conn.ReadJSON(&syncObs)
		if syncObs["mode"] != "observe" {
			t.Fatalf("expected observe mode sync, got %+v", syncObs)
		}

		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r2", "action": "screenshot", "params": map[string]any{}})
		var r2 map[string]any
		_ = conn.ReadJSON(&r2)
		if r2["ok"] != true {
			t.Fatalf("expected screenshot ok in observe, got %+v", r2)
		}

		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r3", "action": "list_monitors", "params": map[string]any{}})
		var r3 map[string]any
		// list_monitors émet state_sync puis rpc_res (ordre arbitraire sur goroutine vs sync)
		for i := 0; i < 2; i++ {
			var m map[string]any
			_ = conn.ReadJSON(&m)
			if m["type"] == "rpc_res" {
				r3 = m
			}
		}
		if r3["ok"] != true {
			t.Fatalf("expected list_monitors ok in observe, got %+v", r3)
		}

		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r4", "action": "click", "params": map[string]any{"x": 500, "y": 500}})
		var r4 map[string]any
		_ = conn.ReadJSON(&r4)
		if r4["ok"] != false || r4["error_code"] != "desktop_observe_only" || int(r4["http_status"].(float64)) != 423 {
			t.Fatalf("expected 423 desktop_observe_only, got %+v", r4)
		}

		// 5. Passage en control -> click OK
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": "control"})
		var syncCtrl map[string]any
		_ = conn.ReadJSON(&syncCtrl)

		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r5", "action": "click", "params": map[string]any{"x": 100, "y": 200}})
		var r5 map[string]any
		_ = conn.ReadJSON(&r5)
		if r5["ok"] != true {
			t.Fatalf("expected click ok in control, got %+v", r5)
		}
	}))
	defer srv.Close()

	wsURL := "ws" + strings.TrimPrefix(srv.URL, "http")
	backend := &mockBackend{}
	client := NewClient(credentials.StoredCredentials{
		WSURL: wsURL, DeviceID: "d1", DeviceName: "TestPC", Token: "ecd_v1.u1.d1.tok",
	}, "", backend)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-testErrCh:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for protocol test")
	}

	// Test TriggerKillSwitch (vérifie retour en private + ReleaseAll)
	beforeRel := backend.getReleaseCount()
	client.TriggerKillSwitch()
	if client.Status().Mode != config.ModePrivate {
		t.Fatalf("expected private after TriggerKillSwitch, got %s", client.Status().Mode)
	}
	if backend.getReleaseCount() <= beforeRel {
		t.Fatalf("expected ReleaseAll on TriggerKillSwitch")
	}
}

func TestProtocolCloseCodes4001And4003(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}

	runCloseCase := func(code int, expectedReason string, credPath string) {
		t.Helper()
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			conn, err := upgrader.Upgrade(w, r, nil)
			if err != nil {
				return
			}
			var hello map[string]any
			_ = conn.ReadJSON(&hello)
			_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": "private", "monitor_id": 1})
			var syncMsg map[string]any
			_ = conn.ReadJSON(&syncMsg)
			_ = conn.WriteControl(
				websocket.CloseMessage,
				websocket.FormatCloseMessage(code, expectedReason),
				time.Now().Add(time.Second),
			)
			_ = conn.Close()
		}))
		defer srv.Close()

		authCh := make(chan string, 2)
		client := NewClient(credentials.StoredCredentials{
			WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
			Token: "ecd_v1.u1.d1.tok",
		}, credPath, &mockBackend{})
		client.SetCallbacks(nil, func(reason string) {
			authCh <- reason
		})

		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		go client.Run(ctx)

		select {
		case got := <-authCh:
			if got != expectedReason {
				t.Fatalf("expected auth reason %q, got %q", expectedReason, got)
			}
		case <-time.After(3 * time.Second):
			t.Fatalf("timeout waiting for OnAuthFailed(%s)", expectedReason)
		}

		// Vérifier aucune boucle infinie de reconnexion
		select {
		case extra := <-authCh:
			t.Fatalf("unexpected second auth failure (%s), loop not stopped", extra)
		case <-time.After(250 * time.Millisecond):
		}
	}

	runCloseCase(config.WSCloseAuthInvalidOrExpired, "expired", "")

	tmpCred := filepath.Join(t.TempDir(), "credentials.dpapi")
	if err := os.WriteFile(tmpCred, []byte("dummy"), 0o600); err != nil {
		t.Fatalf("write dummy cred: %v", err)
	}
	runCloseCase(config.WSCloseRevoked, "revoked", tmpCred)
	if _, err := os.Stat(tmpCred); !os.IsNotExist(err) {
		t.Fatalf("expected credentials file removed on 4003")
	}
}
