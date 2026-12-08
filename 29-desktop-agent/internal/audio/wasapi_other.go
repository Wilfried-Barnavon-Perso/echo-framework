// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package audio

import (
	"context"
	"errors"
)

var errAudioWindowsOnly = errors.New("capture audio WASAPI disponible uniquement sous Windows")

// LoopbackPCMStream est un stub hors Windows.
type LoopbackPCMStream struct{}

// StartLoopbackPCM n'est supporté que sous Windows.
func StartLoopbackPCM(_ context.Context, _ func([]byte) error) (*LoopbackPCMStream, int, int, error) {
	return nil, 0, 0, errAudioWindowsOnly
}

// Stop est sans effet hors Windows.
func (s *LoopbackPCMStream) Stop() {}

// LiveAudioStreamer est un stub hors Windows.
type LiveAudioStreamer struct{}

// StartLiveAudio n'est supporté que sous Windows.
func StartLiveAudio(_ context.Context, _ func([]byte)) (*LiveAudioStreamer, error) {
	return nil, errAudioWindowsOnly
}

// Stop est sans effet hors Windows.
func (s *LiveAudioStreamer) Stop() {}
