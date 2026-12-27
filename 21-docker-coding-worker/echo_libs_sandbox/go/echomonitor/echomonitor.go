// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
//
// ================================================================================
// MODULE : ECHO - ECHO MONITOR (Go)
// VERSION : 6.69.1.1
// ================================================================================

package echomonitor

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	defaultIPCSock  = "/run/echo_ipc.sock"
	defaultAppUDS   = "/run/echo_app/http.sock"
	defaultAppPort  = 8000
	defaultWindowID = "default"
	headerSize      = 8
	probeTimeout    = 500 * time.Millisecond
	probeInterval   = 50 * time.Millisecond
	maxFrameUint32  = 0xffffffff
)

// DisplayOptions configures optional metadata for Display frames.
type DisplayOptions struct {
	Title    string
	Width    string
	Height   string
	WindowID string
}

// ExposeAppOptions configures ExposeApp probing, metadata and blocking behavior.
type ExposeAppOptions struct {
	Target      string
	Title       string
	Width       string
	Height      string
	WindowID    string
	HealthPath  string
	WaitTimeout time.Duration
	Block       *bool
}

var (
	// Lock ordering: ipcWriteMu may acquire ipcStateMu, never the reverse.
	ipcWriteMu      sync.Mutex
	ipcStateMu      sync.Mutex
	ipcCond         = sync.NewCond(&ipcStateMu)
	conn            net.Conn
	connectedTarget string
	connGen         uint64
	socketClosed    bool
	closedWindows   = make(map[string]struct{})
)

// BoolPtr returns a pointer to v for optional boolean fields such as ExposeAppOptions.Block.
func BoolPtr(v bool) *bool {
	return &v
}

func getIPCTarget() string {
	if target := os.Getenv("ECHO_IPC_SOCK"); target != "" {
		return target
	}
	return defaultIPCSock
}

func resolveWindowID(windowID []string) string {
	if len(windowID) > 0 && windowID[0] != "" {
		return windowID[0]
	}
	return defaultWindowID
}

func setSocketClosedAndNotifyLocked(c net.Conn) {
	socketClosed = true
	if conn == c {
		conn = nil
	}
	_ = c.Close()
	ipcCond.Broadcast()
}

func handleIncomingMessage(msg map[string]any) {
	msgType, _ := msg["type"].(string)
	if msgType != "window_closed" {
		return
	}
	wid := defaultWindowID
	if rawWID, ok := msg["window_id"].(string); ok && rawWID != "" {
		wid = rawWID
	}
	ipcStateMu.Lock()
	closedWindows[wid] = struct{}{}
	ipcCond.Broadcast()
	ipcStateMu.Unlock()
}

func readerLoop(c net.Conn, gen uint64) {
	defer func() {
		ipcStateMu.Lock()
		if connGen == gen {
			setSocketClosedAndNotifyLocked(c)
		}
		ipcStateMu.Unlock()
	}()

	var header [headerSize]byte
	for {
		if _, err := io.ReadFull(c, header[:]); err != nil {
			return
		}
		metaLen := binary.BigEndian.Uint32(header[:4])
		binLen := binary.BigEndian.Uint32(header[4:8])

		var metaRaw []byte
		if metaLen > 0 {
			metaRaw = make([]byte, metaLen)
			if _, err := io.ReadFull(c, metaRaw); err != nil {
				return
			}
		} else {
			metaRaw = []byte("{}")
		}

		if binLen > 0 {
			binRaw := make([]byte, binLen)
			if _, err := io.ReadFull(c, binRaw); err != nil {
				return
			}
		}

		var msg map[string]any
		if err := json.Unmarshal(metaRaw, &msg); err == nil && msg != nil {
			handleIncomingMessage(msg)
		}
	}
}

func openSocket(target string) (net.Conn, error) {
	if strings.HasPrefix(target, "tcp://") {
		return net.Dial("tcp", target[6:])
	}
	return net.Dial("unix", target)
}

func ensureConnected() (net.Conn, error) {
	target := getIPCTarget()
	ipcWriteMu.Lock()
	defer ipcWriteMu.Unlock()

	if conn != nil && connectedTarget == target {
		return conn, nil
	}
	if conn != nil {
		_ = conn.Close()
		conn = nil
	}

	c, err := openSocket(target)
	if err != nil {
		return nil, err
	}

	ipcStateMu.Lock()
	conn = c
	connectedTarget = target
	connGen++
	gen := connGen
	socketClosed = false
	ipcStateMu.Unlock()

	go readerLoop(c, gen)
	return c, nil
}

func writeAll(c net.Conn, data []byte) error {
	for len(data) > 0 {
		n, err := c.Write(data)
		if err != nil {
			return err
		}
		if n <= 0 {
			return errors.New("short write on IPC socket")
		}
		data = data[n:]
	}
	return nil
}

// SendIPCFrame sends a binary frame formatted as
// [uint32 BE meta_len][uint32 BE bin_len][JSON meta][raw binary] over the IPC socket.
func SendIPCFrame(meta map[string]any, binaryData []byte) error {
	if meta == nil {
		meta = map[string]any{}
	}
	metaBytes, err := json.Marshal(meta)
	if err != nil {
		return err
	}
	if uint64(len(metaBytes)) > maxFrameUint32 || uint64(len(binaryData)) > maxFrameUint32 {
		return errors.New("IPC frame exceeds uint32 length limit")
	}

	frame := make([]byte, headerSize+len(metaBytes)+len(binaryData))
	binary.BigEndian.PutUint32(frame[:4], uint32(len(metaBytes)))
	binary.BigEndian.PutUint32(frame[4:8], uint32(len(binaryData)))
	copy(frame[headerSize:], metaBytes)
	copy(frame[headerSize+len(metaBytes):], binaryData)

	c, err := ensureConnected()
	if err != nil {
		return err
	}

	ipcWriteMu.Lock()
	defer ipcWriteMu.Unlock()
	if err := writeAll(c, frame); err != nil {
		ipcStateMu.Lock()
		setSocketClosedAndNotifyLocked(c)
		ipcStateMu.Unlock()
		return err
	}
	return nil
}

// Display transmits raw UTF-8 HTML content to ECHO-UI over the IPC socket.
func Display(htmlContent string, opts ...DisplayOptions) error {
	title := "ECHO Sandbox Monitor"
	width := "100%"
	height := "400px"
	wid := defaultWindowID

	if len(opts) > 0 {
		opt := opts[0]
		if opt.Title != "" {
			title = opt.Title
		}
		if opt.Width != "" {
			width = opt.Width
		}
		if opt.Height != "" {
			height = opt.Height
		}
		if opt.WindowID != "" {
			wid = opt.WindowID
		}
	}

	meta := map[string]any{
		"type":      "display",
		"window_id": wid,
		"title":     title,
		"width":     width,
		"height":    height,
	}
	return SendIPCFrame(meta, []byte(htmlContent))
}

func isWindowClosedLocked(windowID string) bool {
	if socketClosed {
		return true
	}
	_, closed := closedWindows[windowID]
	return closed
}

// IsWindowClosed reports whether the target window was closed by the user
// or whether the IPC socket has reached EOF.
func IsWindowClosed(windowID ...string) bool {
	wid := resolveWindowID(windowID)
	ipcStateMu.Lock()
	defer ipcStateMu.Unlock()
	return isWindowClosedLocked(wid)
}

// GetAppUDS returns the Unix socket path reserved for the sandbox web application.
func GetAppUDS() string {
	if uds := os.Getenv("ECHO_APP_UDS"); uds != "" {
		return uds
	}
	return defaultAppUDS
}

// GetAppPort returns the fallback TCP port assigned to the sandbox web application.
func GetAppPort() int {
	raw := os.Getenv("ECHO_APP_PORT")
	if raw == "" {
		return defaultAppPort
	}
	port, err := strconv.Atoi(raw)
	if err != nil {
		return defaultAppPort
	}
	return port
}

// WaitUntilClosed blocks until the specified window is closed or the IPC socket closes.
func WaitUntilClosed(windowID ...string) error {
	wid := resolveWindowID(windowID)
	target := getIPCTarget()

	// Avoid re-dialing if this window was already closed or the active target socket hit EOF.
	ipcStateMu.Lock()
	if _, closed := closedWindows[wid]; closed || (socketClosed && connectedTarget != "" && connectedTarget == target) {
		ipcStateMu.Unlock()
		return nil
	}
	ipcStateMu.Unlock()

	if _, err := ensureConnected(); err != nil {
		return err
	}

	ipcStateMu.Lock()
	defer ipcStateMu.Unlock()
	for !isWindowClosedLocked(wid) {
		ipcCond.Wait()
	}
	return nil
}

func isAllDigits(s string) bool {
	if s == "" {
		return false
	}
	for i := 0; i < len(s); i++ {
		if s[i] < '0' || s[i] > '9' {
			return false
		}
	}
	return true
}

func parseTCPPort(portStr string, original string) (int, error) {
	port, err := strconv.Atoi(portStr)
	if err != nil || port <= 0 || port > 65535 {
		return 0, fmt.Errorf("cible expose_app invalide: %q", original)
	}
	return port, nil
}

func parseAppTarget(target string) (mode string, udsPath string, port int, err error) {
	t := strings.TrimSpace(target)
	if t == "" {
		return "", "", 0, nil
	}
	if strings.HasPrefix(t, "tcp:") {
		port, err = parseTCPPort(strings.TrimSpace(t[4:]), target)
		if err != nil {
			return "", "", 0, err
		}
		return "tcp", "", port, nil
	}
	if strings.HasPrefix(t, "http://127.0.0.1:") ||
		strings.HasPrefix(t, "https://127.0.0.1:") ||
		strings.HasPrefix(t, "http://localhost:") ||
		strings.HasPrefix(t, "https://localhost:") {
		rest := strings.SplitN(t, "://", 2)[1]
		hostPart := strings.SplitN(rest, "/", 2)[0]
		idx := strings.LastIndex(hostPart, ":")
		if idx < 0 {
			return "", "", 0, fmt.Errorf("cible expose_app invalide: %q", target)
		}
		port, err = parseTCPPort(hostPart[idx+1:], target)
		if err != nil {
			return "", "", 0, err
		}
		return "tcp", "", port, nil
	}
	if isAllDigits(t) {
		port, err = parseTCPPort(t, target)
		if err != nil {
			return "", "", 0, err
		}
		return "tcp", "", port, nil
	}
	if strings.HasPrefix(t, "uds:") {
		return "uds", strings.TrimSpace(t[4:]), 0, nil
	}
	if strings.HasSuffix(t, ".sock") || strings.Contains(t, "/") || strings.ContainsRune(t, os.PathSeparator) {
		return "uds", t, 0, nil
	}
	return "", "", 0, fmt.Errorf("cible expose_app invalide: %q", target)
}

func probeTCP(port int) bool {
	c, err := net.DialTimeout("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(port)), probeTimeout)
	if err != nil {
		return false
	}
	_ = c.Close()
	return true
}

func probeUDS(udsPath string) bool {
	if udsPath == "" {
		return false
	}
	if _, err := os.Stat(udsPath); err != nil {
		return false
	}
	c, err := net.DialTimeout("unix", udsPath, probeTimeout)
	if err != nil {
		return false
	}
	_ = c.Close()
	return true
}

// ExposeApp waits until the local sandbox server (UDS or TCP) accepts connections,
// announces it to the Hub over IPC, and optionally blocks until the window is closed.
func ExposeApp(opts ...ExposeAppOptions) (string, error) {
	var opt ExposeAppOptions
	if len(opts) > 0 {
		opt = opts[0]
	}

	title := "Application Sandbox"
	width := "100%"
	height := "600px"
	wid := defaultWindowID
	healthPath := "/"
	waitTimeout := 15 * time.Second
	block := true

	if opt.Title != "" {
		title = opt.Title
	}
	if opt.Width != "" {
		width = opt.Width
	}
	if opt.Height != "" {
		height = opt.Height
	}
	if opt.WindowID != "" {
		wid = opt.WindowID
	}
	if opt.HealthPath != "" {
		healthPath = opt.HealthPath
	}
	if opt.WaitTimeout > 0 {
		waitTimeout = opt.WaitTimeout
	} else if opt.WaitTimeout < 0 {
		waitTimeout = 0
	}
	if opt.Block != nil {
		block = *opt.Block
	}

	mode, udsPath, port, err := parseAppTarget(opt.Target)
	if err != nil {
		return "", err
	}

	deadline := time.Now().Add(waitTimeout)
	var resolved string
	for {
		switch mode {
		case "":
			candidateUDS := GetAppUDS()
			if probeUDS(candidateUDS) {
				resolved = "uds:" + candidateUDS
			} else {
				candidatePort := GetAppPort()
				if probeTCP(candidatePort) {
					resolved = "tcp:" + strconv.Itoa(candidatePort)
				}
			}
		case "uds":
			if probeUDS(udsPath) {
				resolved = "uds:" + udsPath
			}
		case "tcp":
			if probeTCP(port) {
				resolved = "tcp:" + strconv.Itoa(port)
			}
		}

		if resolved != "" {
			break
		}
		if !time.Now().Before(deadline) {
			return "", fmt.Errorf(
				"serveur sandbox injoignable après %s (ECHO_APP_UDS=%s, ECHO_APP_PORT=%d, target=%q)",
				waitTimeout, GetAppUDS(), GetAppPort(), opt.Target,
			)
		}
		time.Sleep(probeInterval)
	}

	err = SendIPCFrame(map[string]any{
		"type":        "expose_app",
		"window_id":   wid,
		"title":       title,
		"width":       width,
		"height":      height,
		"target":      resolved,
		"health_path": healthPath,
	}, nil)
	if err != nil {
		return "", err
	}

	if block {
		if err := WaitUntilClosed(wid); err != nil {
			return resolved, err
		}
	}
	return resolved, nil
}
