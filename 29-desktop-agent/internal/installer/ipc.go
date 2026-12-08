// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package installer

import (
	"bufio"
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"time"

	"echo-desktop-agent/internal/config"
)

// IPCState décrit le port loopback et le secret éphémère de l'instance active.
type IPCState struct {
	Port  int    `json:"port"`
	Nonce string `json:"nonce"`
}

type ipcCommand struct {
	Nonce string `json:"nonce"`
	Cmd   string `json:"cmd"`
	URI   string `json:"uri,omitempty"`
}

func randomHexNonce(nBytes int) (string, error) {
	buf := make([]byte, nBytes)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return hex.EncodeToString(buf), nil
}

func writeIPCState(path string, state IPCState) error {
	data, err := json.Marshal(state)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	tmp := fmt.Sprintf("%s.tmp.%d", path, os.Getpid())
	if err := os.WriteFile(tmp, data, 0o600); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	return nil
}

func readIPCState(path string) (IPCState, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return IPCState{}, err
	}
	var state IPCState
	if err := json.Unmarshal(data, &state); err != nil {
		return IPCState{}, err
	}
	if state.Port <= 0 || state.Port > 65535 || state.Nonce == "" {
		return IPCState{}, errors.New("etat IPC invalide")
	}
	return state, nil
}

// StartIPCServer démarre un serveur TCP loopback pour recevoir les commandes --pair et --uninstall.
func StartIPCServer(ctx context.Context, onPair func(uri string), onQuit func()) error {
	nonce, err := randomHexNonce(16)
	if err != nil {
		return err
	}
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return err
	}

	tcpAddr, ok := ln.Addr().(*net.TCPAddr)
	if !ok {
		_ = ln.Close()
		return errors.New("adresse TCP IPC invalide")
	}

	ipcPath := config.IPCFilePath()
	state := IPCState{Port: tcpAddr.Port, Nonce: nonce}
	if err := writeIPCState(ipcPath, state); err != nil {
		_ = ln.Close()
		return err
	}

	go func() {
		<-ctx.Done()
		_ = ln.Close()
		if cur, err := readIPCState(ipcPath); err == nil && cur.Nonce == nonce {
			_ = os.Remove(ipcPath)
		}
	}()

	go func() {
		for {
			conn, err := ln.Accept()
			if err != nil {
				if ctx.Err() != nil {
					return
				}
				continue
			}
			go handleIPCConn(conn, nonce, onPair, onQuit)
		}
	}()

	return nil
}

func handleIPCConn(conn net.Conn, expectedNonce string, onPair func(uri string), onQuit func()) {
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(2 * time.Second))

	scanner := bufio.NewScanner(conn)
	scanner.Buffer(make([]byte, 0, 4096), 64*1024)
	if !scanner.Scan() {
		_, _ = conn.Write([]byte("ERR\n"))
		return
	}

	var cmd ipcCommand
	if err := json.Unmarshal(scanner.Bytes(), &cmd); err != nil {
		_, _ = conn.Write([]byte("ERR\n"))
		return
	}

	if len(cmd.Nonce) != len(expectedNonce) ||
		subtle.ConstantTimeCompare([]byte(cmd.Nonce), []byte(expectedNonce)) != 1 {
		_, _ = conn.Write([]byte("ERR\n"))
		return
	}

	switch cmd.Cmd {
	case "pair":
		if strings.TrimSpace(cmd.URI) == "" {
			_, _ = conn.Write([]byte("ERR\n"))
			return
		}
		_, _ = conn.Write([]byte("OK\n"))
		if onPair != nil {
			go onPair(cmd.URI)
		}
	case "quit":
		_, _ = conn.Write([]byte("OK\n"))
		if onQuit != nil {
			go onQuit()
		}
	default:
		_, _ = conn.Write([]byte("ERR\n"))
	}
}

func sendIPCCommand(cmd ipcCommand) bool {
	state, err := readIPCState(config.IPCFilePath())
	if err != nil {
		return false
	}
	cmd.Nonce = state.Nonce

	addr := fmt.Sprintf("127.0.0.1:%d", state.Port)
	conn, err := net.DialTimeout("tcp", addr, time.Second)
	if err != nil {
		return false
	}
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(2 * time.Second))

	payload, err := json.Marshal(cmd)
	if err != nil {
		return false
	}
	payload = append(payload, '\n')
	if _, err := conn.Write(payload); err != nil {
		return false
	}

	reader := bufio.NewReader(conn)
	resp, err := reader.ReadString('\n')
	if err != nil {
		return false
	}
	return strings.TrimSpace(resp) == "OK"
}

// SendPairToRunningInstance transmet une URI d'appairage à l'instance déjà active.
func SendPairToRunningInstance(uri string) bool {
	return sendIPCCommand(ipcCommand{Cmd: "pair", URI: uri})
}

// SendQuitToRunningInstance demande l'arrêt propre de l'instance active.
func SendQuitToRunningInstance() bool {
	return sendIPCCommand(ipcCommand{Cmd: "quit"})
}
