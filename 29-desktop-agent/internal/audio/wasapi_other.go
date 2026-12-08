// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package audio

import (
	"context"
	"errors"
)

var errAudioWindowsOnly = errors.New("capture audio WASAPI disponible uniquement sous Windows")

// LiveAudioStreamer est un stub hors Windows.
type LiveAudioStreamer struct{}

// CaptureAudioWAV n'est supporté que sous Windows.
func CaptureAudioWAV(_ context.Context, _ int) ([]byte, int, error) {
	return nil, 0, errAudioWindowsOnly
}

// StartLiveAudio n'est supporté que sous Windows.
func StartLiveAudio(_ context.Context, _ func([]byte)) (*LiveAudioStreamer, error) {
	return nil, errAudioWindowsOnly
}

// Stop est sans effet hors Windows.
func (s *LiveAudioStreamer) Stop() {}
