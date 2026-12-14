// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package protocol

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"

	"echo-desktop-agent/internal/audio"
	"echo-desktop-agent/internal/capture"
	"echo-desktop-agent/internal/config"
	"echo-desktop-agent/internal/credentials"
	"echo-desktop-agent/internal/input"
	"echo-desktop-agent/internal/installer"
	"echo-desktop-agent/internal/session"
	"echo-desktop-agent/internal/terminal"
	"echo-desktop-agent/internal/video"
)

// AgentStatus reflète l'état courant exposé au System Tray et aux callbacks.
type AgentStatus struct {
	Connected        bool                  `json:"connected"`
	Paused           bool                  `json:"paused"`
	Mode             string                `json:"mode"`
	ClipboardEnabled bool                  `json:"clipboard_enabled"`
	MonitorID        int                   `json:"monitor_id"`
	Monitors         []capture.MonitorInfo `json:"monitors"`
	Encoders         []string              `json:"encoders"`
	ActiveEncoder    string                `json:"active_encoder"`
	AudioActive      bool                  `json:"audio_active"`
	AuthError        string                `json:"auth_error"`
	DeviceName       string                `json:"device_name"`
}

// UpdateInfo décrit une mise à jour disponible annoncée par le serveur.
type UpdateInfo struct {
	Version string
	SHA256  string
}

// VideoStreamer abstrait l'encodeur vidéo (H.264 / JPEG différentiel).
type VideoStreamer interface {
	ActiveEncoder() string
	SetPreferH264(prefer bool)
	ForceKeyframe()
	PushFrame(img *image.RGBA, forceFull bool) ([]byte, string, error)
	Close()
}

type bgraStreamCapable interface {
	NewStreamCapturer() *capture.StreamCapturer
}

type bgraVideoStreamer interface {
	SetFPS(fps int)
	PushFrameBGRA(bgra []byte, w, h int, forceFull bool, changed bool) ([]byte, string, error)
}

type ddaGrabSession interface {
	Done() <-chan struct{}
	HasOutput() bool
	Close()
}

type ddaGrabCapable interface {
	ResolveDXGIOutputIndex(mon capture.MonitorInfo) (int, bool)
	StartDDAGrab(outputIdx, width, height int, encoder string, fps int, onFrame func(packet []byte, isKey bool)) (ddaGrabSession, error)
}

// AudioStream abstrait une session de capture audio temps réel.
type AudioStream interface {
	Stop()
}

type audioDoneStream interface {
	Done() <-chan struct{}
}

type audioErrStream interface {
	Err() error
}

// Backend découple l'accès OS (écran, encodeurs, audio, HID) pour les tests multi-OS.
type Backend interface {
	ListMonitors() ([]capture.MonitorInfo, error)
	CaptureMonitor(mon capture.MonitorInfo, drawCursor bool) (*image.RGBA, error)
	DetectEncoders() []string
	NewVideoStreamer(encoders []string, preferH264 bool, onH264 func(packet []byte, isKey bool)) VideoStreamer
	StartLiveAudio(ctx context.Context, onChunk func([]byte)) (AudioStream, error)
	ObserveClip(ctx context.Context, mon capture.MonitorInfo, durationSec, fps float64, includeAudio bool) (*video.ClipResult, error)
	StartClipRecording(ctx context.Context, mon capture.MonitorInfo, fps float64, includeAudio bool, maxDurationSec float64) error
	StopClipRecording(ctx context.Context, tailWaitSec float64) (*video.ClipResult, error)
	AbortClipRecording()
	Move(x, y float64, mon capture.MonitorInfo) error
	Click(x, y float64, button string, clicks int, mon capture.MonitorInfo) error
	Drag(x1, y1, x2, y2 float64, button string, mon capture.MonitorInfo) error
	Scroll(x, y, dx, dy float64, mon capture.MonitorInfo) error
	TypeText(text string) error
	PressKey(combo string) error
	WriteClipboard(text string) error
	ReadClipboard() (string, error)
	ReleaseAll() error
	HandleUIInput(payload map[string]any, mon capture.MonitorInfo) error
	SetTerminalCallbacks(onOutput func(sessionID string, data []byte), onExit func(sessionID string, exitCode int, reason string))
	OpenTerminal(sessionID string, cols, rows int) error
	WriteTerminal(sessionID string, data []byte) error
	ResizeTerminal(sessionID string, cols, rows int) error
	CloseTerminal(sessionID string) error
	CloseAllTerminals()
}

type realBackend struct {
	ctrl       *input.Controller
	clipMgr    *video.ClipManager
	termMu     sync.Mutex
	termMgr    *terminal.Manager
	onTermOut  func(sessionID string, data []byte)
	onTermExit func(sessionID string, exitCode int, reason string)
}

func newRealBackend() *realBackend {
	return &realBackend{
		ctrl:    input.NewController(),
		clipMgr: video.NewClipManager(),
	}
}

// DefaultBackend instancie le backend OS réel (capture GDI, ffmpeg/JPEG, WASAPI, SendInput).
func DefaultBackend() Backend {
	return newRealBackend()
}

func (b *realBackend) ListMonitors() ([]capture.MonitorInfo, error) {
	return capture.ListMonitors()
}

func (b *realBackend) CaptureMonitor(mon capture.MonitorInfo, drawCursor bool) (*image.RGBA, error) {
	return capture.CaptureMonitor(mon, drawCursor)
}

func (b *realBackend) NewStreamCapturer() *capture.StreamCapturer {
	return capture.NewStreamCapturer()
}

func (b *realBackend) ResolveDXGIOutputIndex(mon capture.MonitorInfo) (int, bool) {
	return capture.ResolveDXGIOutputIndex(mon)
}

func (b *realBackend) StartDDAGrab(outputIdx, width, height int, encoder string, fps int, onFrame func(packet []byte, isKey bool)) (ddaGrabSession, error) {
	return video.StartFFmpegDDAGrab(outputIdx, width, height, encoder, fps, onFrame)
}

func (b *realBackend) DetectEncoders() []string {
	return video.DetectEncoders()
}

func (b *realBackend) NewVideoStreamer(encoders []string, preferH264 bool, onH264 func(packet []byte, isKey bool)) VideoStreamer {
	return video.NewStreamEncoder(encoders, preferH264, onH264)
}

func (b *realBackend) StartLiveAudio(ctx context.Context, onChunk func([]byte)) (AudioStream, error) {
	return audio.StartLiveAudio(ctx, onChunk)
}

func (b *realBackend) ObserveClip(ctx context.Context, mon capture.MonitorInfo, durationSec, fps float64, includeAudio bool) (*video.ClipResult, error) {
	return b.clipMgr.Observe(ctx, func() (*image.RGBA, error) {
		return b.CaptureMonitor(mon, true)
	}, durationSec, fps, includeAudio)
}

func (b *realBackend) StartClipRecording(ctx context.Context, mon capture.MonitorInfo, fps float64, includeAudio bool, maxDurationSec float64) error {
	return b.clipMgr.Start(ctx, func() (*image.RGBA, error) {
		return b.CaptureMonitor(mon, true)
	}, fps, includeAudio, maxDurationSec)
}

func (b *realBackend) StopClipRecording(_ context.Context, tailWaitSec float64) (*video.ClipResult, error) {
	return b.clipMgr.Stop(tailWaitSec)
}

func (b *realBackend) AbortClipRecording() {
	b.clipMgr.Abort()
}

func (b *realBackend) Move(x, y float64, mon capture.MonitorInfo) error {
	return b.ctrl.Move(x, y, mon)
}

func (b *realBackend) Click(x, y float64, button string, clicks int, mon capture.MonitorInfo) error {
	return b.ctrl.Click(x, y, button, clicks, mon)
}

func (b *realBackend) Drag(x1, y1, x2, y2 float64, button string, mon capture.MonitorInfo) error {
	return b.ctrl.Drag(x1, y1, x2, y2, button, mon)
}

func (b *realBackend) Scroll(x, y, dx, dy float64, mon capture.MonitorInfo) error {
	return b.ctrl.Scroll(x, y, dx, dy, mon)
}

func (b *realBackend) TypeText(text string) error {
	return b.ctrl.TypeText(text)
}

func (b *realBackend) PressKey(combo string) error {
	return b.ctrl.PressKey(combo)
}

func (b *realBackend) WriteClipboard(text string) error {
	return b.ctrl.WriteClipboard(text)
}

func (b *realBackend) ReadClipboard() (string, error) {
	return b.ctrl.ReadClipboard()
}

func (b *realBackend) ReleaseAll() error {
	return b.ctrl.ReleaseAll()
}

func (b *realBackend) HandleUIInput(payload map[string]any, mon capture.MonitorInfo) error {
	return b.ctrl.HandleUIInput(payload, mon)
}

func (b *realBackend) SetTerminalCallbacks(onOutput func(sessionID string, data []byte), onExit func(sessionID string, exitCode int, reason string)) {
	b.termMu.Lock()
	b.onTermOut = onOutput
	b.onTermExit = onExit
	b.termMu.Unlock()
}

func (b *realBackend) ensureTermMgr() *terminal.Manager {
	b.termMu.Lock()
	defer b.termMu.Unlock()
	if b.termMgr == nil {
		b.termMgr = terminal.NewManager(
			func(sid string, data []byte) {
				b.termMu.Lock()
				cb := b.onTermOut
				b.termMu.Unlock()
				if cb != nil {
					cb(sid, data)
				}
			},
			func(sid string, exitCode int, reason string) {
				b.termMu.Lock()
				cb := b.onTermExit
				b.termMu.Unlock()
				if cb != nil {
					cb(sid, exitCode, reason)
				}
			},
		)
	}
	return b.termMgr
}

func (b *realBackend) getTermMgr() *terminal.Manager {
	b.termMu.Lock()
	mgr := b.termMgr
	b.termMu.Unlock()
	return mgr
}

func (b *realBackend) OpenTerminal(sessionID string, cols, rows int) error {
	return b.ensureTermMgr().Open(sessionID, cols, rows)
}

func (b *realBackend) WriteTerminal(sessionID string, data []byte) error {
	mgr := b.getTermMgr()
	if mgr == nil {
		return fmt.Errorf("unknown terminal session: %s", sessionID)
	}
	return mgr.Write(sessionID, data)
}

func (b *realBackend) ResizeTerminal(sessionID string, cols, rows int) error {
	mgr := b.getTermMgr()
	if mgr == nil {
		return fmt.Errorf("unknown terminal session: %s", sessionID)
	}
	return mgr.Resize(sessionID, cols, rows)
}

func (b *realBackend) CloseTerminal(sessionID string) error {
	mgr := b.getTermMgr()
	if mgr == nil {
		return nil
	}
	return mgr.Close(sessionID)
}

func (b *realBackend) CloseAllTerminals() {
	mgr := b.getTermMgr()
	if mgr != nil {
		mgr.CloseAll()
	}
}

type wsConn struct {
	raw     *websocket.Conn
	writeMu sync.Mutex
}

func (w *wsConn) WriteJSON(v any) error {
	data, err := json.Marshal(v)
	if err != nil {
		return err
	}
	w.writeMu.Lock()
	defer w.writeMu.Unlock()
	_ = w.raw.SetWriteDeadline(time.Now().Add(10 * time.Second))
	return w.raw.WriteMessage(websocket.TextMessage, data)
}

func (w *wsConn) WriteBinary(data []byte) error {
	w.writeMu.Lock()
	defer w.writeMu.Unlock()
	_ = w.raw.SetWriteDeadline(time.Now().Add(10 * time.Second))
	return w.raw.WriteMessage(websocket.BinaryMessage, data)
}

func (w *wsConn) Close() {
	w.writeMu.Lock()
	_ = w.raw.WriteControl(
		websocket.CloseMessage,
		websocket.FormatCloseMessage(websocket.CloseNormalClosure, ""),
		time.Now().Add(time.Second),
	)
	w.writeMu.Unlock()
	_ = w.raw.Close()
}

type videoCtrlState struct {
	mu           sync.Mutex
	credit       int
	fps          int
	preferH264   bool
	forceKey     bool
	ackWakeCh    chan struct{}
	cancelStream context.CancelFunc
	doneStream   chan struct{}
}

// Client gère la connexion WebSocket souveraine avec le Hub ECHO Desktop.
type Client struct {
	backend  Backend
	credPath string

	mu                 sync.Mutex
	creds              credentials.StoredCredentials
	connected          bool
	paused             bool
	sessionLocked      bool
	lockProbe          func() bool
	authBlocked        bool
	authError          string
	mode               string
	clipboardEnabled   bool
	lastClipboardText  string
	monitorID          int
	monitors           []capture.MonitorInfo
	encoders           []string
	activeEnc          string
	audioActive        bool
	audioMu            sync.Mutex
	audioGen           uint64
	audioStreamGen     uint64
	audioCancel        context.CancelFunc
	audioErr           string
	conn               *wsConn
	audioStream        AudioStream
	video              *videoCtrlState
	wakeCh             chan struct{}
	reconnectCh        chan struct{}
	onStatus           func(AgentStatus)
	onAuthFailed       func(string)
	onRemoteModeChange func(prevMode, newMode string)
	latestUpdate       UpdateInfo
	lastNotifiedUpdate string
	onUpdateAvailable  func(UpdateInfo)
}

// NewClient construit un client WSS ECHO Desktop avec verrou initial en mode local_only.
func NewClient(creds credentials.StoredCredentials, credPath string, backend Backend) *Client {
	if backend == nil {
		backend = DefaultBackend()
	}
	encs := backend.DetectEncoders()
	if len(encs) == 0 {
		encs = []string{"jpeg"}
	}
	mons, _ := backend.ListMonitors()
	monID := pickDefaultMonitorID(mons, 0)

	c := &Client{
		backend:     backend,
		credPath:    credPath,
		creds:       creds,
		mode:        config.ModeLocalOnly,
		monitorID:   monID,
		monitors:    mons,
		encoders:    encs,
		lockProbe:   session.IsLocked,
		wakeCh:      make(chan struct{}, 1),
		reconnectCh: make(chan struct{}, 1),
	}
	backend.SetTerminalCallbacks(c.onTerminalOutput, c.onTerminalExit)
	return c
}

func (c *Client) onTerminalOutput(sessionID string, data []byte) {
	c.mu.Lock()
	conn := c.conn
	c.mu.Unlock()
	if conn == nil || len(data) == 0 {
		return
	}
	pkt, err := terminal.PackTerminalFrame(sessionID, data)
	if err != nil {
		return
	}
	_ = conn.WriteBinary(pkt)
}

func (c *Client) onTerminalExit(sessionID string, exitCode int, reason string) {
	c.mu.Lock()
	conn := c.conn
	c.mu.Unlock()
	if conn == nil {
		return
	}
	_ = conn.WriteJSON(map[string]any{
		"type":       "term_exit",
		"session_id": sessionID,
		"exit_code":  exitCode,
		"reason":     reason,
	})
}

func pickDefaultMonitorID(mons []capture.MonitorInfo, preferred int) int {
	if len(mons) == 0 {
		if preferred > 0 {
			return preferred
		}
		return 1
	}
	if preferred > 0 {
		for _, m := range mons {
			if m.ID == preferred {
				return m.ID
			}
		}
	}
	for _, m := range mons {
		if m.Primary {
			return m.ID
		}
	}
	return mons[0].ID
}

// SetCallbacks enregistre les observateurs de statut et d'échec d'authentification.
func (c *Client) SetCallbacks(onStatus func(AgentStatus), onAuthFailed func(string)) {
	c.mu.Lock()
	c.onStatus = onStatus
	c.onAuthFailed = onAuthFailed
	c.mu.Unlock()
}

// SetOnRemoteModeChange enregistre un observateur appelé lors d'un changement effectif de mode initié par le serveur.
func (c *Client) SetOnRemoteModeChange(fn func(prevMode, newMode string)) {
	c.mu.Lock()
	c.onRemoteModeChange = fn
	c.mu.Unlock()
}

// SetOnUpdateAvailable enregistre un observateur appelé lorsqu'une version plus récente est annoncée dans ready.
func (c *Client) SetOnUpdateAvailable(fn func(UpdateInfo)) {
	c.mu.Lock()
	c.onUpdateAvailable = fn
	c.mu.Unlock()
}

// AvailableUpdate retourne les métadonnées de la dernière mise à jour disponible annoncée par le serveur.
func (c *Client) AvailableUpdate() UpdateInfo {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.latestUpdate
}

// Credentials retourne une copie des identifiants stockés utilisés par le client.
func (c *Client) Credentials() credentials.StoredCredentials {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.creds
}

func (c *Client) notifyRemoteModeChange(prevMode, newMode string) {
	c.mu.Lock()
	cb := c.onRemoteModeChange
	c.mu.Unlock()
	if cb != nil {
		cb(prevMode, newMode)
	}
}

// Status retourne un instantané sûr de l'état de l'agent.
func (c *Client) Status() AgentStatus {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.statusLocked()
}

func (c *Client) statusLocked() AgentStatus {
	mons := append([]capture.MonitorInfo(nil), c.monitors...)
	encs := append([]string(nil), c.encoders...)
	return AgentStatus{
		Connected:        c.connected,
		Paused:           c.paused,
		Mode:             c.mode,
		ClipboardEnabled: c.clipboardEnabled,
		MonitorID:        c.monitorID,
		Monitors:         mons,
		Encoders:         encs,
		ActiveEncoder:    c.activeEnc,
		AudioActive:      c.audioActive,
		AuthError:        c.authError,
		DeviceName:       c.creds.DeviceName,
	}
}

func (c *Client) notifyStatus() {
	c.mu.Lock()
	cb := c.onStatus
	st := c.statusLocked()
	c.mu.Unlock()
	if cb != nil {
		cb(st)
	}
}

func (c *Client) notifyAuthFailed(reason string) {
	c.mu.Lock()
	cb := c.onAuthFailed
	c.mu.Unlock()
	if cb != nil {
		cb(reason)
	}
}

func signalNonBlocking(ch chan struct{}) {
	select {
	case ch <- struct{}{}:
	default:
	}
}

// Run maintient la boucle de connexion WebSocket avec reconnexion exponentielle (1s..30s).
func (c *Client) Run(ctx context.Context) {
	backoff := time.Second
	const maxBackoff = 30 * time.Second

	for {
		if ctx.Err() != nil {
			return
		}

		c.mu.Lock()
		creds := c.creds
		paused := c.paused
		blocked := c.authBlocked
		c.mu.Unlock()

		if paused || blocked || strings.TrimSpace(creds.Token) == "" || strings.TrimSpace(creds.WSURL) == "" {
			select {
			case <-ctx.Done():
				return
			case <-c.wakeCh:
				backoff = time.Second
			case <-c.reconnectCh:
				backoff = time.Second
			}
			continue
		}

		// Purger un éventuel signal reconnect en attente avant connexion.
		select {
		case <-c.reconnectCh:
		default:
		}

		hadReady, closeCode := c.runOnce(ctx, creds)
		if hadReady {
			backoff = time.Second
		}

		if ctx.Err() != nil {
			return
		}

		switch closeCode {
		case config.WSCloseAuthInvalidOrExpired:
			c.mu.Lock()
			c.authBlocked = true
			c.authError = "expired"
			c.mu.Unlock()
			c.notifyStatus()
			c.notifyAuthFailed("expired")
			continue
		case config.WSCloseRevoked:
			if c.credPath != "" {
				_ = credentials.ClearCredentials(c.credPath)
			}
			c.mu.Lock()
			c.creds.Token = ""
			c.authBlocked = true
			c.authError = "revoked"
			c.mu.Unlock()
			c.notifyStatus()
			c.notifyAuthFailed("revoked")
			continue
		case config.WSCloseReplaced:
			c.mu.Lock()
			c.paused = true
			c.authError = "replaced"
			c.mu.Unlock()
			c.notifyStatus()
			c.notifyAuthFailed("replaced")
			continue
		}

		timer := time.NewTimer(backoff)
		select {
		case <-ctx.Done():
			timer.Stop()
			return
		case <-c.wakeCh:
			timer.Stop()
			backoff = time.Second
		case <-c.reconnectCh:
			timer.Stop()
			backoff = time.Second
		case <-timer.C:
			backoff *= 2
			if backoff > maxBackoff {
				backoff = maxBackoff
			}
		}
	}
}

func (c *Client) runOnce(ctx context.Context, creds credentials.StoredCredentials) (bool, int) {
	dialer := websocket.Dialer{
		HandshakeTimeout: 10 * time.Second,
	}
	hdr := http.Header{}
	hdr.Set("User-Agent", "EchoDesktopAgent/"+config.AgentVersion)

	rawConn, _, err := dialer.DialContext(ctx, creds.WSURL, hdr)
	if err != nil {
		return false, 0
	}
	conn := &wsConn{raw: rawConn}

	mons, monErr := c.backend.ListMonitors()
	if monErr == nil && len(mons) > 0 {
		c.mu.Lock()
		c.monitors = mons
		c.monitorID = pickDefaultMonitorID(mons, c.monitorID)
		c.mu.Unlock()
	} else {
		c.mu.Lock()
		mons = append([]capture.MonitorInfo(nil), c.monitors...)
		c.mu.Unlock()
	}

	c.mu.Lock()
	encs := append([]string(nil), c.encoders...)
	c.mu.Unlock()

	hello := map[string]any{
		"type":          "hello",
		"token":         creds.Token,
		"os":            config.OSInfoString(),
		"agent_version": config.AgentVersion,
		"monitors":      mons,
		"encoders":      encs,
	}
	if err := conn.WriteJSON(hello); err != nil {
		conn.Close()
		return false, 0
	}

	_ = rawConn.SetReadDeadline(time.Now().Add(10 * time.Second))
	_, readyBytes, err := rawConn.ReadMessage()
	_ = rawConn.SetReadDeadline(time.Time{})
	if err != nil {
		conn.Close()
		return false, extractCloseCode(err)
	}

	var readyMsg map[string]any
	if err := json.Unmarshal(readyBytes, &readyMsg); err != nil || readyMsg["type"] != "ready" {
		conn.Close()
		return false, 0
	}

	latestVerRaw, _ := readyMsg["latest_agent_version"].(string)
	latestSHARaw, _ := readyMsg["latest_agent_sha256"].(string)
	latestVer := strings.TrimSpace(latestVerRaw)
	latestSHA := strings.TrimSpace(latestSHARaw)
	var updateCb func(UpdateInfo)
	var updateInfo UpdateInfo

	c.mu.Lock()
	c.conn = conn
	c.connected = true
	c.authError = ""
	// Verrou souverain : chaque nouvelle connexion démarre impérativement en mode local_only.
	c.mode = config.ModeLocalOnly
	c.clipboardEnabled = false
	c.lastClipboardText = ""
	if mid, ok := asInt(readyMsg["monitor_id"]); ok && mid > 0 {
		c.monitorID = pickDefaultMonitorID(c.monitors, mid)
	}
	if installer.IsUpdateAvailable(config.AgentVersion, latestVer) {
		updateInfo = UpdateInfo{Version: latestVer, SHA256: latestSHA}
		c.latestUpdate = updateInfo
		if c.lastNotifiedUpdate != latestVer && c.onUpdateAvailable != nil {
			c.lastNotifiedUpdate = latestVer
			updateCb = c.onUpdateAvailable
		}
	} else {
		c.latestUpdate = UpdateInfo{}
	}
	if c.lockProbe != nil {
		c.sessionLocked = c.lockProbe()
	}
	c.mu.Unlock()

	if updateCb != nil {
		go updateCb(updateInfo)
	}

	c.sendStateSync("remote")
	c.notifyStatus()

	sessionCtx, cancelSession := context.WithCancel(ctx)
	defer cancelSession()
	defer c.backend.CloseAllTerminals()

	// Surveille les demandes de reconnexion / pause / arrêt.
	go func() {
		select {
		case <-sessionCtx.Done():
		case <-c.reconnectCh:
			cancelSession()
			_ = rawConn.Close()
		}
	}()

	go func() {
		t := time.NewTicker(time.Second)
		defer t.Stop()
		for {
			select {
			case <-sessionCtx.Done():
				return
			case <-t.C:
				c.refreshSessionLock()
			}
		}
	}()

	var closeCode int
	for {
		if sessionCtx.Err() != nil {
			break
		}
		mtype, msgBytes, err := rawConn.ReadMessage()
		if err != nil {
			closeCode = extractCloseCode(err)
			break
		}
		if mtype == websocket.BinaryMessage {
			if len(msgBytes) > 0 && msgBytes[0] == config.ChanTerminal {
				if sid, payload, ok := terminal.UnpackTerminalFrame(msgBytes); ok {
					if config.AllowsTerminal(c.currentMode()) && !c.isSessionLocked() {
						_ = c.backend.WriteTerminal(sid, payload)
					}
				}
			}
			continue
		}
		if mtype != websocket.TextMessage {
			continue
		}
		var msg map[string]any
		if err := json.Unmarshal(msgBytes, &msg); err != nil {
			continue
		}
		c.handleServerMessage(sessionCtx, conn, msg)
	}

	cancelSession()
	c.stopVideoStream()
	c.stopAudioStream()
	c.backend.AbortClipRecording()
	c.backend.CloseAllTerminals()
	_ = c.backend.ReleaseAll()

	c.mu.Lock()
	if c.conn == conn {
		c.conn = nil
	}
	c.connected = false
	c.clipboardEnabled = false
	c.lastClipboardText = ""
	c.activeEnc = ""
	c.audioActive = false
	c.audioErr = ""
	c.mu.Unlock()

	conn.Close()
	c.notifyStatus()
	return true, closeCode
}

func extractCloseCode(err error) int {
	var ce *websocket.CloseError
	if errors.As(err, &ce) {
		return ce.Code
	}
	return 0
}

func (c *Client) sendStateSync(source string) {
	c.mu.Lock()
	conn := c.conn
	payload := map[string]any{
		"type":              "state_sync",
		"mode":              c.mode,
		"clipboard_enabled": c.clipboardEnabled,
		"monitor_id":        c.monitorID,
		"monitors":          append([]capture.MonitorInfo(nil), c.monitors...),
		"active_encoder":    c.activeEnc,
		"audio_active":      c.audioActive,
		"session_locked":    c.sessionLocked,
		"source":            source,
	}
	if c.audioErr != "" {
		payload["audio_error"] = c.audioErr
		if conn != nil {
			c.audioErr = ""
		}
	}
	c.mu.Unlock()
	if conn != nil {
		_ = conn.WriteJSON(payload)
	}
}

func (c *Client) currentMonitor() capture.MonitorInfo {
	c.mu.Lock()
	defer c.mu.Unlock()
	for _, m := range c.monitors {
		if m.ID == c.monitorID {
			return m
		}
	}
	if len(c.monitors) > 0 {
		return c.monitors[0]
	}
	return capture.MonitorInfo{ID: 1, Name: "DISPLAY1", Width: 1920, Height: 1080, Primary: true}
}

func (c *Client) currentMode() string {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.mode
}

func (c *Client) isSessionLocked() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.sessionLocked
}

func (c *Client) isClipboardEnabled() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.clipboardEnabled
}

func (c *Client) requestKeyframe() {
	c.mu.Lock()
	vs := c.video
	c.mu.Unlock()
	if vs != nil {
		vs.mu.Lock()
		vs.forceKey = true
		vs.mu.Unlock()
		signalNonBlocking(vs.ackWakeCh)
	}
}

func (c *Client) refreshSessionLock() {
	probe := c.lockProbe
	if probe == nil {
		return
	}
	locked := probe()
	c.mu.Lock()
	changed := c.sessionLocked != locked
	c.sessionLocked = locked
	c.mu.Unlock()
	if !changed {
		return
	}
	if locked {
		_ = c.backend.ReleaseAll()
		c.backend.CloseAllTerminals()
	} else {
		c.requestKeyframe()
	}
	c.sendStateSync("local")
	c.notifyStatus()
}

func (c *Client) applyModeTransition(mode, source string) string {
	c.mu.Lock()
	prevMode := c.mode
	c.mode = mode
	if !config.AllowsViewerStream(mode) {
		c.clipboardEnabled = false
		c.lastClipboardText = ""
	}
	c.mu.Unlock()

	if mode == config.ModeLocalOnly {
		c.backend.CloseAllTerminals()
	}

	if !config.AllowsViewerStream(mode) {
		c.stopVideoStream()
		c.stopAudioStream()
		c.backend.AbortClipRecording()
		_ = c.backend.ReleaseAll()
		c.mu.Lock()
		c.activeEnc = ""
		c.mu.Unlock()
	} else if !config.AllowsAIObserve(mode) {
		c.backend.AbortClipRecording()
		_ = c.backend.ReleaseAll()
	} else if prevMode != mode {
		_ = c.backend.ReleaseAll()
	}

	if prevMode != mode && config.AllowsViewerStream(mode) {
		c.requestKeyframe()
	}

	c.sendStateSync(source)
	c.notifyStatus()
	return prevMode
}

func (c *Client) resolveMonitorParam(raw any) capture.MonitorInfo {
	mon := c.currentMonitor()
	if mid, ok := asInt(raw); ok && mid > 0 {
		c.mu.Lock()
		for _, m := range c.monitors {
			if m.ID == mid {
				mon = m
				break
			}
		}
		c.mu.Unlock()
	}
	return mon
}

func (c *Client) handleServerMessage(ctx context.Context, conn *wsConn, msg map[string]any) {
	mtype, _ := msg["type"].(string)
	switch mtype {
	case "ping":
		_ = conn.WriteJSON(map[string]any{"type": "pong", "ts": time.Now().Unix()})

	case "stream_start":
		if !config.AllowsViewerStream(c.currentMode()) {
			return
		}
		preferH264 := true
		if v, ok := msg["h264"].(bool); ok {
			preferH264 = v
		}
		fps := config.LiveDefaultFPS
		if rawFPS, ok := asInt(msg["fps"]); ok && rawFPS > 0 {
			fps = config.ClampLiveFPS(rawFPS)
		}
		if mid, ok := asInt(msg["monitor_id"]); ok && mid > 0 {
			c.mu.Lock()
			c.monitorID = pickDefaultMonitorID(c.monitors, mid)
			c.mu.Unlock()
		}
		c.startVideoStream(ctx, conn, preferH264, fps)

	case "stream_stop":
		c.stopVideoStream()
		c.mu.Lock()
		c.activeEnc = ""
		c.mu.Unlock()
		c.sendStateSync("remote")
		c.notifyStatus()

	case "frameAck":
		if !config.AllowsViewerStream(c.currentMode()) {
			return
		}
		c.mu.Lock()
		vs := c.video
		c.mu.Unlock()
		if vs != nil {
			vs.mu.Lock()
			if w, ok := asInt(msg["window"]); ok && w > 0 {
				if w > config.LiveMaxWindow {
					w = config.LiveMaxWindow
				}
				vs.credit = w
			} else if vs.credit < 1 {
				vs.credit = 1
			}
			if rawFPS, ok := asInt(msg["fps"]); ok && rawFPS > 0 {
				vs.fps = config.ClampLiveFPS(rawFPS)
			}
			if h264Val, ok := msg["h264"].(bool); ok && !h264Val {
				vs.preferH264 = false
			}
			if kf, ok := msg["keyframe"].(bool); ok && kf {
				vs.forceKey = true
			}
			vs.mu.Unlock()
			signalNonBlocking(vs.ackWakeCh)
		}

	case "audio_start":
		c.mu.Lock()
		allowed := config.AllowsViewerStream(c.mode)
		var gen uint64
		if allowed {
			c.audioGen++
			gen = c.audioGen
		}
		c.mu.Unlock()
		if !allowed {
			return
		}
		go c.startAudioStream(ctx, conn, gen)

	case "audio_stop":
		c.mu.Lock()
		c.audioGen++
		stopGen := c.audioGen
		cancel := c.audioCancel
		c.mu.Unlock()
		if cancel != nil {
			cancel()
		}
		go func() {
			c.stopAudioStreamBefore(stopGen)
			c.sendStateSync("remote")
			c.notifyStatus()
		}()

	case "set_mode":
		raw, _ := msg["mode"].(string)
		norm, ok := config.ParseMode(raw)
		if !ok {
			return
		}
		prevMode := c.applyModeTransition(norm, "remote")
		if prevMode != norm {
			c.notifyRemoteModeChange(prevMode, norm)
		}

	case "set_clipboard":
		enabled, ok := msg["enabled"].(bool)
		if !ok {
			enabled, ok = msg["clipboard_enabled"].(bool)
		}
		if !ok {
			return
		}
		c.mu.Lock()
		if enabled && !config.AllowsViewerStream(c.mode) {
			enabled = false
		}
		c.clipboardEnabled = enabled
		if !enabled {
			c.lastClipboardText = ""
		}
		c.mu.Unlock()
		c.sendStateSync("remote")
		c.notifyStatus()

	case "select_monitor":
		mid, ok := asInt(msg["monitor_id"])
		if !ok {
			return
		}
		c.mu.Lock()
		found := false
		for _, m := range c.monitors {
			if m.ID == mid {
				found = true
				break
			}
		}
		if found {
			c.monitorID = mid
		}
		vs := c.video
		c.mu.Unlock()
		if !found {
			return
		}
		if vs != nil {
			vs.mu.Lock()
			vs.forceKey = true
			vs.mu.Unlock()
			signalNonBlocking(vs.ackWakeCh)
		}
		c.sendStateSync("remote")
		c.notifyStatus()

	case "input":
		if !config.AllowsUIInput(c.currentMode()) || c.isSessionLocked() {
			return
		}
		payload, _ := msg["payload"].(map[string]any)
		if payload == nil {
			return
		}
		evType, _ := payload["type"].(string)
		if evType == "paste" {
			if !c.isClipboardEnabled() {
				return
			}
			if text, _ := payload["text"].(string); text != "" {
				c.mu.Lock()
				c.lastClipboardText = text
				c.mu.Unlock()
			}
		}
		mon := c.currentMonitor()
		_ = c.backend.HandleUIInput(payload, mon)
		if evType == "key" && c.isClipboardEnabled() {
			down, _ := payload["down"].(bool)
			ctrl, _ := payload["ctrl"].(bool)
			meta, _ := payload["meta"].(bool)
			alt, _ := payload["alt"].(bool)
			keyStr, _ := payload["key"].(string)
			lowerKey := strings.ToLower(keyStr)
			if down && (ctrl || meta) && !alt && (lowerKey == "c" || lowerKey == "x") {
				go c.syncClipboardAfterCopy(ctx, conn)
			}
		}

	case "term_resize":
		if !config.AllowsTerminal(c.currentMode()) || c.isSessionLocked() {
			return
		}
		sid, _ := msg["session_id"].(string)
		if sid == "" {
			return
		}
		cols, _ := asInt(msg["cols"])
		rows, _ := asInt(msg["rows"])
		cols, rows = terminal.ClampSize(cols, rows)
		_ = c.backend.ResizeTerminal(sid, cols, rows)

	case "term_close":
		sid, _ := msg["session_id"].(string)
		if sid == "" {
			return
		}
		_ = c.backend.CloseTerminal(sid)

	case "rpc_req":
		go c.handleRPC(ctx, conn, msg)
	}
}

func (c *Client) syncClipboardAfterCopy(ctx context.Context, conn *wsConn) {
	timer := time.NewTimer(60 * time.Millisecond)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return
	case <-timer.C:
	}
	if !c.isClipboardEnabled() {
		return
	}
	text, err := c.backend.ReadClipboard()
	if err != nil || text == "" {
		return
	}
	c.mu.Lock()
	if !c.clipboardEnabled || c.conn != conn || text == c.lastClipboardText {
		c.mu.Unlock()
		return
	}
	c.lastClipboardText = text
	c.mu.Unlock()
	if conn != nil {
		_ = conn.WriteJSON(map[string]any{
			"type": "clipboard_sync",
			"text": text,
		})
	}
}

func stopAndDrainTimer(t *time.Timer) {
	if !t.Stop() {
		select {
		case <-t.C:
		default:
		}
	}
}

func resetTimer(t *time.Timer, d time.Duration) {
	stopAndDrainTimer(t)
	t.Reset(d)
}

func (c *Client) startVideoStream(ctx context.Context, conn *wsConn, preferH264 bool, fps int) {
	c.stopVideoStream()

	vCtx, cancel := context.WithCancel(ctx)
	vs := &videoCtrlState{
		credit:       config.LiveMaxWindow,
		fps:          config.ClampLiveFPS(fps),
		preferH264:   preferH264,
		forceKey:     true,
		ackWakeCh:    make(chan struct{}, 1),
		cancelStream: cancel,
		doneStream:   make(chan struct{}),
	}

	c.mu.Lock()
	c.video = vs
	encs := append([]string(nil), c.encoders...)
	c.mu.Unlock()

	ddaEncoder := ""
	for _, e := range encs {
		if e == "jpeg" {
			break
		}
		if video.SupportsDDAGrabZeroCopy(e) {
			ddaEncoder = e
			break
		}
	}

	go func() {
		defer close(vs.doneStream)

		if preferH264 && ddaEncoder != "" && !c.isSessionLocked() {
			if ddaBackend, ok := c.backend.(ddaGrabCapable); ok {
				c.runDDAGrabLoop(vCtx, conn, vs, ddaBackend, ddaEncoder)
			}
		}
		if vCtx.Err() != nil {
			return
		}

		vs.mu.Lock()
		curPreferH264 := vs.preferH264
		vs.mu.Unlock()

		streamer := c.backend.NewVideoStreamer(encs, curPreferH264, func(pkt []byte, _ bool) {
			if vCtx.Err() != nil {
				return
			}
			if err := conn.WriteBinary(pkt); err == nil {
				vs.mu.Lock()
				if vs.credit > 0 {
					vs.credit--
				}
				vs.mu.Unlock()
			}
		})
		defer streamer.Close()

		var bgraCap *capture.StreamCapturer
		bgraStreamer, hasBGRAStreamer := streamer.(bgraVideoStreamer)
		if capBackend, ok := c.backend.(bgraStreamCapable); ok && hasBGRAStreamer {
			bgraCap = capBackend.NewStreamCapturer()
			if bgraCap != nil {
				defer bgraCap.Close()
			}
		}

		active := streamer.ActiveEncoder()
		c.mu.Lock()
		c.activeEnc = active
		c.mu.Unlock()
		c.sendStateSync("remote")
		c.notifyStatus()

		paceTimer := time.NewTimer(time.Hour)
		stopAndDrainTimer(paceTimer)
		defer paceTimer.Stop()

		lastMonID := -1
		for {
			if vCtx.Err() != nil {
				return
			}

			vs.mu.Lock()
			credit := vs.credit
			curFPS := config.ClampLiveFPS(vs.fps)
			wantH264 := vs.preferH264
			forceKey := vs.forceKey
			vs.forceKey = false
			vs.mu.Unlock()

			if credit <= 0 {
				resetTimer(paceTimer, 4000*time.Millisecond)
				select {
				case <-vCtx.Done():
					stopAndDrainTimer(paceTimer)
					return
				case <-vs.ackWakeCh:
					stopAndDrainTimer(paceTimer)
					continue
				case <-paceTimer.C:
					vs.mu.Lock()
					if vs.credit < config.LiveMaxWindow {
						vs.credit = config.LiveMaxWindow
					}
					vs.mu.Unlock()
					continue
				}
			}

			frameStart := time.Now()
			mon := c.currentMonitor()
			if lastMonID != -1 && mon.ID != lastMonID {
				forceKey = true
			}
			lastMonID = mon.ID

			if !wantH264 {
				streamer.SetPreferH264(false)
			}
			if hasBGRAStreamer {
				bgraStreamer.SetFPS(curFPS)
			}

			var pkt []byte
			var usedEnc string
			var encErr error
			var hasFrame bool

			if bgraCap != nil && hasBGRAStreamer {
				bgra, w, h, changed, capErr := bgraCap.CaptureBGRA(mon, true)
				if capErr == nil && len(bgra) > 0 {
					hasFrame = true
					pkt, usedEnc, encErr = bgraStreamer.PushFrameBGRA(bgra, w, h, forceKey, changed)
				}
			} else {
				img, capErr := c.backend.CaptureMonitor(mon, true)
				if capErr == nil && img != nil {
					hasFrame = true
					pkt, usedEnc, encErr = streamer.PushFrame(img, forceKey)
				}
			}

			if hasFrame {
				if usedEnc != "" && usedEnc != active {
					active = usedEnc
					c.mu.Lock()
					c.activeEnc = active
					c.mu.Unlock()
					c.sendStateSync("remote")
					c.notifyStatus()
				}
				if encErr == nil && len(pkt) > 0 {
					if err := conn.WriteBinary(pkt); err == nil {
						vs.mu.Lock()
						if vs.credit > 0 {
							vs.credit--
						}
						vs.mu.Unlock()
					}
				}
			}

		waitLoop:
			for {
				vs.mu.Lock()
				latestFPS := config.ClampLiveFPS(vs.fps)
				fk := vs.forceKey
				vs.mu.Unlock()
				if fk {
					break
				}
				interval := time.Second / time.Duration(latestFPS)
				rem := interval - time.Since(frameStart)
				if rem <= 0 {
					break
				}
				resetTimer(paceTimer, rem)
				select {
				case <-vCtx.Done():
					stopAndDrainTimer(paceTimer)
					return
				case <-paceTimer.C:
					break waitLoop
				case <-vs.ackWakeCh:
					stopAndDrainTimer(paceTimer)
				}
			}
		}
	}()
}

func (c *Client) runDDAGrabLoop(vCtx context.Context, conn *wsConn, vs *videoCtrlState, ddaBackend ddaGrabCapable, ddaEncoder string) {
	paceTimer := time.NewTimer(time.Hour)
	stopAndDrainTimer(paceTimer)
	defer paceTimer.Stop()

	retries := 0
	for {
		if vCtx.Err() != nil || c.isSessionLocked() {
			return
		}

		vs.mu.Lock()
		preferH264 := vs.preferH264
		credit := vs.credit
		curFPS := config.ClampLiveFPS(vs.fps)
		vs.forceKey = false
		vs.mu.Unlock()

		if !preferH264 {
			return
		}

		if credit <= 0 {
			resetTimer(paceTimer, 4000*time.Millisecond)
			select {
			case <-vCtx.Done():
				stopAndDrainTimer(paceTimer)
				return
			case <-vs.ackWakeCh:
				stopAndDrainTimer(paceTimer)
				continue
			case <-paceTimer.C:
				vs.mu.Lock()
				if vs.credit < config.LiveMaxWindow {
					vs.credit = config.LiveMaxWindow
				}
				vs.mu.Unlock()
				continue
			}
		}

		mon := c.currentMonitor()
		outIdx, ok := ddaBackend.ResolveDXGIOutputIndex(mon)
		if !ok {
			return
		}

		var droppedDelta bool
		var needKeyAfterDrain bool

		onFrame := func(pkt []byte, isKey bool) {
			if vCtx.Err() != nil {
				return
			}
			vs.mu.Lock()
			if droppedDelta {
				if !isKey || vs.credit <= 0 {
					vs.mu.Unlock()
					return
				}
				droppedDelta = false
				needKeyAfterDrain = false
			} else if vs.credit <= 0 {
				droppedDelta = true
				needKeyAfterDrain = true
				vs.mu.Unlock()
				return
			}
			vs.mu.Unlock()

			if err := conn.WriteBinary(pkt); err == nil {
				vs.mu.Lock()
				if vs.credit > 0 {
					vs.credit--
				}
				vs.mu.Unlock()
			}
		}

		ddaSess, err := ddaBackend.StartDDAGrab(outIdx, mon.Width, mon.Height, ddaEncoder, curFPS, onFrame)
		if err != nil {
			return
		}

		c.mu.Lock()
		c.activeEnc = ddaEncoder + "+dda"
		c.mu.Unlock()
		c.sendStateSync("remote")
		c.notifyStatus()

	sessionWatch:
		for {
			select {
			case <-vCtx.Done():
				ddaSess.Close()
				return
			case <-vs.ackWakeCh:
				vs.mu.Lock()
				if needKeyAfterDrain && vs.credit > 0 {
					vs.forceKey = true
					needKeyAfterDrain = false
				}
				stillPrefer := vs.preferH264
				wantKey := vs.forceKey
				latestFPS := config.ClampLiveFPS(vs.fps)
				vs.mu.Unlock()

				if !stillPrefer || c.isSessionLocked() {
					ddaSess.Close()
					return
				}
				if wantKey || latestFPS != curFPS || c.currentMonitor().ID != mon.ID {
					ddaSess.Close()
					break sessionWatch
				}
			case <-ddaSess.Done():
				hadOutput := ddaSess.HasOutput()
				ddaSess.Close()
				if !hadOutput || retries >= 1 {
					return
				}
				retries++
				resetTimer(paceTimer, 250*time.Millisecond)
				select {
				case <-vCtx.Done():
					stopAndDrainTimer(paceTimer)
					return
				case <-paceTimer.C:
				}
				if c.isSessionLocked() {
					return
				}
				break sessionWatch
			}
		}
	}
}

func (c *Client) stopVideoStream() {
	c.mu.Lock()
	vs := c.video
	c.video = nil
	c.mu.Unlock()

	if vs != nil {
		vs.cancelStream()
		<-vs.doneStream
	}
}

func (c *Client) startAudioStream(ctx context.Context, conn *wsConn, gen uint64) {
	c.audioMu.Lock()
	defer c.audioMu.Unlock()

	c.mu.Lock()
	if !c.connected || c.conn != conn || c.audioGen != gen || !config.AllowsViewerStream(c.mode) {
		c.mu.Unlock()
		return
	}
	prevStream := c.audioStream
	prevCancel := c.audioCancel
	c.audioStream = nil
	c.audioStreamGen = 0
	c.audioActive = false
	c.audioErr = ""
	streamCtx, streamCancel := context.WithCancel(ctx)
	c.audioCancel = streamCancel
	c.mu.Unlock()

	if prevCancel != nil {
		prevCancel()
	}
	if prevStream != nil {
		prevStream.Stop()
	}

	var writeFailOnce sync.Once
	stream, err := c.backend.StartLiveAudio(streamCtx, func(pkt []byte) {
		if streamCtx.Err() != nil {
			return
		}
		if writeErr := conn.WriteBinary(pkt); writeErr != nil {
			writeFailOnce.Do(func() {
				go c.stopAudioStreamIfGen(gen, writeErr.Error())
			})
		}
	})

	c.mu.Lock()
	stillValid := c.connected && c.conn == conn && c.audioGen == gen && config.AllowsViewerStream(c.mode)
	if !stillValid {
		if c.audioGen == gen {
			c.audioCancel = nil
		}
		c.mu.Unlock()
		streamCancel()
		if stream != nil {
			stream.Stop()
		}
		return
	}
	if err != nil || stream == nil {
		c.audioStream = nil
		c.audioStreamGen = 0
		c.audioActive = false
		c.audioCancel = nil
		if err != nil {
			c.audioErr = err.Error()
		} else {
			c.audioErr = "audio_stream_start_failed"
		}
		c.mu.Unlock()
		streamCancel()
		c.sendStateSync("remote")
		c.notifyStatus()
		return
	}

	c.audioStream = stream
	c.audioStreamGen = gen
	c.audioActive = true
	c.audioErr = ""
	c.mu.Unlock()

	c.sendStateSync("remote")
	c.notifyStatus()

	if ds, ok := stream.(audioDoneStream); ok {
		if doneCh := ds.Done(); doneCh != nil {
			go func(s AudioStream, sc context.CancelFunc, ch <-chan struct{}) {
				select {
				case <-ch:
					sc()
					c.mu.Lock()
					stillActive := c.audioStream == s
					if stillActive {
						c.audioStream = nil
						c.audioStreamGen = 0
						c.audioActive = false
						c.audioCancel = nil
						c.audioGen++
						if es, ok := s.(audioErrStream); ok {
							if sErr := es.Err(); sErr != nil {
								c.audioErr = sErr.Error()
							} else {
								c.audioErr = "audio_stream_ended"
							}
						} else {
							c.audioErr = "audio_stream_ended"
						}
					}
					c.mu.Unlock()
					if stillActive {
						c.sendStateSync("remote")
						c.notifyStatus()
					}
				case <-streamCtx.Done():
				}
			}(stream, streamCancel, doneCh)
		}
	}
}

func (c *Client) stopAudioStream() {
	c.mu.Lock()
	c.audioGen++
	cancel := c.audioCancel
	c.audioCancel = nil
	stream := c.audioStream
	c.audioStream = nil
	c.audioStreamGen = 0
	c.audioActive = false
	c.audioErr = ""
	c.mu.Unlock()
	if cancel != nil {
		cancel()
	}
	if stream != nil {
		stream.Stop()
	}
}

func (c *Client) stopAudioStreamBefore(stopGen uint64) {
	c.mu.Lock()
	var stream AudioStream
	var cancel context.CancelFunc
	if c.audioStream != nil && c.audioStreamGen < stopGen {
		stream = c.audioStream
		c.audioStream = nil
		c.audioStreamGen = 0
		c.audioActive = false
		c.audioErr = ""
		cancel = c.audioCancel
		c.audioCancel = nil
	} else if c.audioGen <= stopGen {
		c.audioErr = ""
		cancel = c.audioCancel
		c.audioCancel = nil
	}
	c.mu.Unlock()
	if cancel != nil {
		cancel()
	}
	if stream != nil {
		stream.Stop()
	}
}

func (c *Client) stopAudioStreamIfGen(gen uint64, errMsg string) {
	c.mu.Lock()
	if c.audioGen != gen {
		c.mu.Unlock()
		return
	}
	c.audioGen++
	cancel := c.audioCancel
	c.audioCancel = nil
	stream := c.audioStream
	c.audioStream = nil
	c.audioStreamGen = 0
	c.audioActive = false
	c.audioErr = errMsg
	c.mu.Unlock()
	if cancel != nil {
		cancel()
	}
	if stream != nil {
		stream.Stop()
	}
	c.sendStateSync("remote")
	c.notifyStatus()
}

func (c *Client) handleRPC(ctx context.Context, conn *wsConn, msg map[string]any) {
	reqID, _ := msg["req_id"].(string)
	action, _ := msg["action"].(string)
	params, _ := msg["params"].(map[string]any)
	if params == nil {
		params = map[string]any{}
	}

	replyErr := func(errCode string, httpStatus int, errMsg string) {
		res := map[string]any{
			"type":   "rpc_res",
			"req_id": reqID,
			"ok":     false,
			"error":  errMsg,
		}
		if errCode != "" {
			res["error_code"] = errCode
		}
		if httpStatus > 0 {
			res["http_status"] = httpStatus
		}
		_ = conn.WriteJSON(res)
	}

	replyOK := func(result map[string]any) {
		_ = conn.WriteJSON(map[string]any{
			"type":   "rpc_res",
			"req_id": reqID,
			"ok":     true,
			"result": result,
		})
	}

	replyInputErr := func(err error, defaultStatus int) {
		if errors.Is(err, input.ErrUIPIBlocked) {
			replyErr("desktop_uipi_blocked", 403, err.Error())
			return
		}
		replyErr("input_failed", defaultStatus, err.Error())
	}

	// Double verrou local souverain 6 modes.
	mode := c.currentMode()

	if action == "term_open" || action == "term_close" {
		if !config.AllowsTerminal(mode) {
			replyErr("desktop_local_only", 423, "Desktop is in local_only mode")
			return
		}
		if c.isSessionLocked() {
			replyErr("desktop_session_locked", 423, "Windows session is locked")
			return
		}
		sid, _ := params["session_id"].(string)
		sid = strings.TrimSpace(sid)
		if err := terminal.ValidateSessionID(sid); err != nil {
			replyErr("invalid_session_id", 400, err.Error())
			return
		}
		if action == "term_open" {
			cols, okCols := asInt(params["cols"])
			if !okCols || cols <= 0 {
				cols = terminal.DefaultCols
			}
			rows, okRows := asInt(params["rows"])
			if !okRows || rows <= 0 {
				rows = terminal.DefaultRows
			}
			cols, rows = terminal.ClampSize(cols, rows)
			if err := c.backend.OpenTerminal(sid, cols, rows); err != nil {
				replyErr("term_open_failed", 500, err.Error())
				return
			}
			replyOK(map[string]any{
				"session_id": sid,
				"cols":       cols,
				"rows":       rows,
			})
			return
		}
		if err := c.backend.CloseTerminal(sid); err != nil {
			replyErr("term_close_failed", 500, err.Error())
			return
		}
		replyOK(map[string]any{
			"session_id": sid,
			"closed":     true,
		})
		return
	}

	if mode == config.ModeLocalOnly {
		replyErr("desktop_local_only", 423, "Desktop is in local_only mode")
		return
	}
	if mode == config.ModeRemoteConsole {
		replyErr("desktop_remote_console", 423, "Desktop is in remote_console mode")
		return
	}
	if mode == config.ModeUserView {
		replyErr("desktop_user_view", 423, "Desktop is in user_view mode")
		return
	}
	if !config.AllowsAIObserve(mode) {
		replyErr("desktop_user_view", 423, "Desktop mode forbids AI observation")
		return
	}
	if !config.ObserveActions[action] && !config.MutatingActions[action] {
		replyErr("unknown_action", 400, fmt.Sprintf("Unknown desktop action: %s", action))
		return
	}
	if config.MutatingActions[action] && !config.AllowsAIControl(mode) {
		replyErr("desktop_observe_only", 423, "Desktop mode forbids AI control")
		return
	}
	if config.MutatingActions[action] && action != "wait" && c.isSessionLocked() {
		replyErr("desktop_session_locked", 423, "Windows session is locked")
		return
	}
	if (action == "clipboard_write" || action == "clipboard_read") && !c.isClipboardEnabled() {
		replyErr("desktop_clipboard_disabled", 423, "Desktop clipboard sharing is disabled")
		return
	}

	mon := c.currentMonitor()

	switch action {
	case "screenshot":
		mon = c.resolveMonitorParam(params["monitor_id"])
		img, err := c.backend.CaptureMonitor(mon, true)
		if err != nil {
			replyErr("capture_failed", 500, err.Error())
			return
		}
		var reg *capture.Region
		cropped := false
		if parsedReg := parseRegionParam(params["region"]); parsedReg != nil {
			reg = parsedReg
			img = capture.CropNormalized(img, reg)
			cropped = true
		}
		maxDim := config.ScreenshotMaxDim
		if cropped {
			maxDim = config.ScreenshotCropMaxDim
		}
		img = capture.ResizeMaxDim(img, maxDim)
		jpegBytes, err := capture.EncodeJPEG(img, 85)
		if err != nil {
			replyErr("encode_failed", 500, err.Error())
			return
		}
		b := img.Bounds()
		replyOK(map[string]any{
			"image_base64": base64.StdEncoding.EncodeToString(jpegBytes),
			"mime_type":    "image/jpeg",
			"width":        b.Dx(),
			"height":       b.Dy(),
			"monitor_id":   mon.ID,
			"cropped":      cropped,
		})

	case "list_monitors":
		mons, err := c.backend.ListMonitors()
		if err != nil {
			replyErr("list_monitors_failed", 500, err.Error())
			return
		}
		c.mu.Lock()
		c.monitors = mons
		c.monitorID = pickDefaultMonitorID(mons, c.monitorID)
		curID := c.monitorID
		c.mu.Unlock()
		c.sendStateSync("remote")
		c.notifyStatus()
		replyOK(map[string]any{"monitors": mons, "monitor_id": curID})

	case "select_monitor":
		mid, ok := asInt(params["monitor_id"])
		if !ok {
			replyErr("invalid_monitor", 400, "monitor_id required")
			return
		}
		c.mu.Lock()
		found := false
		for _, m := range c.monitors {
			if m.ID == mid {
				found = true
				break
			}
		}
		if found {
			c.monitorID = mid
		}
		mons := append([]capture.MonitorInfo(nil), c.monitors...)
		c.mu.Unlock()
		if !found {
			replyErr("invalid_monitor", 400, fmt.Sprintf("Monitor not found: %d", mid))
			return
		}
		c.sendStateSync("remote")
		c.notifyStatus()
		replyOK(map[string]any{"monitor_id": mid, "monitors": mons})

	case "observe_clip":
		mon = c.resolveMonitorParam(params["monitor_id"])
		includeAudio := true
		if v, ok := params["include_audio"].(bool); ok {
			includeAudio = v
		}
		fps := config.ObserveDefaultFPS
		if v, ok := asFloat(params["fps"]); ok {
			fps = v
		}
		fps = video.ClampObserveFPS(fps)
		dur := config.ObserveDefaultDurationSec
		if v, ok := asFloat(params["duration_sec"]); ok {
			dur = v
		}
		dur = video.ClampObserveDuration(dur, false)
		res, err := c.backend.ObserveClip(ctx, mon, dur, fps, includeAudio)
		if err != nil {
			replyErr("clip_failed", 500, err.Error())
			return
		}
		c.streamClipAndReply(conn, reqID, res, replyOK, replyErr)

	case "record_start":
		mon = c.resolveMonitorParam(params["monitor_id"])
		includeAudio := true
		if v, ok := params["include_audio"].(bool); ok {
			includeAudio = v
		}
		fps := config.ObserveDefaultFPS
		if v, ok := asFloat(params["fps"]); ok {
			fps = v
		}
		fps = video.ClampObserveFPS(fps)
		maxDur := config.ObserveMaxDurationSec
		if v, ok := asFloat(params["max_duration_sec"]); ok {
			maxDur = v
		}
		maxDur = video.ClampObserveDuration(maxDur, false)
		if err := c.backend.StartClipRecording(ctx, mon, fps, includeAudio, maxDur); err != nil {
			replyErr("record_start_failed", 500, err.Error())
			return
		}
		replyOK(map[string]any{
			"recording":     true,
			"monitor_id":    mon.ID,
			"fps":           fps,
			"include_audio": includeAudio,
		})

	case "record_stop":
		tailWait := 0.0
		if v, ok := asFloat(params["tail_wait_sec"]); ok {
			tailWait = v
		}
		tailWait = video.ClampObserveDuration(tailWait, true)
		res, err := c.backend.StopClipRecording(ctx, tailWait)
		if err != nil {
			replyErr("record_stop_failed", 500, err.Error())
			return
		}
		c.streamClipAndReply(conn, reqID, res, replyOK, replyErr)

	case "click":
		x, _ := asFloat(params["x"])
		y, _ := asFloat(params["y"])
		btn, _ := params["button"].(string)
		clicks := 1
		if cl, ok := asInt(params["clicks"]); ok && cl > 0 {
			clicks = cl
		}
		if err := c.backend.Click(x, y, btn, clicks, mon); err != nil {
			replyInputErr(err, 500)
			return
		}
		replyOK(map[string]any{"action": "click", "x": x, "y": y})

	case "move":
		x, _ := asFloat(params["x"])
		y, _ := asFloat(params["y"])
		if err := c.backend.Move(x, y, mon); err != nil {
			replyInputErr(err, 500)
			return
		}
		replyOK(map[string]any{"action": "move", "x": x, "y": y})

	case "drag":
		x1, _ := asFloat(params["x1"])
		y1, _ := asFloat(params["y1"])
		x2, _ := asFloat(params["x2"])
		y2, _ := asFloat(params["y2"])
		btn, _ := params["button"].(string)
		if err := c.backend.Drag(x1, y1, x2, y2, btn, mon); err != nil {
			replyInputErr(err, 500)
			return
		}
		replyOK(map[string]any{"action": "drag"})

	case "type_text":
		text, _ := params["text"].(string)
		if err := c.backend.TypeText(text); err != nil {
			replyInputErr(err, 500)
			return
		}
		replyOK(map[string]any{"action": "type_text", "length": len(text)})

	case "press_key":
		combo := firstString(params, "combo", "key", "keys")
		repeat := 1
		if r, ok := asInt(params["repeat"]); ok {
			if r < 1 {
				r = 1
			} else if r > 50 {
				r = 50
			}
			repeat = r
		}
		for i := 0; i < repeat; i++ {
			if i > 0 {
				time.Sleep(15 * time.Millisecond)
			}
			if err := c.backend.PressKey(combo); err != nil {
				replyInputErr(err, 400)
				return
			}
		}
		replyOK(map[string]any{"action": "press_key", "combo": combo, "repeat": repeat})

	case "scroll":
		x, okX := asFloat(params["x"])
		y, okY := asFloat(params["y"])
		if !okX {
			x = 500
		}
		if !okY {
			y = 500
		}
		dx, okDX := asFloat(params["dx"])
		if !okDX {
			dx, _ = asFloat(params["delta_x"])
		}
		dy, okDY := asFloat(params["dy"])
		if !okDY {
			dy, _ = asFloat(params["delta_y"])
		}
		if err := c.backend.Scroll(x, y, dx, dy, mon); err != nil {
			replyInputErr(err, 500)
			return
		}
		replyOK(map[string]any{"action": "scroll", "dx": dx, "dy": dy})

	case "wait":
		ms, ok := asInt(params["ms"])
		if !ok {
			ms, _ = asInt(params["duration_ms"])
		}
		if ms < 0 {
			ms = 0
		} else if ms > config.WaitMaxMs {
			ms = config.WaitMaxMs
		}
		timer := time.NewTimer(time.Duration(ms) * time.Millisecond)
		select {
		case <-ctx.Done():
			timer.Stop()
			replyErr("cancelled", 499, "wait cancelled")
			return
		case <-timer.C:
		}
		replyOK(map[string]any{"action": "wait", "ms": ms})

	case "clipboard_write":
		text, _ := params["text"].(string)
		if err := c.backend.WriteClipboard(text); err != nil {
			replyErr("clipboard_failed", 500, err.Error())
			return
		}
		replyOK(map[string]any{"action": "clipboard_write", "length": len(text)})

	case "clipboard_read":
		text, err := c.backend.ReadClipboard()
		if err != nil {
			replyErr("clipboard_failed", 500, err.Error())
			return
		}
		replyOK(map[string]any{"action": "clipboard_read", "text": text, "length": len(text)})
	}
}

func (c *Client) streamClipAndReply(
	conn *wsConn,
	reqID string,
	res *video.ClipResult,
	replyOK func(map[string]any),
	replyErr func(string, int, string),
) {
	defer func() {
		if res != nil {
			res.Data = nil
		}
	}()

	if res == nil || len(res.Data) == 0 {
		replyErr("clip_empty", 500, "Empty video clip")
		return
	}

	data := res.Data
	truncated := res.TruncatedBySize
	if len(data) > config.ClipMaxBytes {
		data = data[:config.ClipMaxBytes]
		truncated = true
	}

	totalSize := len(data)
	chunkCount := 0
	for off := 0; off < totalSize; off += config.ClipChunkBytes {
		end := off + config.ClipChunkBytes
		if end > totalSize {
			end = totalSize
		}
		pkt := video.PackClipChunk(reqID, uint32(chunkCount), data[off:end])
		if err := conn.WriteBinary(pkt); err != nil {
			replyErr("clip_transfer_failed", 500, err.Error())
			return
		}
		chunkCount++
	}

	replyOK(map[string]any{
		"mime_type":         "video/mp4",
		"size_bytes":        totalSize,
		"chunk_count":       chunkCount,
		"duration_sec":      res.DurationSec,
		"fps":               res.FPS,
		"audio_included":    res.AudioIncluded,
		"truncated_by_size": truncated,
	})
}

// SetLocalMode change le mode souverain localement (Tray) et synchronise le Hub.
func (c *Client) SetLocalMode(mode string) {
	norm, ok := config.ParseMode(mode)
	if !ok {
		return
	}
	c.applyModeTransition(norm, "local")
}

// SetLocalClipboardEnabled active ou désactive le partage du presse-papiers depuis le Tray Windows et synchronise le Hub.
func (c *Client) SetLocalClipboardEnabled(enabled bool) {
	c.mu.Lock()
	if enabled && !config.AllowsViewerStream(c.mode) {
		enabled = false
	}
	c.clipboardEnabled = enabled
	if !enabled {
		c.lastClipboardText = ""
	}
	c.mu.Unlock()
	c.sendStateSync("local")
	c.notifyStatus()
}

// TriggerKillSwitch coupe immédiatement les flux, relâche les entrées HID et met l'agent en pause (déconnexion WSS).
func (c *Client) TriggerKillSwitch() {
	c.applyModeTransition(config.ModeLocalOnly, "local")
	c.SetPaused(true)
}

// SetLocalMonitor sélectionne localement le moniteur actif (Tray) et force une keyframe.
func (c *Client) SetLocalMonitor(monitorID int) {
	c.mu.Lock()
	found := false
	for _, m := range c.monitors {
		if m.ID == monitorID {
			found = true
			break
		}
	}
	if found {
		c.monitorID = monitorID
	}
	c.mu.Unlock()
	if !found {
		return
	}
	c.requestKeyframe()
	c.sendStateSync("local")
	c.notifyStatus()
}

// SetPaused suspend ou reprend la connexion WebSocket vers le Hub.
func (c *Client) SetPaused(paused bool) {
	c.mu.Lock()
	changed := c.paused != paused
	c.paused = paused
	if !paused && c.authError == "replaced" {
		c.authError = ""
	}
	c.mu.Unlock()

	if !changed {
		return
	}
	if paused {
		signalNonBlocking(c.reconnectCh)
	} else {
		signalNonBlocking(c.wakeCh)
	}
	c.notifyStatus()
}

// ReloadCredentials remplace les secrets actifs et force une reconnexion immédiate.
func (c *Client) ReloadCredentials(creds credentials.StoredCredentials) {
	c.mu.Lock()
	c.creds = creds
	c.authBlocked = false
	c.authError = ""
	c.paused = false
	c.mu.Unlock()

	signalNonBlocking(c.reconnectCh)
	signalNonBlocking(c.wakeCh)
	c.notifyStatus()
}

func firstString(m map[string]any, keys ...string) string {
	for _, k := range keys {
		if s, ok := m[k].(string); ok && strings.TrimSpace(s) != "" {
			return s
		}
	}
	return ""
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
		return int(f), true
	}
	return 0, false
}

func parseRegionParam(raw any) *capture.Region {
	if raw == nil {
		return nil
	}
	switch r := raw.(type) {
	case []any:
		if len(r) == 4 {
			x1, ok1 := asFloat(r[0])
			y1, ok2 := asFloat(r[1])
			x2, ok3 := asFloat(r[2])
			y2, ok4 := asFloat(r[3])
			if ok1 && ok2 && ok3 && ok4 {
				return &capture.Region{X1: x1, Y1: y1, X2: x2, Y2: y2}
			}
		}
	case map[string]any:
		x1, ok1 := asFloat(r["x1"])
		y1, ok2 := asFloat(r["y1"])
		x2, ok3 := asFloat(r["x2"])
		y2, ok4 := asFloat(r["y2"])
		if ok1 && ok2 && ok3 && ok4 {
			return &capture.Region{X1: x1, Y1: y1, X2: x2, Y2: y2}
		}
	}
	return nil
}
