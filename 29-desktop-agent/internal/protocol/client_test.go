// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package protocol

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"image"
	"image/color"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/gorilla/websocket"

	"echo-desktop-agent/internal/capture"
	"echo-desktop-agent/internal/config"
	"echo-desktop-agent/internal/credentials"
	"echo-desktop-agent/internal/input"
	"echo-desktop-agent/internal/terminal"
	"echo-desktop-agent/internal/video"
)

type mockAudioStream struct{}

func (m *mockAudioStream) Stop() {}

type mockBackend struct {
	mu              sync.Mutex
	releaseCalls    int
	clickCount      int
	pressKeyCount   int
	pressKeyCalls   []string
	uiInputCalls    int
	abortCalls      int
	liveAudioCalls  int
	captureCalls    int
	clipPayload     []byte
	recordingActive bool
	inputErr        error
	clipboardText   string
	clipboardErr    error
	startLiveAudio  func(ctx context.Context, onChunk func([]byte)) (AudioStream, error)
	termSessions    map[string][2]int
	termWrites      map[string][][]byte
	termResizes     map[string][][2]int
	termClosed      []string
	termCloseAll    int
	onTermOut       func(string, []byte)
	onTermExit      func(string, int, string)
	termEcho        bool
}

func (m *mockBackend) ListMonitors() ([]capture.MonitorInfo, error) {
	return []capture.MonitorInfo{{ID: 1, Name: "MOCK1", Width: 2560, Height: 1440, Primary: true}}, nil
}

func (m *mockBackend) CaptureMonitor(mon capture.MonitorInfo, _ bool) (*image.RGBA, error) {
	m.mu.Lock()
	m.captureCalls++
	m.mu.Unlock()
	img := image.NewRGBA(image.Rect(0, 0, mon.Width, mon.Height))
	if mon.Width > 0 && mon.Height > 0 {
		img.SetRGBA(0, 0, color.RGBA{R: 50, G: 100, B: 150, A: 255})
	}
	return img, nil
}

func (m *mockBackend) DetectEncoders() []string { return []string{"jpeg"} }

func (m *mockBackend) NewVideoStreamer(encoders []string, preferH264 bool, onH264 func(packet []byte, isKey bool)) VideoStreamer {
	return video.NewStreamEncoder(encoders, preferH264, onH264)
}

func (m *mockBackend) StartLiveAudio(ctx context.Context, onChunk func([]byte)) (AudioStream, error) {
	m.mu.Lock()
	m.liveAudioCalls++
	fn := m.startLiveAudio
	m.mu.Unlock()
	if fn != nil {
		return fn(ctx, onChunk)
	}
	return &mockAudioStream{}, nil
}

func (m *mockBackend) ObserveClip(_ context.Context, _ capture.MonitorInfo, durationSec, fps float64, includeAudio bool) (*video.ClipResult, error) {
	m.mu.Lock()
	data := append([]byte(nil), m.clipPayload...)
	m.mu.Unlock()
	return &video.ClipResult{
		Data:            data,
		DurationSec:     durationSec,
		FPS:             fps,
		AudioIncluded:   includeAudio,
		TruncatedBySize: false,
	}, nil
}

func (m *mockBackend) StartClipRecording(_ context.Context, _ capture.MonitorInfo, _ float64, _ bool, _ float64) error {
	m.mu.Lock()
	m.recordingActive = true
	m.mu.Unlock()
	return nil
}

func (m *mockBackend) StopClipRecording(_ context.Context, _ float64) (*video.ClipResult, error) {
	m.mu.Lock()
	m.recordingActive = false
	data := append([]byte(nil), m.clipPayload...)
	m.mu.Unlock()
	return &video.ClipResult{
		Data:            data,
		DurationSec:     1.5,
		FPS:             2.0,
		AudioIncluded:   true,
		TruncatedBySize: false,
	}, nil
}

func (m *mockBackend) AbortClipRecording() {
	m.mu.Lock()
	m.abortCalls++
	m.recordingActive = false
	m.mu.Unlock()
}

func (m *mockBackend) Move(_, _ float64, _ capture.MonitorInfo) error {
	m.mu.Lock()
	err := m.inputErr
	m.mu.Unlock()
	return err
}

func (m *mockBackend) Click(_, _ float64, _ string, _ int, _ capture.MonitorInfo) error {
	m.mu.Lock()
	m.clickCount++
	err := m.inputErr
	m.mu.Unlock()
	return err
}

func (m *mockBackend) Drag(_, _, _, _ float64, _ string, _ capture.MonitorInfo) error {
	m.mu.Lock()
	err := m.inputErr
	m.mu.Unlock()
	return err
}

func (m *mockBackend) Scroll(_, _, _, _ float64, _ capture.MonitorInfo) error {
	m.mu.Lock()
	err := m.inputErr
	m.mu.Unlock()
	return err
}

func (m *mockBackend) TypeText(_ string) error {
	m.mu.Lock()
	err := m.inputErr
	m.mu.Unlock()
	return err
}

func (m *mockBackend) PressKey(combo string) error {
	m.mu.Lock()
	m.pressKeyCount++
	m.pressKeyCalls = append(m.pressKeyCalls, combo)
	err := m.inputErr
	m.mu.Unlock()
	return err
}
func (m *mockBackend) WriteClipboard(text string) error {
	m.mu.Lock()
	m.clipboardText = text
	err := m.clipboardErr
	m.mu.Unlock()
	return err
}

func (m *mockBackend) ReadClipboard() (string, error) {
	m.mu.Lock()
	txt := m.clipboardText
	err := m.clipboardErr
	m.mu.Unlock()
	return txt, err
}

func (m *mockBackend) ReleaseAll() error {
	m.mu.Lock()
	m.releaseCalls++
	m.mu.Unlock()
	return nil
}

func (m *mockBackend) HandleUIInput(_ map[string]any, _ capture.MonitorInfo) error {
	m.mu.Lock()
	m.uiInputCalls++
	m.mu.Unlock()
	return nil
}

func (m *mockBackend) SetTerminalCallbacks(onOutput func(sessionID string, data []byte), onExit func(sessionID string, exitCode int, reason string)) {
	m.mu.Lock()
	m.onTermOut = onOutput
	m.onTermExit = onExit
	m.mu.Unlock()
}

func (m *mockBackend) OpenTerminal(sessionID string, cols, rows int) error {
	m.mu.Lock()
	if m.termSessions == nil {
		m.termSessions = make(map[string][2]int)
	}
	m.termSessions[sessionID] = [2]int{cols, rows}
	m.mu.Unlock()
	return nil
}

func (m *mockBackend) WriteTerminal(sessionID string, data []byte) error {
	m.mu.Lock()
	if m.termWrites == nil {
		m.termWrites = make(map[string][][]byte)
	}
	cp := append([]byte(nil), data...)
	m.termWrites[sessionID] = append(m.termWrites[sessionID], cp)
	echo := m.termEcho
	cb := m.onTermOut
	m.mu.Unlock()
	if echo && cb != nil {
		cb(sessionID, append([]byte("ECHO:"), cp...))
	}
	return nil
}

func (m *mockBackend) ResizeTerminal(sessionID string, cols, rows int) error {
	m.mu.Lock()
	if m.termResizes == nil {
		m.termResizes = make(map[string][][2]int)
	}
	m.termResizes[sessionID] = append(m.termResizes[sessionID], [2]int{cols, rows})
	if _, ok := m.termSessions[sessionID]; ok {
		m.termSessions[sessionID] = [2]int{cols, rows}
	}
	m.mu.Unlock()
	return nil
}

func (m *mockBackend) CloseTerminal(sessionID string) error {
	m.mu.Lock()
	_, existed := m.termSessions[sessionID]
	if existed {
		delete(m.termSessions, sessionID)
	}
	m.termClosed = append(m.termClosed, sessionID)
	cb := m.onTermExit
	m.mu.Unlock()
	if existed && cb != nil {
		cb(sessionID, 0, "closed")
	}
	return nil
}

func (m *mockBackend) CloseAllTerminals() {
	m.mu.Lock()
	m.termCloseAll++
	sids := make([]string, 0, len(m.termSessions))
	for sid := range m.termSessions {
		sids = append(sids, sid)
	}
	m.termSessions = make(map[string][2]int)
	cb := m.onTermExit
	m.mu.Unlock()
	if cb != nil {
		for _, sid := range sids {
			cb(sid, 0, "closed")
		}
	}
}

func (m *mockBackend) stats() (releaseCalls, uiInputCalls, abortCalls, liveAudioCalls, captureCalls, clickCount int) {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.releaseCalls, m.uiInputCalls, m.abortCalls, m.liveAudioCalls, m.captureCalls, m.clickCount
}

func makeDeterministicClipPayload(size int) []byte {
	buf := make([]byte, size)
	for i := range buf {
		buf[i] = byte((i*31 + 7) & 0xFF)
	}
	return buf
}

func readClipChunksAndRPCRes(t *testing.T, conn *websocket.Conn, expectedReqID string) ([]byte, map[string]any) {
	t.Helper()
	type chunkItem struct {
		seq  uint32
		data []byte
	}
	var chunks []chunkItem
	var rpcRes map[string]any

	for {
		mt, raw, err := conn.ReadMessage()
		if err != nil {
			t.Fatalf("ReadMessage failed while reading clip: %v", err)
		}
		if mt == websocket.BinaryMessage {
			if len(raw) < 37 || raw[0] != config.ChanClip {
				t.Fatalf("unexpected binary frame during clip transfer: len=%d chan=0x%02x", len(raw), raw[0])
			}
			gotReqID := string(raw[1:33])
			if gotReqID != expectedReqID {
				t.Fatalf("chunk reqID mismatch: got %q want %q", gotReqID, expectedReqID)
			}
			seq := binary.BigEndian.Uint32(raw[33:37])
			chunks = append(chunks, chunkItem{seq: seq, data: append([]byte(nil), raw[37:]...)})
			continue
		}
		var msg map[string]any
		if err := json.Unmarshal(raw, &msg); err != nil {
			t.Fatalf("json unmarshal failed: %v", err)
		}
		if msg["type"] == "rpc_res" && msg["req_id"] == expectedReqID {
			rpcRes = msg
			break
		}
	}

	var reassembled bytes.Buffer
	for i, ch := range chunks {
		if ch.seq != uint32(i) {
			t.Fatalf("chunk seq out of order: got %d want %d", ch.seq, i)
		}
		reassembled.Write(ch.data)
	}
	return reassembled.Bytes(), rpcRes
}

func TestProtocolClientLifecycleAndFiveModeLock(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	testErrCh := make(chan error, 1)
	doneServer := make(chan struct{})

	clipSize := 600 * 1024 // > 256 KiB -> 3 chunks (256 KiB + 256 KiB + 88 KiB)
	clipPayload := makeDeterministicClipPayload(clipSize)
	backend := &mockBackend{clipPayload: clipPayload}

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
		if hello["agent_version"] != config.AgentVersion {
			t.Errorf("unexpected agent_version in hello: got %v want %q", hello["agent_version"], config.AgentVersion)
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeAgentControl, "monitor_id": 1})

		// Lit le state_sync initial confirmant mode=local_only (même si ready suggérait autre chose).
		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			testErrCh <- err
			return
		}
		if initSync["type"] != "state_sync" || initSync["mode"] != config.ModeLocalOnly {
			t.Errorf("expected initial local_only state_sync, got %+v", initSync)
		}

		// 2. Ping -> Pong
		_ = conn.WriteJSON(map[string]any{"type": "ping", "ts": 123})
		var pong map[string]any
		if err := conn.ReadJSON(&pong); err != nil || pong["type"] != "pong" {
			t.Fatalf("expected pong, got %+v (err=%v)", pong, err)
		}

		// 3. Mode local_only : stream_start, audio_start, input ignorés ; screenshot refusé (423 desktop_local_only).
		_ = conn.WriteJSON(map[string]any{"type": "stream_start", "h264": false})
		_ = conn.WriteJSON(map[string]any{"type": "audio_start"})
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"kind": "mouse_move", "x": 100, "y": 100}})
		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r1", "action": "screenshot", "params": map[string]any{}})
		var r1 map[string]any
		if err := conn.ReadJSON(&r1); err != nil {
			t.Fatalf("read r1 failed: %v", err)
		}
		if r1["ok"] != false || r1["error_code"] != "desktop_local_only" || int(r1["http_status"].(float64)) != 423 {
			t.Fatalf("expected 423 desktop_local_only, got %+v", r1)
		}
		_, uiIn, _, liveAud, capCalls, _ := backend.stats()
		if uiIn != 0 || liveAud != 0 || capCalls != 0 {
			t.Fatalf("local_only allowed side-effects: uiIn=%d liveAud=%d capCalls=%d", uiIn, liveAud, capCalls)
		}

		// 4. Mode user_view : screenshot refusé (423 desktop_user_view), input ignoré.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserView})
		var syncUV map[string]any
		if err := conn.ReadJSON(&syncUV); err != nil || syncUV["mode"] != config.ModeUserView {
			t.Fatalf("expected user_view sync, got %+v (err=%v)", syncUV, err)
		}
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"kind": "mouse_move", "x": 100, "y": 100}})
		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r2", "action": "screenshot", "params": map[string]any{}})
		var r2 map[string]any
		_ = conn.ReadJSON(&r2)
		if r2["ok"] != false || r2["error_code"] != "desktop_user_view" || int(r2["http_status"].(float64)) != 423 {
			t.Fatalf("expected 423 desktop_user_view, got %+v", r2)
		}
		_, uiIn, _, _, _, _ = backend.stats()
		if uiIn != 0 {
			t.Fatalf("user_view must ignore UI input, got uiIn=%d", uiIn)
		}

		// 5. Mode agent_view : screenshot full <= 1536, crop <= 768, click refusé (423), input ignoré.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeAgentView})
		var syncAV map[string]any
		if err := conn.ReadJSON(&syncAV); err != nil || syncAV["mode"] != config.ModeAgentView {
			t.Fatalf("expected agent_view sync, got %+v (err=%v)", syncAV, err)
		}
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"kind": "mouse_move", "x": 200, "y": 200}})
		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r3", "action": "screenshot", "params": map[string]any{}})
		var r3 map[string]any
		_ = conn.ReadJSON(&r3)
		if r3["ok"] != true {
			t.Fatalf("expected full screenshot ok in agent_view, got %+v", r3)
		}
		res3 := r3["result"].(map[string]any)
		w3, h3 := int(res3["width"].(float64)), int(res3["height"].(float64))
		if w3 != config.ScreenshotMaxDim || h3 != 864 {
			t.Fatalf("expected full screenshot resized to 1536x864, got %dx%d", w3, h3)
		}

		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "r4",
			"action": "screenshot",
			"params": map[string]any{"region": []any{0, 0, 500, 1000}},
		})
		var r4 map[string]any
		_ = conn.ReadJSON(&r4)
		if r4["ok"] != true {
			t.Fatalf("expected cropped screenshot ok in agent_view, got %+v", r4)
		}
		res4 := r4["result"].(map[string]any)
		w4, h4 := int(res4["width"].(float64)), int(res4["height"].(float64))
		if w4 > config.ScreenshotCropMaxDim || h4 != config.ScreenshotCropMaxDim || res4["cropped"] != true {
			t.Fatalf("expected cropped screenshot <= 768 (683x768), got %dx%d cropped=%v", w4, h4, res4["cropped"])
		}

		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r5", "action": "click", "params": map[string]any{"x": 500, "y": 500}})
		var r5 map[string]any
		_ = conn.ReadJSON(&r5)
		if r5["ok"] != false || r5["error_code"] != "desktop_observe_only" || int(r5["http_status"].(float64)) != 423 {
			t.Fatalf("expected 423 desktop_observe_only, got %+v", r5)
		}
		_, uiIn, _, _, _, _ = backend.stats()
		if uiIn != 0 {
			t.Fatalf("agent_view must ignore UI input, got uiIn=%d", uiIn)
		}

		// 6. Mode user_control : input UI exécuté, screenshot & observe_clip (chunks 0x03) OK, click IA refusé.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserControl})
		var syncUC map[string]any
		if err := conn.ReadJSON(&syncUC); err != nil || syncUC["mode"] != config.ModeUserControl {
			t.Fatalf("expected user_control sync, got %+v (err=%v)", syncUC, err)
		}
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"kind": "mouse_move", "x": 300, "y": 300}})
		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r6", "action": "click", "params": map[string]any{"x": 100, "y": 100}})
		var r6 map[string]any
		_ = conn.ReadJSON(&r6)
		if r6["ok"] != false || r6["error_code"] != "desktop_observe_only" {
			t.Fatalf("expected 423 desktop_observe_only in user_control, got %+v", r6)
		}
		_, uiIn, _, _, _, _ = backend.stats()
		if uiIn != 1 {
			t.Fatalf("expected UI input executed in user_control, got uiIn=%d", uiIn)
		}

		obsReqID := "0123456789abcdef0123456789abcdef"
		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": obsReqID,
			"action": "observe_clip",
			"params": map[string]any{"duration_sec": 2.0, "fps": 4.0, "include_audio": true},
		})
		gotObsClip, obsRes := readClipChunksAndRPCRes(t, conn, obsReqID)
		if !bytes.Equal(gotObsClip, clipPayload) {
			t.Fatalf("observe_clip reassembled payload mismatch: got %d bytes, want %d bytes", len(gotObsClip), len(clipPayload))
		}
		obsResult := obsRes["result"].(map[string]any)
		if obsRes["ok"] != true ||
			obsResult["mime_type"] != "video/mp4" ||
			int(obsResult["size_bytes"].(float64)) != clipSize ||
			int(obsResult["chunk_count"].(float64)) != 3 ||
			obsResult["audio_included"] != true ||
			obsResult["truncated_by_size"] != false {
			t.Fatalf("unexpected observe_clip rpc_res: %+v", obsRes)
		}

		// 7. Mode agent_control : click IA OK, input UI ignoré, record_start/record_stop chunks 0x03 OK.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeAgentControl})
		var syncAC map[string]any
		if err := conn.ReadJSON(&syncAC); err != nil || syncAC["mode"] != config.ModeAgentControl {
			t.Fatalf("expected agent_control sync, got %+v (err=%v)", syncAC, err)
		}
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"kind": "mouse_move", "x": 400, "y": 400}})
		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "r7", "action": "click", "params": map[string]any{"x": 100, "y": 200}})
		var r7 map[string]any
		_ = conn.ReadJSON(&r7)
		if r7["ok"] != true {
			t.Fatalf("expected click ok in agent_control, got %+v", r7)
		}
		_, uiIn, _, _, _, clicks := backend.stats()
		if uiIn != 1 || clicks != 1 {
			t.Fatalf("agent_control mismatch: uiIn=%d (want 1) clicks=%d (want 1)", uiIn, clicks)
		}

		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "rec_start_1",
			"action": "record_start",
			"params": map[string]any{"fps": 2.0, "include_audio": true, "max_duration_sec": 30.0},
		})
		var rStart map[string]any
		_ = conn.ReadJSON(&rStart)
		if rStart["ok"] != true || rStart["result"].(map[string]any)["recording"] != true {
			t.Fatalf("expected record_start ok, got %+v", rStart)
		}

		stopReqID := "fedcba9876543210fedcba9876543210"
		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": stopReqID,
			"action": "record_stop",
			"params": map[string]any{"tail_wait_sec": 0.0},
		})
		gotRecClip, stopRes := readClipChunksAndRPCRes(t, conn, stopReqID)
		if !bytes.Equal(gotRecClip, clipPayload) {
			t.Fatalf("record_stop reassembled payload mismatch: got %d bytes, want %d bytes", len(gotRecClip), len(clipPayload))
		}
		stopResult := stopRes["result"].(map[string]any)
		if stopRes["ok"] != true ||
			stopResult["mime_type"] != "video/mp4" ||
			int(stopResult["size_bytes"].(float64)) != clipSize ||
			int(stopResult["chunk_count"].(float64)) != 3 {
			t.Fatalf("unexpected record_stop rpc_res: %+v", stopRes)
		}
	}))
	defer srv.Close()

	wsURL := "ws" + strings.TrimPrefix(srv.URL, "http")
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

	// Test TriggerKillSwitch (vérifie retour en local_only + AbortClipRecording + ReleaseAll)
	beforeRel, _, beforeAbort, _, _, _ := backend.stats()
	client.TriggerKillSwitch()
	if client.Status().Mode != config.ModeLocalOnly {
		t.Fatalf("expected local_only after TriggerKillSwitch, got %s", client.Status().Mode)
	}
	afterRel, _, afterAbort, _, _, _ := backend.stats()
	if afterRel <= beforeRel {
		t.Fatalf("expected ReleaseAll on TriggerKillSwitch")
	}
	if afterAbort <= beforeAbort {
		t.Fatalf("expected AbortClipRecording on TriggerKillSwitch")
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
			_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})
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

func TestRemoteModeChangeCallback(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	reachedAgentCtrl := make(chan struct{})
	localDone := make(chan struct{})
	syncModes := make(chan string, 16)
	serverErr := make(chan error, 1)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		// 1. Changement effectif local_only -> user_view
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserView})
		var s1 map[string]any
		if err := conn.ReadJSON(&s1); err != nil {
			serverErr <- err
			return
		}
		syncModes <- s1["mode"].(string)

		// 2. Doublon user_view -> user_view (aucun callback)
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserView})
		var s2 map[string]any
		if err := conn.ReadJSON(&s2); err != nil {
			serverErr <- err
			return
		}
		syncModes <- s2["mode"].(string)

		// 3. Changement effectif user_view -> agent_control
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeAgentControl})
		var s3 map[string]any
		if err := conn.ReadJSON(&s3); err != nil {
			serverErr <- err
			return
		}
		syncModes <- s3["mode"].(string)
		close(reachedAgentCtrl)

		// Attendre SetLocalMode et TriggerKillSwitch
		for i := 0; i < 2; i++ {
			var sx map[string]any
			if err := conn.ReadJSON(&sx); err != nil {
				serverErr <- err
				return
			}
			syncModes <- sx["mode"].(string)
		}
		<-localDone
	}))
	defer srv.Close()

	type modeEv struct {
		prev string
		next string
	}
	events := make(chan modeEv, 8)
	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", &mockBackend{})
	client.SetOnRemoteModeChange(func(prevMode, newMode string) {
		events <- modeEv{prev: prevMode, next: newMode}
	})

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-reachedAgentCtrl:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for remote mode transitions")
	}

	// Vérifie exactement 2 callbacks (user_view puis agent_control, pas pour le doublon).
	ev1 := <-events
	if ev1.prev != config.ModeLocalOnly || ev1.next != config.ModeUserView {
		t.Fatalf("unexpected first remote mode event: %+v", ev1)
	}
	ev2 := <-events
	if ev2.prev != config.ModeUserView || ev2.next != config.ModeAgentControl {
		t.Fatalf("unexpected second remote mode event: %+v", ev2)
	}
	select {
	case extra := <-events:
		t.Fatalf("unexpected callback on duplicate set_mode: %+v", extra)
	case <-time.After(100 * time.Millisecond):
	}

	// SetLocalMode et TriggerKillSwitch ne doivent PAS déclencher onRemoteModeChange.
	client.SetLocalMode(config.ModeUserControl)
	client.TriggerKillSwitch()

	for i := 0; i < 5; i++ {
		select {
		case <-syncModes:
		case err := <-serverErr:
			t.Fatalf("server error: %v", err)
		case <-time.After(3 * time.Second):
			t.Fatalf("timeout waiting for state_sync #%d", i+1)
		}
	}
	close(localDone)

	select {
	case extra := <-events:
		t.Fatalf("unexpected onRemoteModeChange after local action: %+v", extra)
	case <-time.After(150 * time.Millisecond):
	}
}

func TestKillSwitchPausesAgentUntilLocalResume(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	readyForKillSwitch := make(chan struct{})
	firstConnClosed := make(chan struct{})
	reconnected := make(chan struct{})
	serverErr := make(chan error, 1)

	var connMu sync.Mutex
	connCount := 0

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()

		connMu.Lock()
		connCount++
		curConn := connCount
		connMu.Unlock()

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		if curConn == 1 {
			if err := conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeAgentControl}); err != nil {
				serverErr <- err
				return
			}
			var syncAC map[string]any
			if err := conn.ReadJSON(&syncAC); err != nil || syncAC["mode"] != config.ModeAgentControl {
				serverErr <- err
				return
			}
			close(readyForKillSwitch)

			// TriggerKillSwitch envoie d'abord state_sync(local_only) puis coupe le WSS via SetPaused(true).
			var syncKS map[string]any
			if err := conn.ReadJSON(&syncKS); err != nil || syncKS["mode"] != config.ModeLocalOnly {
				t.Errorf("expected local_only state_sync on kill-switch, got %+v (err=%v)", syncKS, err)
				return
			}
			for {
				if _, _, err := conn.ReadMessage(); err != nil {
					break
				}
			}
			close(firstConnClosed)
			return
		}

		if curConn == 2 {
			if initSync["mode"] != config.ModeLocalOnly {
				t.Errorf("expected local_only on reconnect after resume, got %+v", initSync)
			}
			close(reconnected)
			for {
				if _, _, err := conn.ReadMessage(); err != nil {
					break
				}
			}
		}
	}))
	defer srv.Close()

	backend := &mockBackend{}
	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-readyForKillSwitch:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for agent_control")
	}

	beforeRel, _, beforeAbort, _, _, _ := backend.stats()
	client.TriggerKillSwitch()

	st := client.Status()
	if st.Mode != config.ModeLocalOnly {
		t.Fatalf("expected ModeLocalOnly after TriggerKillSwitch, got %s", st.Mode)
	}
	if !st.Paused {
		t.Fatalf("expected Paused == true after TriggerKillSwitch")
	}
	afterRel, _, afterAbort, _, _, _ := backend.stats()
	if afterRel <= beforeRel || afterAbort <= beforeAbort {
		t.Fatalf("expected ReleaseAll and AbortClipRecording on TriggerKillSwitch")
	}

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-firstConnClosed:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for WSS disconnect on kill-switch pause")
	}

	// Changer le mode local ou attendre ne doit PAS lever la pause ni reconnecter.
	client.SetLocalMode(config.ModeUserView)
	if !client.Status().Paused {
		t.Fatalf("expected Paused == true after SetLocalMode while paused")
	}
	time.Sleep(150 * time.Millisecond)
	connMu.Lock()
	gotCount := connCount
	connMu.Unlock()
	if gotCount != 1 {
		t.Fatalf("expected no reconnect while paused, got connCount=%d", gotCount)
	}

	// Seul SetPaused(false) lève la pause et rétablit la connexion WSS.
	client.SetPaused(false)
	if client.Status().Paused {
		t.Fatalf("expected Paused == false after SetPaused(false)")
	}

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-reconnected:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for reconnect after SetPaused(false)")
	}
}

func TestFrameAckWindowClampedToLiveMaxWindow(t *testing.T) {
	c := NewClient(credentials.StoredCredentials{Token: "ecd_v1.u1.d1.tok"}, "", &mockBackend{})
	c.mu.Lock()
	c.mode = config.ModeUserView
	c.video = &videoCtrlState{
		credit:    0,
		fps:       config.LiveDefaultFPS,
		ackWakeCh: make(chan struct{}, 1),
	}
	c.mu.Unlock()

	ctx := context.Background()
	c.handleServerMessage(ctx, nil, map[string]any{"type": "frameAck", "window": 10})
	c.video.mu.Lock()
	gotHigh := c.video.credit
	c.video.mu.Unlock()
	if gotHigh != config.LiveMaxWindow {
		t.Fatalf("expected frameAck window clamped to %d, got %d", config.LiveMaxWindow, gotHigh)
	}

	for w := 1; w <= config.LiveMaxWindow; w++ {
		c.handleServerMessage(ctx, nil, map[string]any{"type": "frameAck", "window": w})
		c.video.mu.Lock()
		got := c.video.credit
		c.video.mu.Unlock()
		if got != w {
			t.Fatalf("expected frameAck window=%d preserved, got %d", w, got)
		}
	}
}

func TestClampLiveFPS(t *testing.T) {
	cases := []struct {
		in   int
		want int
	}{
		{0, config.LiveDefaultFPS},
		{-5, config.LiveDefaultFPS},
		{1, config.LiveMinFPS},
		{12, 12},
		{60, config.LiveMaxFPS},
	}
	for _, tc := range cases {
		if got := config.ClampLiveFPS(tc.in); got != tc.want {
			t.Fatalf("ClampLiveFPS(%d) = %d, want %d", tc.in, got, tc.want)
		}
	}
}

func TestFrameAckUpdatesFPSWithoutInterruptingAudio(t *testing.T) {
	c := NewClient(credentials.StoredCredentials{Token: "ecd_v1.u1.d1.tok"}, "", &mockBackend{})
	audioStream := &controllableAudioStream{
		stoppedCh: make(chan struct{}),
		doneCh:    make(chan struct{}),
	}
	c.mu.Lock()
	c.mode = config.ModeUserView
	c.audioActive = true
	c.audioStream = audioStream
	c.video = &videoCtrlState{
		credit:    0,
		fps:       config.LiveDefaultFPS,
		ackWakeCh: make(chan struct{}, 1),
	}
	c.mu.Unlock()

	ctx := context.Background()
	c.handleServerMessage(ctx, nil, map[string]any{
		"type":   "frameAck",
		"window": 5,
		"fps":    20,
	})
	c.video.mu.Lock()
	gotCredit := c.video.credit
	gotFPS := c.video.fps
	c.video.mu.Unlock()
	if gotCredit != 5 || gotFPS != 20 {
		t.Fatalf("expected credit=5 fps=20, got credit=%d fps=%d", gotCredit, gotFPS)
	}

	c.handleServerMessage(ctx, nil, map[string]any{
		"type": "frameAck",
		"fps":  60,
	})
	c.video.mu.Lock()
	gotClampedFPS := c.video.fps
	c.video.mu.Unlock()
	if gotClampedFPS != config.LiveMaxFPS {
		t.Fatalf("expected fps clamped to %d, got %d", config.LiveMaxFPS, gotClampedFPS)
	}

	c.mu.Lock()
	stillAudioActive := c.audioActive
	stillSameStream := c.audioStream == audioStream
	c.mu.Unlock()
	if !stillAudioActive || !stillSameStream || audioStream.stopCalls.Load() != 0 {
		t.Fatalf("frameAck FPS update must not interrupt audio: active=%v same=%v stops=%d", stillAudioActive, stillSameStream, audioStream.stopCalls.Load())
	}
}

func TestReadyTriggersUpdateAvailableCallback(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{
			"type":                 "ready",
			"device_id":            "d1",
			"mode":                 config.ModeLocalOnly,
			"monitor_id":           1,
			"latest_agent_version": "9.99.0.1",
			"latest_agent_sha256":  strings.Repeat("a", 64),
		})
		var syncMsg map[string]any
		if err := conn.ReadJSON(&syncMsg); err != nil {
			serverErr <- err
			return
		}
		time.Sleep(150 * time.Millisecond)
	}))
	defer srv.Close()

	updCh := make(chan UpdateInfo, 2)
	creds := credentials.StoredCredentials{
		WSURL:      "ws" + strings.TrimPrefix(srv.URL, "http"),
		DeviceID:   "d1",
		DeviceName: "PC Update",
		Token:      "ecd_v1.u1.d1.tok",
	}
	client := NewClient(creds, "", &mockBackend{})
	client.SetOnUpdateAvailable(func(info UpdateInfo) {
		updCh <- info
	})

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case info := <-updCh:
		if info.Version != "9.99.0.1" || info.SHA256 != strings.Repeat("a", 64) {
			t.Fatalf("unexpected UpdateInfo: %+v", info)
		}
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-time.After(4 * time.Second):
		t.Fatalf("timeout waiting for onUpdateAvailable callback")
	}

	gotAvail := client.AvailableUpdate()
	if gotAvail.Version != "9.99.0.1" || gotAvail.SHA256 != strings.Repeat("a", 64) {
		t.Fatalf("AvailableUpdate mismatch: %+v", gotAvail)
	}
	gotCreds := client.Credentials()
	if gotCreds.Token != creds.Token || gotCreds.WSURL != creds.WSURL {
		t.Fatalf("Credentials mismatch: %+v", gotCreds)
	}

	<-doneServer
}

func TestStateSyncIncludesSource(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	readyForLocal := make(chan struct{})
	doneServer := make(chan struct{})

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}
		if initSync["source"] != "remote" {
			t.Errorf("expected initial state_sync source='remote', got %+v", initSync)
		}

		// set_mode serveur -> source="remote"
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserView})
		var remoteSync map[string]any
		if err := conn.ReadJSON(&remoteSync); err != nil {
			serverErr <- err
			return
		}
		if remoteSync["source"] != "remote" || remoteSync["mode"] != config.ModeUserView {
			t.Errorf("expected remote state_sync source='remote', got %+v", remoteSync)
		}
		close(readyForLocal)

		// SetLocalMode -> source="local"
		var localModeSync map[string]any
		if err := conn.ReadJSON(&localModeSync); err != nil {
			serverErr <- err
			return
		}
		if localModeSync["source"] != "local" || localModeSync["mode"] != config.ModeAgentView {
			t.Errorf("expected SetLocalMode state_sync source='local', got %+v", localModeSync)
		}

		// TriggerKillSwitch -> source="local", mode="local_only"
		var killSync map[string]any
		if err := conn.ReadJSON(&killSync); err != nil {
			serverErr <- err
			return
		}
		if killSync["source"] != "local" || killSync["mode"] != config.ModeLocalOnly {
			t.Errorf("expected TriggerKillSwitch state_sync source='local', got %+v", killSync)
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", &mockBackend{})

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-readyForLocal:
	case <-time.After(4 * time.Second):
		t.Fatalf("timeout waiting for remote state_sync")
	}

	client.SetLocalMode(config.ModeAgentView)
	client.TriggerKillSwitch()

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(4 * time.Second):
		t.Fatalf("timeout waiting for local state_sync assertions")
	}
}

type controllableAudioStream struct {
	stopCalls atomic.Int32
	stoppedCh chan struct{}
	stopOnce  sync.Once
	doneCh    chan struct{}
	err       error
}

func (s *controllableAudioStream) Stop() {
	s.stopCalls.Add(1)
	s.stopOnce.Do(func() {
		if s.stoppedCh != nil {
			close(s.stoppedCh)
		}
	})
}

func (s *controllableAudioStream) Done() <-chan struct{} {
	return s.doneCh
}

func (s *controllableAudioStream) Err() error {
	return s.err
}

func TestAudioStartAbortedOnLocalOnlyDuringSlowStart(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	audioStarted := make(chan struct{})
	releaseAudioStart := make(chan struct{})
	streamStopped := make(chan struct{})
	stream := &controllableAudioStream{
		stoppedCh: streamStopped,
		doneCh:    make(chan struct{}),
	}

	backend := &mockBackend{
		startLiveAudio: func(_ context.Context, _ func([]byte)) (AudioStream, error) {
			close(audioStarted)
			<-releaseAudioStart
			return stream, nil
		},
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		// Passe en user_view pour autoriser audio_start.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserView})
		var syncUV map[string]any
		if err := conn.ReadJSON(&syncUV); err != nil || syncUV["mode"] != config.ModeUserView {
			serverErr <- errors.New("expected user_view state_sync")
			return
		}

		// Démarre audio_start lent, attend qu'il entre dans StartLiveAudio puis bascule en local_only.
		_ = conn.WriteJSON(map[string]any{"type": "audio_start"})
		select {
		case <-audioStarted:
		case <-time.After(3 * time.Second):
			serverErr <- errors.New("timeout waiting for slow StartLiveAudio")
			return
		}

		// Pendant que StartLiveAudio est bloqué, ReadMessage() doit rester réactif et traiter set_mode local_only immédiatement.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeLocalOnly})
		_ = conn.SetReadDeadline(time.Now().Add(1 * time.Second))
		var syncLocal map[string]any
		if err := conn.ReadJSON(&syncLocal); err != nil {
			serverErr <- err
			return
		}
		_ = conn.SetReadDeadline(time.Time{})
		if syncLocal["mode"] != config.ModeLocalOnly || syncLocal["audio_active"] != false {
			t.Errorf("expected immediate local_only sync with audio_active=false, got %+v", syncLocal)
		}

		// Débloque StartLiveAudio : le flux doit être stoppé immédiatement et aucun audio_active=true ne doit être émis.
		close(releaseAudioStart)
		select {
		case <-streamStopped:
		case <-time.After(3 * time.Second):
			serverErr <- errors.New("expected stream.Stop() called immediately after slow StartLiveAudio")
			return
		}

		_ = conn.SetReadDeadline(time.Now().Add(200 * time.Millisecond))
		var unexpected map[string]any
		if err := conn.ReadJSON(&unexpected); err == nil {
			t.Errorf("unexpected state_sync after aborted slow audio_start: %+v", unexpected)
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for slow audio_start abort test")
	}

	if client.Status().AudioActive {
		t.Fatalf("expected AudioActive == false after local_only abort")
	}
	if stream.stopCalls.Load() < 1 {
		t.Fatalf("expected stream.Stop() called at least once, got %d", stream.stopCalls.Load())
	}
}

func TestAudioStreamPrematureDoneAndStartErrorEmitStateSync(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	prematureDone := make(chan struct{})
	stream := &controllableAudioStream{
		doneCh: prematureDone,
		err:    errors.New("wasapi device lost"),
	}
	var attempt atomic.Int32

	backend := &mockBackend{
		startLiveAudio: func(_ context.Context, _ func([]byte)) (AudioStream, error) {
			if attempt.Add(1) == 1 {
				return stream, nil
			}
			return nil, errors.New("ffmpeg unavailable")
		},
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserView})
		var syncUV map[string]any
		if err := conn.ReadJSON(&syncUV); err != nil {
			serverErr <- err
			return
		}

		// 1. Démarrage réussi -> audio_active=true sans audio_error.
		_ = conn.WriteJSON(map[string]any{"type": "audio_start"})
		var syncOn map[string]any
		if err := conn.ReadJSON(&syncOn); err != nil {
			serverErr <- err
			return
		}
		if syncOn["audio_active"] != true {
			t.Errorf("expected audio_active=true, got %+v", syncOn)
		}
		if _, hasErr := syncOn["audio_error"]; hasErr {
			t.Errorf("expected no audio_error on start, got %+v", syncOn)
		}

		// 2. Terminaison prématurée via Done() -> state_sync audio_active=false + audio_error.
		close(prematureDone)
		var syncEnded map[string]any
		if err := conn.ReadJSON(&syncEnded); err != nil {
			serverErr <- err
			return
		}
		if syncEnded["audio_active"] != false || syncEnded["audio_error"] != "wasapi device lost" {
			t.Errorf("expected audio_active=false and audio_error='wasapi device lost', got %+v", syncEnded)
		}

		// 3. Deuxième audio_start en échec -> state_sync audio_active=false + audio_error='ffmpeg unavailable'.
		_ = conn.WriteJSON(map[string]any{"type": "audio_start"})
		var syncStartErr map[string]any
		if err := conn.ReadJSON(&syncStartErr); err != nil {
			serverErr <- err
			return
		}
		if syncStartErr["audio_active"] != false || syncStartErr["audio_error"] != "ffmpeg unavailable" {
			t.Errorf("expected audio_active=false and audio_error='ffmpeg unavailable', got %+v", syncStartErr)
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for premature Done test")
	}

	if client.Status().AudioActive {
		t.Fatalf("expected AudioActive == false after premature stream end")
	}
}

func TestProtocolClientUIPIBlockedRPC(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	backend := &mockBackend{
		inputErr: input.ErrUIPIBlocked,
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeAgentControl})
		var syncAC map[string]any
		if err := conn.ReadJSON(&syncAC); err != nil {
			serverErr <- err
			return
		}
		if syncAC["mode"] != config.ModeAgentControl {
			t.Errorf("expected agent_control sync, got %+v", syncAC)
		}

		actions := []struct {
			reqID  string
			action string
			params map[string]any
		}{
			{"uipi-click", "click", map[string]any{"x": 100, "y": 100}},
			{"uipi-move", "move", map[string]any{"x": 200, "y": 200}},
			{"uipi-drag", "drag", map[string]any{"x1": 10, "y1": 10, "x2": 50, "y2": 50}},
			{"uipi-scroll", "scroll", map[string]any{"x": 100, "y": 100, "dy": 1}},
			{"uipi-type", "type_text", map[string]any{"text": "abc"}},
			{"uipi-key", "press_key", map[string]any{"combo": "Enter"}},
		}

		for _, tc := range actions {
			_ = conn.WriteJSON(map[string]any{
				"type":   "rpc_req",
				"req_id": tc.reqID,
				"action": tc.action,
				"params": tc.params,
			})
			var res map[string]any
			if err := conn.ReadJSON(&res); err != nil {
				serverErr <- err
				return
			}
			if res["req_id"] != tc.reqID {
				t.Errorf("%s: req_id mismatch: got %v", tc.action, res["req_id"])
			}
			if res["ok"] != false {
				t.Errorf("%s: expected ok=false, got %+v", tc.action, res)
			}
			if res["error_code"] != "desktop_uipi_blocked" {
				t.Errorf("%s: expected error_code=desktop_uipi_blocked, got %+v", tc.action, res)
			}
			status, okStatus := res["http_status"].(float64)
			if !okStatus || int(status) != 403 {
				t.Errorf("%s: expected http_status=403, got %+v", tc.action, res)
			}
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for UIPI RPC test")
	}
}

func TestSessionLockedRejectsMotorRPC(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	backend := &mockBackend{}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeAgentControl})
		var syncAC map[string]any
		if err := conn.ReadJSON(&syncAC); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "lock-click",
			"action": "click",
			"params": map[string]any{"x": 100, "y": 100},
		})
		var clickRes map[string]any
		if err := conn.ReadJSON(&clickRes); err != nil {
			serverErr <- err
			return
		}
		if clickRes["ok"] != false || clickRes["error_code"] != "desktop_session_locked" {
			t.Errorf("expected desktop_session_locked error, got %+v", clickRes)
		}

		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "lock-wait",
			"action": "wait",
			"params": map[string]any{"ms": 1},
		})
		var waitRes map[string]any
		if err := conn.ReadJSON(&waitRes); err != nil {
			serverErr <- err
			return
		}
		if waitRes["ok"] != true {
			t.Errorf("expected wait ok=true while session locked, got %+v", waitRes)
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)
	client.lockProbe = func() bool { return true }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for TestSessionLockedRejectsMotorRPC")
	}
}

func TestStateSyncIncludesSessionLocked(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	backend := &mockBackend{}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}
		if locked, ok := initSync["session_locked"].(bool); !ok || !locked {
			t.Errorf("expected initial state_sync session_locked == true, got %+v", initSync)
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)
	client.lockProbe = func() bool { return true }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for TestStateSyncIncludesSessionLocked")
	}
}

func TestModeTransitionForcesKeyframe(t *testing.T) {
	backend := &mockBackend{}
	vs := &videoCtrlState{ackWakeCh: make(chan struct{}, 1)}
	client := &Client{
		backend: backend,
		mode:    config.ModeLocalOnly,
		video:   vs,
	}

	prev := client.applyModeTransition(config.ModeUserView, "remote")
	if prev != config.ModeLocalOnly {
		t.Fatalf("expected prevMode %s, got %s", config.ModeLocalOnly, prev)
	}
	vs.mu.Lock()
	forced := vs.forceKey
	vs.mu.Unlock()
	if !forced {
		t.Fatalf("expected video.forceKey == true after transition to %s", config.ModeUserView)
	}
}

func TestPressKeyRepeat(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	backend := &mockBackend{}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeAgentControl})
		var syncAC map[string]any
		if err := conn.ReadJSON(&syncAC); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "pk-3",
			"action": "press_key",
			"params": map[string]any{"combo": "Tab", "repeat": 3},
		})
		var res3 map[string]any
		if err := conn.ReadJSON(&res3); err != nil {
			serverErr <- err
			return
		}
		if res3["ok"] != true {
			t.Errorf("expected ok=true for repeat=3, got %+v", res3)
		}
		backend.mu.Lock()
		c3 := backend.pressKeyCount
		backend.mu.Unlock()
		if c3 != 3 {
			t.Errorf("expected 3 PressKey calls, got %d", c3)
		}

		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "pk-999",
			"action": "press_key",
			"params": map[string]any{"combo": "Tab", "repeat": 999},
		})
		var res999 map[string]any
		if err := conn.ReadJSON(&res999); err != nil {
			serverErr <- err
			return
		}
		if res999["ok"] != true {
			t.Errorf("expected ok=true for repeat=999, got %+v", res999)
		}
		result999, _ := res999["result"].(map[string]any)
		if rep, ok := result999["repeat"].(float64); !ok || int(rep) != 50 {
			t.Errorf("expected clamped repeat=50 in reply, got %+v", res999)
		}
		backend.mu.Lock()
		cTotal := backend.pressKeyCount
		backend.mu.Unlock()
		if cTotal != 53 {
			t.Errorf("expected 53 total PressKey calls (3+50), got %d", cTotal)
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)
	client.lockProbe = func() bool { return false }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for TestPressKeyRepeat")
	}
}

type mockDDASession struct {
	doneCh    chan struct{}
	hasOutput atomic.Bool
	closeOnce sync.Once
	onFrame   func(packet []byte, isKey bool)
}

func newMockDDASession(onFrame func(packet []byte, isKey bool)) *mockDDASession {
	return &mockDDASession{
		doneCh:  make(chan struct{}),
		onFrame: onFrame,
	}
}

func (s *mockDDASession) Done() <-chan struct{} { return s.doneCh }
func (s *mockDDASession) HasOutput() bool        { return s.hasOutput.Load() }
func (s *mockDDASession) Close() {
	s.closeOnce.Do(func() { close(s.doneCh) })
}

type mockDDABackend struct {
	*mockBackend
	encoders      []string
	fallbackJPEG  bool
	onStart       func(call int, sess *mockDDASession)
	ddaMu         sync.Mutex
	ddaStartCalls int
	ddaSessions   []*mockDDASession
}

func (b *mockDDABackend) DetectEncoders() []string {
	if len(b.encoders) > 0 {
		return append([]string(nil), b.encoders...)
	}
	return []string{"h264_nvenc", "jpeg"}
}

func (b *mockDDABackend) NewVideoStreamer(encoders []string, preferH264 bool, onH264 func(packet []byte, isKey bool)) VideoStreamer {
	if b.fallbackJPEG {
		return video.NewStreamEncoder([]string{"jpeg"}, false, onH264)
	}
	return b.mockBackend.NewVideoStreamer(encoders, preferH264, onH264)
}

func (b *mockDDABackend) ResolveDXGIOutputIndex(_ capture.MonitorInfo) (int, bool) {
	return 0, true
}

func (b *mockDDABackend) StartDDAGrab(_, _, _ int, _ string, _ int, onFrame func(packet []byte, isKey bool)) (ddaGrabSession, error) {
	sess := newMockDDASession(onFrame)
	b.ddaMu.Lock()
	b.ddaStartCalls++
	call := b.ddaStartCalls
	b.ddaSessions = append(b.ddaSessions, sess)
	b.ddaMu.Unlock()
	if b.onStart != nil {
		b.onStart(call, sess)
	}
	return sess, nil
}

func TestDDAGrabFallbackToP1WhenNoOutput(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	backend := &mockDDABackend{
		mockBackend:  &mockBackend{},
		encoders:     []string{"h264_nvenc", "jpeg"},
		fallbackJPEG: true,
		onStart: func(_ int, sess *mockDDASession) {
			sess.hasOutput.Store(false)
			sess.Close()
		},
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserView})
		var syncView map[string]any
		if err := conn.ReadJSON(&syncView); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "stream_start", "h264": true, "fps": 10})

		seenDDA := false
		seenJPEG := false
		seenBinary := false
		deadline := time.Now().Add(4 * time.Second)
		for time.Now().Before(deadline) && (!seenDDA || !seenJPEG || !seenBinary) {
			_ = conn.SetReadDeadline(deadline)
			mt, data, err := conn.ReadMessage()
			if err != nil {
				serverErr <- err
				return
			}
			if mt == websocket.BinaryMessage && len(data) > 0 {
				if seenJPEG {
					seenBinary = true
				}
				continue
			}
			var msg map[string]any
			if err := json.Unmarshal(data, &msg); err != nil {
				continue
			}
			if msg["type"] == "state_sync" {
				if enc, _ := msg["active_encoder"].(string); enc == "h264_nvenc+dda" {
					seenDDA = true
				} else if enc == "jpeg" && seenDDA {
					seenJPEG = true
				}
			}
		}
		if !seenDDA || !seenJPEG || !seenBinary {
			t.Errorf("expected fallback sequence dda=%v -> jpeg=%v -> binary=%v", seenDDA, seenJPEG, seenBinary)
		}
		_ = conn.WriteJSON(map[string]any{"type": "stream_stop"})
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)
	client.lockProbe = func() bool { return false }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for TestDDAGrabFallbackToP1WhenNoOutput")
	}

	_, _, _, _, capCalls, _ := backend.stats()
	if capCalls == 0 {
		t.Fatalf("expected CaptureMonitor to be called on P1 fallback")
	}
}

func TestDDAGrabDropDeltaOnZeroCreditAndKeyframeRecovery(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})
	startedCh := make(chan *mockDDASession, 4)

	backend := &mockDDABackend{
		mockBackend:  &mockBackend{},
		encoders:     []string{"h264_nvenc", "jpeg"},
		fallbackJPEG: true,
		onStart: func(_ int, sess *mockDDASession) {
			sess.hasOutput.Store(true)
			startedCh <- sess
		},
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserView})
		var syncView map[string]any
		if err := conn.ReadJSON(&syncView); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "stream_start", "h264": true, "fps": 10})

		var sess1 *mockDDASession
		select {
		case sess1 = <-startedCh:
		case <-time.After(3 * time.Second):
			t.Errorf("timeout waiting for first StartDDAGrab")
			return
		}

		// Attendre le state_sync h264_nvenc+dda
		for {
			var syncMsg map[string]any
			if err := conn.ReadJSON(&syncMsg); err != nil {
				serverErr <- err
				return
			}
			if syncMsg["type"] == "state_sync" && syncMsg["active_encoder"] == "h264_nvenc+dda" {
				break
			}
		}

		// Épuiser exactement la fenêtre de crédit (LiveMaxWindow trames)
		for i := 0; i < config.LiveMaxWindow; i++ {
			sess1.onFrame([]byte{config.ChanVideo, byte(i + 1)}, i == 0)
			mt, data, err := conn.ReadMessage()
			if err != nil || mt != websocket.BinaryMessage || len(data) != 2 {
				t.Errorf("expected binary frame %d, got mt=%d len=%d err=%v", i, mt, len(data), err)
				return
			}
		}

		// Crédit à 0 : la delta-frame doit être droppée sans bloquer
		doneDrop := make(chan struct{})
		go func() {
			sess1.onFrame([]byte{config.ChanVideo, 0xAA}, false)
			close(doneDrop)
		}()
		select {
		case <-doneDrop:
		case <-time.After(200 * time.Millisecond):
			t.Errorf("onFrame blocked on zero-credit delta drop")
			return
		}

		// Envoyer frameAck rétablissant le crédit -> doit déclencher relance keyframe (2ème StartDDAGrab)
		_ = conn.WriteJSON(map[string]any{"type": "frameAck", "window": 4})

		var sess2 *mockDDASession
		select {
		case sess2 = <-startedCh:
		case <-time.After(3 * time.Second):
			t.Errorf("timeout waiting for keyframe recovery StartDDAGrab")
			return
		}

		sess2.onFrame([]byte{config.ChanVideo, 0xBB}, true)
		gotKey := false
		deadline := time.Now().Add(3 * time.Second)
		for time.Now().Before(deadline) {
			_ = conn.SetReadDeadline(deadline)
			mt, data, err := conn.ReadMessage()
			if err != nil {
				serverErr <- err
				return
			}
			if mt == websocket.BinaryMessage && bytes.Equal(data, []byte{config.ChanVideo, 0xBB}) {
				gotKey = true
				break
			}
		}
		if !gotKey {
			t.Errorf("expected recovery keyframe after frameAck")
		}
		_ = conn.WriteJSON(map[string]any{"type": "stream_stop"})
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)
	client.lockProbe = func() bool { return false }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for TestDDAGrabDropDeltaOnZeroCreditAndKeyframeRecovery")
	}

	backend.ddaMu.Lock()
	calls := backend.ddaStartCalls
	backend.ddaMu.Unlock()
	if calls < 2 {
		t.Fatalf("expected >= 2 StartDDAGrab calls after zero-credit recovery, got %d", calls)
	}
}

func TestRemoteConsoleModeBlocksStreamInputAndRPC(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	audioStream := &controllableAudioStream{
		stoppedCh: make(chan struct{}),
		doneCh:    make(chan struct{}),
	}
	backend := &mockBackend{
		startLiveAudio: func(_ context.Context, _ func([]byte)) (AudioStream, error) {
			return audioStream, nil
		},
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}
		if initSync["clipboard_enabled"] != false {
			t.Errorf("expected initial clipboard_enabled=false, got %+v", initSync)
		}

		// Démarrer user_view + audio_start puis basculer vers remote_console.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserView})
		var syncUV map[string]any
		if err := conn.ReadJSON(&syncUV); err != nil || syncUV["mode"] != config.ModeUserView {
			serverErr <- errors.New("expected user_view sync")
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "audio_start"})
		var syncAudioOn map[string]any
		if err := conn.ReadJSON(&syncAudioOn); err != nil || syncAudioOn["audio_active"] != true {
			serverErr <- errors.New("expected audio_active=true in user_view")
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeRemoteConsole})
		var syncRC map[string]any
		if err := conn.ReadJSON(&syncRC); err != nil {
			serverErr <- err
			return
		}
		if syncRC["mode"] != config.ModeRemoteConsole || syncRC["audio_active"] != false || syncRC["active_encoder"] != "" {
			t.Errorf("expected remote_console to stop audio/video, got %+v", syncRC)
		}

		// En remote_console : stream_start, audio_start, input ignorés ; RPC -> 423 desktop_remote_console.
		_ = conn.WriteJSON(map[string]any{"type": "stream_start", "h264": false})
		_ = conn.WriteJSON(map[string]any{"type": "audio_start"})
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"type": "mouse", "x": 100, "y": 100}})
		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "rc-shot", "action": "screenshot", "params": map[string]any{}})

		var rShot map[string]any
		if err := conn.ReadJSON(&rShot); err != nil {
			serverErr <- err
			return
		}
		if rShot["ok"] != false || rShot["error_code"] != "desktop_remote_console" || int(rShot["http_status"].(float64)) != 423 {
			t.Errorf("expected 423 desktop_remote_console, got %+v", rShot)
		}

		_, uiIn, _, liveAud, capCalls, _ := backend.stats()
		if uiIn != 0 || liveAud != 1 || capCalls != 0 {
			t.Errorf("remote_console allowed unexpected side-effects: uiIn=%d liveAud=%d capCalls=%d", uiIn, liveAud, capCalls)
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)
	client.lockProbe = func() bool { return false }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(5 * time.Second):
		t.Fatalf("timeout waiting for TestRemoteConsoleModeBlocksStreamInputAndRPC")
	}

	if audioStream.stopCalls.Load() < 1 {
		t.Fatalf("expected audioStream.Stop() called on transition to remote_console")
	}
}

func TestClipboardPermissionsReadWriteSyncAndReset(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})
	reachedRemoteConsole := make(chan struct{})
	reachedUserControl := make(chan struct{})

	backend := &mockBackend{}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		// 1. En agent_control avec clipboard_enabled=false -> 423 desktop_clipboard_disabled.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeAgentControl})
		var syncAC map[string]any
		if err := conn.ReadJSON(&syncAC); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "cb-w-off", "action": "clipboard_write", "params": map[string]any{"text": "abc"}})
		var resWOff map[string]any
		if err := conn.ReadJSON(&resWOff); err != nil {
			serverErr <- err
			return
		}
		if resWOff["ok"] != false || resWOff["error_code"] != "desktop_clipboard_disabled" || int(resWOff["http_status"].(float64)) != 423 {
			t.Errorf("expected 423 desktop_clipboard_disabled for clipboard_write, got %+v", resWOff)
		}

		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "cb-r-off", "action": "clipboard_read", "params": map[string]any{}})
		var resROff map[string]any
		if err := conn.ReadJSON(&resROff); err != nil {
			serverErr <- err
			return
		}
		if resROff["ok"] != false || resROff["error_code"] != "desktop_clipboard_disabled" || int(resROff["http_status"].(float64)) != 423 {
			t.Errorf("expected 423 desktop_clipboard_disabled for clipboard_read, got %+v", resROff)
		}

		// 2. En user_control avec clipboard_enabled=false, paste est ignoré.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserControl})
		var syncUC map[string]any
		if err := conn.ReadJSON(&syncUC); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"type": "paste", "text": "blocked"}})

		// 3. Activer clipboard via set_clipboard -> state_sync clipboard_enabled=true.
		_ = conn.WriteJSON(map[string]any{"type": "set_clipboard", "enabled": true})
		var syncCBOn map[string]any
		if err := conn.ReadJSON(&syncCBOn); err != nil {
			serverErr <- err
			return
		}
		if syncCBOn["clipboard_enabled"] != true {
			t.Errorf("expected clipboard_enabled=true in state_sync, got %+v", syncCBOn)
		}
		_, uiInBeforePaste, _, _, _, _ := backend.stats()
		if uiInBeforePaste != 0 {
			t.Errorf("expected blocked paste not to reach HandleUIInput, got uiIn=%d", uiInBeforePaste)
		}

		// 4. Anti-écho : paste "from-browser" puis Ctrl+C avec même texte ne doit PAS émettre clipboard_sync.
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"type": "paste", "text": "from-browser"}})
		backend.mu.Lock()
		backend.clipboardText = "from-browser"
		backend.mu.Unlock()
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"type": "key", "code": "KeyC", "key": "c", "down": true, "ctrl": true}})
		time.Sleep(120 * time.Millisecond)

		// 5. Nouveau texte copié via Ctrl+C -> clipboard_sync émis (et aucun message from-browser avant lui).
		backend.mu.Lock()
		backend.clipboardText = "copied-on-pc"
		backend.mu.Unlock()
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"type": "key", "code": "KeyC", "key": "c", "down": true, "ctrl": true}})

		var syncCopy map[string]any
		if err := conn.ReadJSON(&syncCopy); err != nil {
			serverErr <- err
			return
		}
		if syncCopy["type"] != "clipboard_sync" || syncCopy["text"] != "copied-on-pc" {
			t.Errorf("expected clipboard_sync copied-on-pc, got %+v", syncCopy)
		}

		// 6. Couper via Ctrl+X -> clipboard_sync émis.
		backend.mu.Lock()
		backend.clipboardText = "cut-on-pc"
		backend.mu.Unlock()
		_ = conn.WriteJSON(map[string]any{"type": "input", "payload": map[string]any{"type": "key", "code": "KeyX", "key": "x", "down": true, "ctrl": true}})

		var syncCut map[string]any
		if err := conn.ReadJSON(&syncCut); err != nil {
			serverErr <- err
			return
		}
		if syncCut["type"] != "clipboard_sync" || syncCut["text"] != "cut-on-pc" {
			t.Errorf("expected clipboard_sync cut-on-pc, got %+v", syncCut)
		}

		// 7. En agent_control avec clipboard_enabled=true -> clipboard_write & clipboard_read OK.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeAgentControl})
		var syncAC2 map[string]any
		if err := conn.ReadJSON(&syncAC2); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "cb-w-on", "action": "clipboard_write", "params": map[string]any{"text": "hello-rpc"}})
		var resWOn map[string]any
		if err := conn.ReadJSON(&resWOn); err != nil {
			serverErr <- err
			return
		}
		if resWOn["ok"] != true {
			t.Errorf("expected clipboard_write ok, got %+v", resWOn)
		}

		_ = conn.WriteJSON(map[string]any{"type": "rpc_req", "req_id": "cb-r-on", "action": "clipboard_read", "params": map[string]any{}})
		var resROn map[string]any
		if err := conn.ReadJSON(&resROn); err != nil {
			serverErr <- err
			return
		}
		resBody, _ := resROn["result"].(map[string]any)
		if resROn["ok"] != true || resBody["action"] != "clipboard_read" || resBody["text"] != "hello-rpc" || int(resBody["length"].(float64)) != len("hello-rpc") {
			t.Errorf("expected clipboard_read hello-rpc, got %+v", resROn)
		}

		// 8. Passage en remote_console depuis agent_control (clipboard_enabled=true) -> clipboard_enabled réinitialisé à false.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeRemoteConsole})
		var syncRC map[string]any
		if err := conn.ReadJSON(&syncRC); err != nil {
			serverErr <- err
			return
		}
		if syncRC["mode"] != config.ModeRemoteConsole || syncRC["clipboard_enabled"] != false {
			t.Errorf("expected remote_console to reset clipboard_enabled=false, got %+v", syncRC)
		}

		// 9. En remote_console, set_clipboard enabled=true est forcé à false.
		_ = conn.WriteJSON(map[string]any{"type": "set_clipboard", "enabled": true})
		var syncCBRC map[string]any
		if err := conn.ReadJSON(&syncCBRC); err != nil {
			serverErr <- err
			return
		}
		if syncCBRC["mode"] != config.ModeRemoteConsole || syncCBRC["clipboard_enabled"] != false {
			t.Errorf("expected remote_console set_clipboard(true) to stay clipboard_enabled=false, got %+v", syncCBRC)
		}

		// 10. SetLocalClipboardEnabled(true) en remote_console reste false et émet state_sync local.
		close(reachedRemoteConsole)
		var syncLocalRC map[string]any
		if err := conn.ReadJSON(&syncLocalRC); err != nil {
			serverErr <- err
			return
		}
		if syncLocalRC["source"] != "local" || syncLocalRC["mode"] != config.ModeRemoteConsole || syncLocalRC["clipboard_enabled"] != false {
			t.Errorf("expected local state_sync clipboard_enabled=false in remote_console, got %+v", syncLocalRC)
		}

		// 11. Passage en user_control puis SetLocalClipboardEnabled(true) -> source="local", clipboard_enabled=true.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserControl})
		var syncUC2 map[string]any
		if err := conn.ReadJSON(&syncUC2); err != nil {
			serverErr <- err
			return
		}
		if syncUC2["mode"] != config.ModeUserControl {
			t.Errorf("expected user_control sync, got %+v", syncUC2)
		}
		close(reachedUserControl)
		var syncLocalUC map[string]any
		if err := conn.ReadJSON(&syncLocalUC); err != nil {
			serverErr <- err
			return
		}
		if syncLocalUC["source"] != "local" || syncLocalUC["mode"] != config.ModeUserControl || syncLocalUC["clipboard_enabled"] != true {
			t.Errorf("expected local state_sync clipboard_enabled=true in user_control, got %+v", syncLocalUC)
		}

		// 12. Retour en local_only -> clipboard_enabled réinitialisé à false.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeLocalOnly})
		var syncReset map[string]any
		if err := conn.ReadJSON(&syncReset); err != nil {
			serverErr <- err
			return
		}
		if syncReset["mode"] != config.ModeLocalOnly || syncReset["clipboard_enabled"] != false {
			t.Errorf("expected local_only to reset clipboard_enabled=false, got %+v", syncReset)
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)
	client.lockProbe = func() bool { return false }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-reachedRemoteConsole:
	case <-time.After(6 * time.Second):
		t.Fatalf("timeout waiting for remote_console phase")
	}

	client.SetLocalClipboardEnabled(true)
	if client.Status().ClipboardEnabled {
		t.Fatalf("expected Status().ClipboardEnabled == false after SetLocalClipboardEnabled(true) in remote_console")
	}

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-reachedUserControl:
	case <-time.After(6 * time.Second):
		t.Fatalf("timeout waiting for user_control phase")
	}

	client.SetLocalClipboardEnabled(true)
	if !client.Status().ClipboardEnabled {
		t.Fatalf("expected Status().ClipboardEnabled == true after SetLocalClipboardEnabled(true) in user_control")
	}

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(6 * time.Second):
		t.Fatalf("timeout waiting for TestClipboardPermissionsReadWriteSyncAndReset")
	}

	if client.Status().ClipboardEnabled {
		t.Fatalf("expected Status().ClipboardEnabled == false after local_only")
	}
}

func TestTerminalRPCBinaryBidirectionalResizeCloseAndModeTransitions(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	backend := &mockBackend{termEcho: true}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		// 1. En local_only : term_open et term_close refusés (423 desktop_local_only).
		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "t-open-local",
			"action": "term_open",
			"params": map[string]any{"session_id": "term-1", "cols": 100, "rows": 30},
		})
		var resLocal map[string]any
		if err := conn.ReadJSON(&resLocal); err != nil {
			serverErr <- err
			return
		}
		if resLocal["ok"] != false || resLocal["error_code"] != "desktop_local_only" || int(resLocal["http_status"].(float64)) != 423 {
			t.Errorf("expected 423 desktop_local_only for term_open, got %+v", resLocal)
		}

		// 2. Passage en remote_console : term_open accepté !
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeRemoteConsole})
		var syncRC map[string]any
		if err := conn.ReadJSON(&syncRC); err != nil {
			serverErr <- err
			return
		}
		if syncRC["mode"] != config.ModeRemoteConsole {
			t.Errorf("expected remote_console sync, got %+v", syncRC)
		}

		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "t-open-rc",
			"action": "term_open",
			"params": map[string]any{"session_id": "term-1", "cols": 110, "rows": 35},
		})
		var resOpen map[string]any
		if err := conn.ReadJSON(&resOpen); err != nil {
			serverErr <- err
			return
		}
		resBody, _ := resOpen["result"].(map[string]any)
		if resOpen["ok"] != true || resBody["session_id"] != "term-1" || int(resBody["cols"].(float64)) != 110 || int(resBody["rows"].(float64)) != 35 {
			t.Errorf("expected term_open ok in remote_console, got %+v", resOpen)
		}

		// 3. Flux binaire 0x04 bidirectionnel : client -> agent (WriteTerminal) -> client (PackTerminalFrame).
		inFrame, err := terminal.PackTerminalFrame("term-1", []byte("dir\r\n"))
		if err != nil {
			serverErr <- err
			return
		}
		if err := conn.WriteMessage(websocket.BinaryMessage, inFrame); err != nil {
			serverErr <- err
			return
		}

		mt, outFrame, err := conn.ReadMessage()
		if err != nil {
			serverErr <- err
			return
		}
		if mt != websocket.BinaryMessage {
			t.Errorf("expected binary terminal output frame, got type %d", mt)
		}
		gotSID, gotOut, ok := terminal.UnpackTerminalFrame(outFrame)
		if !ok || gotSID != "term-1" || string(gotOut) != "ECHO:dir\r\n" {
			t.Errorf("unexpected terminal output frame: ok=%v sid=%q out=%q", ok, gotSID, gotOut)
		}

		// 4. term_resize -> ResizeTerminal.
		_ = conn.WriteJSON(map[string]any{"type": "term_resize", "session_id": "term-1", "cols": 140, "rows": 45})
		deadline := time.Now().Add(2 * time.Second)
		resized := false
		for time.Now().Before(deadline) {
			backend.mu.Lock()
			rs := backend.termResizes["term-1"]
			if len(rs) > 0 && rs[0] == [2]int{140, 45} {
				resized = true
			}
			backend.mu.Unlock()
			if resized {
				break
			}
			time.Sleep(10 * time.Millisecond)
		}
		if !resized {
			t.Errorf("expected ResizeTerminal(term-1, 140, 45)")
		}

		// 5. Transition vers user_view ne ferme PAS les terminaux.
		backend.mu.Lock()
		closeAllBeforeUV := backend.termCloseAll
		backend.mu.Unlock()
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeUserView})
		var syncUV map[string]any
		if err := conn.ReadJSON(&syncUV); err != nil {
			serverErr <- err
			return
		}
		backend.mu.Lock()
		closeAllAfterUV := backend.termCloseAll
		_, stillOpen := backend.termSessions["term-1"]
		backend.mu.Unlock()
		if closeAllAfterUV != closeAllBeforeUV || !stillOpen {
			t.Errorf("expected terminal to remain active in user_view (before=%d after=%d open=%v)", closeAllBeforeUV, closeAllAfterUV, stillOpen)
		}

		// 6. term_close serveur -> CloseTerminal + term_exit JSON.
		_ = conn.WriteJSON(map[string]any{"type": "term_close", "session_id": "term-1"})
		var exitMsg map[string]any
		if err := conn.ReadJSON(&exitMsg); err != nil {
			serverErr <- err
			return
		}
		if exitMsg["type"] != "term_exit" || exitMsg["session_id"] != "term-1" || exitMsg["reason"] != "closed" {
			t.Errorf("expected term_exit on term_close, got %+v", exitMsg)
		}

		// 7. Rouvrir term-2 via RPC puis basculer vers local_only -> CloseAllTerminals + term_exit.
		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "t-open-2",
			"action": "term_open",
			"params": map[string]any{"session_id": "term-2"},
		})
		var resOpen2 map[string]any
		if err := conn.ReadJSON(&resOpen2); err != nil || resOpen2["ok"] != true {
			t.Errorf("expected term-2 open ok, got %+v (err=%v)", resOpen2, err)
		}

		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeLocalOnly})
		seenLocalSync := false
		seenTerm2Exit := false
		for !seenLocalSync || !seenTerm2Exit {
			var m map[string]any
			if err := conn.ReadJSON(&m); err != nil {
				serverErr <- err
				return
			}
			switch m["type"] {
			case "state_sync":
				if m["mode"] == config.ModeLocalOnly {
					seenLocalSync = true
				}
			case "term_exit":
				if m["session_id"] == "term-2" {
					seenTerm2Exit = true
				}
			}
		}

		// 8. Ouvrir term-3 puis RPC term_close en remote_console -> ok: true, closed: true + term_exit.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeRemoteConsole})
		var syncRC2 map[string]any
		if err := conn.ReadJSON(&syncRC2); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "t-open-3",
			"action": "term_open",
			"params": map[string]any{"session_id": "term-3"},
		})
		var resOpen3 map[string]any
		if err := conn.ReadJSON(&resOpen3); err != nil || resOpen3["ok"] != true {
			t.Errorf("expected term-3 open ok, got %+v (err=%v)", resOpen3, err)
		}
		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "t-close-rpc",
			"action": "term_close",
			"params": map[string]any{"session_id": "term-3"},
		})
		seenCloseRes := false
		seenCloseExit := false
		for !seenCloseRes || !seenCloseExit {
			var m map[string]any
			if err := conn.ReadJSON(&m); err != nil {
				serverErr <- err
				return
			}
			switch m["type"] {
			case "rpc_res":
				closeBody, _ := m["result"].(map[string]any)
				if m["req_id"] != "t-close-rpc" || m["ok"] != true || closeBody["session_id"] != "term-3" || closeBody["closed"] != true {
					t.Errorf("expected term_close rpc ok, got %+v", m)
				}
				seenCloseRes = true
			case "term_exit":
				if m["session_id"] != "term-3" || m["reason"] != "closed" {
					t.Errorf("expected term_exit for term-3, got %+v", m)
				}
				seenCloseExit = true
			}
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)
	client.lockProbe = func() bool { return false }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(6 * time.Second):
		t.Fatalf("timeout waiting for TestTerminalRPCBinaryBidirectionalResizeCloseAndModeTransitions")
	}

	// Vérifier que CloseAllTerminals() est aussi appelé à la sortie de runOnce.
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		backend.mu.Lock()
		ca := backend.termCloseAll
		backend.mu.Unlock()
		if ca >= 2 {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	backend.mu.Lock()
	ca := backend.termCloseAll
	backend.mu.Unlock()
	t.Fatalf("expected CloseAllTerminals() called on local_only and runOnce exit (>=2), got %d", ca)
}

func TestTerminalSessionLockedRejectsAndClosesTerminals(t *testing.T) {
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	serverErr := make(chan error, 1)
	doneServer := make(chan struct{})

	var lockedFlag atomic.Bool
	backend := &mockBackend{}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			serverErr <- err
			return
		}
		defer conn.Close()
		defer close(doneServer)

		var hello map[string]any
		if err := conn.ReadJSON(&hello); err != nil {
			serverErr <- err
			return
		}
		_ = conn.WriteJSON(map[string]any{"type": "ready", "device_id": "d1", "mode": config.ModeLocalOnly, "monitor_id": 1})

		var initSync map[string]any
		if err := conn.ReadJSON(&initSync); err != nil {
			serverErr <- err
			return
		}

		// Passer en remote_console et ouvrir term-lock.
		_ = conn.WriteJSON(map[string]any{"type": "set_mode", "mode": config.ModeRemoteConsole})
		var syncRC map[string]any
		if err := conn.ReadJSON(&syncRC); err != nil {
			serverErr <- err
			return
		}

		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "t-open-before-lock",
			"action": "term_open",
			"params": map[string]any{"session_id": "term-lock"},
		})
		var resOpen map[string]any
		if err := conn.ReadJSON(&resOpen); err != nil || resOpen["ok"] != true {
			t.Errorf("expected term_open ok before lock, got %+v (err=%v)", resOpen, err)
		}

		// Verrouiller la session Windows -> refreshSessionLock doit émettre state_sync(session_locked=true) + term_exit.
		lockedFlag.Store(true)
		seenLockedSync := false
		seenTermExit := false
		for !seenLockedSync || !seenTermExit {
			var m map[string]any
			if err := conn.ReadJSON(&m); err != nil {
				serverErr <- err
				return
			}
			switch m["type"] {
			case "state_sync":
				if m["session_locked"] == true {
					seenLockedSync = true
				}
			case "term_exit":
				if m["session_id"] == "term-lock" {
					seenTermExit = true
				}
			}
		}

		// En session verrouillée : term_open refusé (423 desktop_session_locked).
		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_req",
			"req_id": "t-open-while-locked",
			"action": "term_open",
			"params": map[string]any{"session_id": "term-lock-2"},
		})
		var resLocked map[string]any
		if err := conn.ReadJSON(&resLocked); err != nil {
			serverErr <- err
			return
		}
		if resLocked["ok"] != false || resLocked["error_code"] != "desktop_session_locked" || int(resLocked["http_status"].(float64)) != 423 {
			t.Errorf("expected 423 desktop_session_locked for term_open, got %+v", resLocked)
		}
	}))
	defer srv.Close()

	client := NewClient(credentials.StoredCredentials{
		WSURL: "ws" + strings.TrimPrefix(srv.URL, "http"),
		Token: "ecd_v1.u1.d1.tok",
	}, "", backend)
	client.lockProbe = func() bool { return lockedFlag.Load() }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go client.Run(ctx)

	select {
	case err := <-serverErr:
		t.Fatalf("server error: %v", err)
	case <-doneServer:
	case <-time.After(6 * time.Second):
		t.Fatalf("timeout waiting for TestTerminalSessionLockedRejectsAndClosesTerminals")
	}
}
