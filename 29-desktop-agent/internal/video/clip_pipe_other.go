// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package video

import "errors"

type audioNamedPipe struct{}

func newAudioNamedPipe() (*audioNamedPipe, error) {
	return nil, errors.New("audio named pipe is only supported on Windows")
}

func (p *audioNamedPipe) Path() string {
	return ""
}

func (p *audioNamedPipe) Write(_ []byte) (int, error) {
	return 0, errors.New("audio named pipe is only supported on Windows")
}

func (p *audioNamedPipe) Close() error {
	return nil
}
