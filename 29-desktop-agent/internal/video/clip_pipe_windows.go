// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package video

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"sync"

	"golang.org/x/sys/windows"
)

type audioNamedPipe struct {
	path          string
	namePtr       *uint16
	handle        windows.Handle
	connectedCh   chan struct{}
	connectDoneCh chan struct{}
	closedCh      chan struct{}
	connectErr    error
	closeOnce     sync.Once
}

func newAudioNamedPipe() (*audioNamedPipe, error) {
	var rnd [8]byte
	if _, err := rand.Read(rnd[:]); err != nil {
		return nil, fmt.Errorf("failed to generate audio pipe name: %w", err)
	}
	pipePath := `\\.\pipe\echo-desktop-audio-` + hex.EncodeToString(rnd[:])
	namePtr, err := windows.UTF16PtrFromString(pipePath)
	if err != nil {
		return nil, fmt.Errorf("failed to convert audio pipe name to UTF-16: %w", err)
	}

	h, err := windows.CreateNamedPipe(
		namePtr,
		windows.PIPE_ACCESS_OUTBOUND,
		windows.PIPE_TYPE_BYTE|windows.PIPE_WAIT,
		1,
		65536,
		65536,
		0,
		nil,
	)
	if err != nil || h == windows.InvalidHandle {
		return nil, fmt.Errorf("CreateNamedPipe audio: %w", err)
	}

	p := &audioNamedPipe{
		path:          pipePath,
		namePtr:       namePtr,
		handle:        h,
		connectedCh:   make(chan struct{}),
		connectDoneCh: make(chan struct{}),
		closedCh:      make(chan struct{}),
	}

	go func() {
		defer close(p.connectDoneCh)
		if err := windows.ConnectNamedPipe(p.handle, nil); err != nil && !errors.Is(err, windows.ERROR_PIPE_CONNECTED) {
			p.connectErr = fmt.Errorf("ConnectNamedPipe audio: %w", err)
		}
		close(p.connectedCh)
	}()

	return p, nil
}

func (p *audioNamedPipe) Path() string {
	if p == nil {
		return ""
	}
	return p.path
}

func (p *audioNamedPipe) Write(data []byte) (int, error) {
	if p == nil {
		return 0, errors.New("nil audio named pipe")
	}
	select {
	case <-p.closedCh:
		return 0, errors.New("audio named pipe closed")
	case <-p.connectedCh:
	}
	if p.connectErr != nil {
		return 0, p.connectErr
	}

	written := 0
	for written < len(data) {
		select {
		case <-p.closedCh:
			return written, errors.New("audio named pipe closed")
		default:
		}
		var n uint32
		if err := windows.WriteFile(p.handle, data[written:], &n, nil); err != nil {
			return written, err
		}
		if n == 0 {
			return written, io.ErrShortWrite
		}
		written += int(n)
	}
	return written, nil
}

func (p *audioNamedPipe) Close() error {
	if p == nil {
		return nil
	}
	var closeErr error
	p.closeOnce.Do(func() {
		close(p.closedCh)

		select {
		case <-p.connectedCh:
		default:
			// Débloque ConnectNamedPipe si FFmpeg ne s'est pas encore connecté.
			if dummy, err := windows.CreateFile(
				p.namePtr,
				windows.GENERIC_READ,
				0,
				nil,
				windows.OPEN_EXISTING,
				0,
				0,
			); err == nil && dummy != windows.InvalidHandle {
				_ = windows.CloseHandle(dummy)
			}
		}

		<-p.connectDoneCh
		if p.handle != 0 && p.handle != windows.InvalidHandle {
			closeErr = windows.CloseHandle(p.handle)
			p.handle = windows.InvalidHandle
		}
	})
	return closeErr
}
