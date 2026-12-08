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
	"echo-desktop-agent/internal/video"
)

// AgentStatus reflète l'état courant exposé au System Tray et aux callbacks.
type AgentStatus struct {
	Connected     bool                  `json:"connected"`
	Paused        bool                  `json:"paused"`
	Mode          string                `json:"mode"`
	MonitorID     int                   `json:"monitor_id"`
	Monitors      []capture.MonitorInfo `json:"monitors"`
	Encoders      []string              `json:"encoders"`
	ActiveEncoder string                `json:"active_encoder"`
	AudioActive   bool                  `json:"audio_active"`
	AuthError     string                `json:"auth_error"`
	DeviceName    string                `json:"device_name"`
}

// VideoStreamer abstrait l'encodeur vidéo (H.264 / JPEG différentiel).
type VideoStreamer interface {
	ActiveEncoder() string
	SetPreferH264(prefer bool)
	ForceKeyframe()
	PushFrame(img *image.RGBA, forceFull bool) ([]byte, string, error)
	Close()
}

// AudioStream abstrait une session de capture audio temps réel.
type AudioStream interface {
	Stop()
}

// Backend découple l'accès OS (écran, encodeurs, audio, HID) pour les tests multi-OS.
type Backend interface {
	ListMonitors() ([]capture.MonitorInfo, error)
	CaptureMonitor(mon capture.MonitorInfo, drawCursor bool) (*image.RGBA, error)
	DetectEncoders() []string
	NewVideoStreamer(encoders []string, preferH264 bool, onH264 func(packet []byte, isKey bool)) VideoStreamer
	CaptureAudioWAV(ctx context.Context, durationSec int) ([]byte, int, error)
	StartLiveAudio(ctx context.Context, onChunk func([]byte)) (AudioStream, error)
	Move(x, y float64, mon capture.MonitorInfo) error
	Click(x, y float64, button string, clicks int, mon capture.MonitorInfo) error
	Drag(x1, y1, x2, y2 float64, button string, mon capture.MonitorInfo) error
	Scroll(x, y, dx, dy float64, mon capture.MonitorInfo) error
	TypeText(text string) error
	PressKey(combo string) error
	WriteClipboard(text string) error
	ReleaseAll() error
	HandleUIInput(payload map[string]any, mon capture.MonitorInfo) error
}

type realBackend struct {
	ctrl *input.Controller
}

// DefaultBackend instancie le backend OS réel (capture GDI, ffmpeg/JPEG, WASAPI, SendInput).
func DefaultBackend() Backend {
	return &realBackend{ctrl: input.NewController()}
}

func (b *realBackend) ListMonitors() ([]capture.MonitorInfo, error) {
	return capture.ListMonitors()
}

func (b *realBackend) CaptureMonitor(mon capture.MonitorInfo, drawCursor bool) (*image.RGBA, error) {
	return capture.CaptureMonitor(mon, drawCursor)
}

func (b *realBackend) DetectEncoders() []string {
	return video.DetectEncoders()
}

func (b *realBackend) NewVideoStreamer(encoders []string, preferH264 bool, onH264 func(packet []byte, isKey bool)) VideoStreamer {
	return video.NewStreamEncoder(encoders, preferH264, onH264)
}

func (b *realBackend) CaptureAudioWAV(ctx context.Context, durationSec int) ([]byte, int, error) {
	return audio.CaptureAudioWAV(ctx, durationSec)
}

func (b *realBackend) StartLiveAudio(ctx context.Context, onChunk func([]byte)) (AudioStream, error) {
	return audio.StartLiveAudio(ctx, onChunk)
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

func (b *realBackend) ReleaseAll() error {
	return b.ctrl.ReleaseAll()
}

func (b *realBackend) HandleUIInput(payload map[string]any, mon capture.MonitorInfo) error {
	return b.ctrl.HandleUIInput(payload, mon)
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

	mu           sync.Mutex
	creds        credentials.StoredCredentials
	connected    bool
	paused       bool
	authBlocked  bool
	authError    string
	mode         string
	monitorID    int
	monitors     []capture.MonitorInfo
	encoders     []string
	activeEnc    string
	audioActive  bool
	conn         *wsConn
	audioStream  AudioStream
	video        *videoCtrlState
	wakeCh       chan struct{}
	reconnectCh  chan struct{}
	onStatus     func(AgentStatus)
	onAuthFailed func(string)
}

// NewClient construit un client WSS ECHO Desktop avec verrou initial en mode private.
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

	return &Client{
		backend:     backend,
		credPath:    credPath,
		creds:       creds,
		mode:        config.ModePrivate,
		monitorID:   monID,
		monitors:    mons,
		encoders:    encs,
		wakeCh:      make(chan struct{}, 1),
		reconnectCh: make(chan struct{}, 1),
	}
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
		Connected:     c.connected,
		Paused:        c.paused,
		Mode:          c.mode,
		MonitorID:     c.monitorID,
		Monitors:      mons,
		Encoders:      encs,
		ActiveEncoder: c.activeEnc,
		AudioActive:   c.audioActive,
		AuthError:     c.authError,
		DeviceName:    c.creds.DeviceName,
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
		"type":     "hello",
		"token":    creds.Token,
		"os":       config.OSInfoString(),
		"monitors": mons,
		"encoders": encs,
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

	c.mu.Lock()
	c.conn = conn
	c.connected = true
	c.authError = ""
	// Verrou souverain : chaque nouvelle connexion démarre impérativement en mode private.
	c.mode = config.ModePrivate
	if mid, ok := asInt(readyMsg["monitor_id"]); ok && mid > 0 {
		c.monitorID = pickDefaultMonitorID(c.monitors, mid)
	}
	c.mu.Unlock()

	c.sendStateSync()
	c.notifyStatus()

	sessionCtx, cancelSession := context.WithCancel(ctx)
	defer cancelSession()

	// Surveille les demandes de reconnexion / pause / arrêt.
	go func() {
		select {
		case <-sessionCtx.Done():
		case <-c.reconnectCh:
			cancelSession()
			_ = rawConn.Close()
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
		if mtype != websocket.TextMessage {
			continue
		}
		var msg map[string]any
		if err := json.Unmarshal(msgBytes, &msg); err != nil {
			continue
		}
		c.handleServerMessage(sessionCtx, conn, msg)
	}

	c.stopVideoStream()
	c.stopAudioStream()
	_ = c.backend.ReleaseAll()

	c.mu.Lock()
	if c.conn == conn {
		c.conn = nil
	}
	c.connected = false
	c.activeEnc = ""
	c.audioActive = false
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

func (c *Client) sendStateSync() {
	c.mu.Lock()
	conn := c.conn
	payload := map[string]any{
		"type":           "state_sync",
		"mode":           c.mode,
		"monitor_id":     c.monitorID,
		"monitors":       append([]capture.MonitorInfo(nil), c.monitors...),
		"active_encoder": c.activeEnc,
		"audio_active":   c.audioActive,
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

func (c *Client) handleServerMessage(ctx context.Context, conn *wsConn, msg map[string]any) {
	mtype, _ := msg["type"].(string)
	switch mtype {
	case "ping":
		_ = conn.WriteJSON(map[string]any{"type": "pong", "ts": time.Now().Unix()})

	case "stream_start":
		preferH264 := true
		if v, ok := msg["h264"].(bool); ok {
			preferH264 = v
		}
		if mid, ok := asInt(msg["monitor_id"]); ok && mid > 0 {
			c.mu.Lock()
			c.monitorID = pickDefaultMonitorID(c.monitors, mid)
			c.mu.Unlock()
		}
		c.startVideoStream(ctx, conn, preferH264)

	case "stream_stop":
		c.stopVideoStream()
		c.mu.Lock()
		c.activeEnc = ""
		c.mu.Unlock()
		c.sendStateSync()
		c.notifyStatus()

	case "frameAck":
		c.mu.Lock()
		vs := c.video
		c.mu.Unlock()
		if vs != nil {
			vs.mu.Lock()
			if w, ok := asInt(msg["window"]); ok && w > 0 {
				vs.credit = w
			} else if vs.credit < 1 {
				vs.credit = 1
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
		c.startAudioStream(ctx, conn)

	case "audio_stop":
		c.stopAudioStream()
		c.sendStateSync()
		c.notifyStatus()

	case "set_mode":
		mode, _ := msg["mode"].(string)
		if !config.IsValidMode(mode) {
			return
		}
		c.mu.Lock()
		c.mode = mode
		c.mu.Unlock()
		if mode != config.ModeControl {
			_ = c.backend.ReleaseAll()
		}
		c.sendStateSync()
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
		c.sendStateSync()
		c.notifyStatus()

	case "input":
		payload, _ := msg["payload"].(map[string]any)
		if payload != nil {
			mon := c.currentMonitor()
			_ = c.backend.HandleUIInput(payload, mon)
		}

	case "rpc_req":
		go c.handleRPC(ctx, conn, msg)
	}
}

func (c *Client) startVideoStream(ctx context.Context, conn *wsConn, preferH264 bool) {
	c.stopVideoStream()

	vCtx, cancel := context.WithCancel(ctx)
	vs := &videoCtrlState{
		credit:       3,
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

	go func() {
		defer close(vs.doneStream)

		streamer := c.backend.NewVideoStreamer(encs, preferH264, func(pkt []byte, _ bool) {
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

		active := streamer.ActiveEncoder()
		c.mu.Lock()
		c.activeEnc = active
		c.mu.Unlock()
		c.sendStateSync()
		c.notifyStatus()

		ticker := time.NewTicker(50 * time.Millisecond) // 20 fps cible
		defer ticker.Stop()

		lastMonID := -1
		for {
			if vCtx.Err() != nil {
				return
			}

			vs.mu.Lock()
			credit := vs.credit
			wantH264 := vs.preferH264
			forceKey := vs.forceKey
			vs.forceKey = false
			vs.mu.Unlock()

			if credit <= 0 {
				select {
				case <-vCtx.Done():
					return
				case <-vs.ackWakeCh:
					continue
				}
			}

			mon := c.currentMonitor()
			if lastMonID != -1 && mon.ID != lastMonID {
				forceKey = true
			}
			lastMonID = mon.ID

			if !wantH264 {
				streamer.SetPreferH264(false)
			}
			if forceKey {
				streamer.ForceKeyframe()
			}

			img, err := c.backend.CaptureMonitor(mon, true)
			if err == nil && img != nil {
				pkt, usedEnc, encErr := streamer.PushFrame(img, forceKey)
				if usedEnc != active {
					active = usedEnc
					c.mu.Lock()
					c.activeEnc = active
					c.mu.Unlock()
					c.sendStateSync()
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

			select {
			case <-vCtx.Done():
				return
			case <-ticker.C:
			}
		}
	}()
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

func (c *Client) startAudioStream(ctx context.Context, conn *wsConn) {
	c.stopAudioStream()

	stream, err := c.backend.StartLiveAudio(ctx, func(pkt []byte) {
		_ = conn.WriteBinary(pkt)
	})
	c.mu.Lock()
	if err == nil && stream != nil {
		c.audioStream = stream
		c.audioActive = true
	} else {
		c.audioActive = false
	}
	c.mu.Unlock()
	c.sendStateSync()
	c.notifyStatus()
}

func (c *Client) stopAudioStream() {
	c.mu.Lock()
	stream := c.audioStream
	c.audioStream = nil
	c.audioActive = false
	c.mu.Unlock()
	if stream != nil {
		stream.Stop()
	}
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

	// Double verrou local souverain 3 modes.
	c.mu.Lock()
	mode := c.mode
	c.mu.Unlock()

	if mode == config.ModePrivate {
		replyErr("desktop_private", 423, "Desktop is in private mode")
		return
	}
	if mode == config.ModeObserve && config.MutatingActions[action] {
		replyErr("desktop_observe_only", 423, "Desktop is in observe-only mode")
		return
	}
	if !config.ObserveActions[action] && !config.MutatingActions[action] {
		replyErr("unknown_action", 400, fmt.Sprintf("Unknown desktop action: %s", action))
		return
	}

	mon := c.currentMonitor()

	switch action {
	case "screenshot":
		if mid, ok := asInt(params["monitor_id"]); ok && mid > 0 {
			c.mu.Lock()
			for _, m := range c.monitors {
				if m.ID == mid {
					mon = m
					break
				}
			}
			c.mu.Unlock()
		}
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
		img = capture.ResizeMaxDim(img, 1600)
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
		c.sendStateSync()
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
		c.sendStateSync()
		c.notifyStatus()
		replyOK(map[string]any{"monitor_id": mid, "monitors": mons})

	case "capture_audio":
		dur := 5
		if d, ok := asInt(params["duration_sec"]); ok {
			dur = d
		}
		if dur < 1 {
			dur = 1
		} else if dur > config.CaptureAudioMaxSec {
			dur = config.CaptureAudioMaxSec
		}
		wavBytes, actualDur, err := c.backend.CaptureAudioWAV(ctx, dur)
		if err != nil {
			replyErr("audio_capture_failed", 500, err.Error())
			return
		}
		replyOK(map[string]any{
			"audio_base64": base64.StdEncoding.EncodeToString(wavBytes),
			"mime_type":    "audio/wav",
			"duration_sec": actualDur,
		})

	case "click":
		x, _ := asFloat(params["x"])
		y, _ := asFloat(params["y"])
		btn, _ := params["button"].(string)
		clicks := 1
		if cl, ok := asInt(params["clicks"]); ok && cl > 0 {
			clicks = cl
		}
		if err := c.backend.Click(x, y, btn, clicks, mon); err != nil {
			replyErr("input_failed", 500, err.Error())
			return
		}
		replyOK(map[string]any{"action": "click", "x": x, "y": y})

	case "move":
		x, _ := asFloat(params["x"])
		y, _ := asFloat(params["y"])
		if err := c.backend.Move(x, y, mon); err != nil {
			replyErr("input_failed", 500, err.Error())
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
			replyErr("input_failed", 500, err.Error())
			return
		}
		replyOK(map[string]any{"action": "drag"})

	case "type_text":
		text, _ := params["text"].(string)
		if err := c.backend.TypeText(text); err != nil {
			replyErr("input_failed", 500, err.Error())
			return
		}
		replyOK(map[string]any{"action": "type_text", "length": len(text)})

	case "press_key":
		combo := firstString(params, "combo", "key", "keys")
		if err := c.backend.PressKey(combo); err != nil {
			replyErr("input_failed", 400, err.Error())
			return
		}
		replyOK(map[string]any{"action": "press_key", "combo": combo})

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
			replyErr("input_failed", 500, err.Error())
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
	}
}

// SetLocalMode change le mode souverain localement (Tray) et synchronise le Hub.
func (c *Client) SetLocalMode(mode string) {
	if !config.IsValidMode(mode) {
		return
	}
	c.mu.Lock()
	c.mode = mode
	c.mu.Unlock()
	if mode != config.ModeControl {
		_ = c.backend.ReleaseAll()
	}
	c.sendStateSync()
	c.notifyStatus()
}

// TriggerKillSwitch force immédiatement le mode privé et relâche toutes les entrées HID.
func (c *Client) TriggerKillSwitch() {
	c.mu.Lock()
	c.mode = config.ModePrivate
	c.mu.Unlock()
	_ = c.backend.ReleaseAll()
	c.sendStateSync()
	c.notifyStatus()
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
	c.sendStateSync()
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
