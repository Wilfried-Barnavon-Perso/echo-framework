// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package audio

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"math"
	"os/exec"
	"runtime"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
	"unsafe"

	"github.com/go-ole/go-ole"
	"github.com/moutend/go-wca/pkg/wca"
	"golang.org/x/sys/windows"

	"echo-desktop-agent/internal/config"
	"echo-desktop-agent/internal/ffmpegbin"
)

const (
	waveFormatIEEEFloat       = 0x0003
	waveFormatExtensible      = 0xFFFE
	comSFalse                 = 0x00000001
	rpcEChangedMode           = 0x80010106
	audclntEDeviceInvalidated = 0x88890004
	silenceTickInterval       = 20 * time.Millisecond
	maxSilenceCatchupFrames   = 3
	ffmpegStderrMaxBytes      = 8 * 1024
	wasapiReopenAttempts      = 10
	wasapiReopenDelay         = 200 * time.Millisecond
)

type wasapiLoopback struct {
	mmde       *wca.IMMDeviceEnumerator
	mmd        *wca.IMMDevice
	ac         *wca.IAudioClient
	acc        *wca.IAudioCaptureClient
	wfx        *wca.WAVEFORMATEX
	sampleRate int
	channels   int
	bits       int
	isFloat    bool
}

func openWASAPILoopback() (*wasapiLoopback, error) {
	var mmde *wca.IMMDeviceEnumerator
	if err := wca.CoCreateInstance(
		wca.CLSID_MMDeviceEnumerator,
		0,
		wca.CLSCTX_ALL,
		wca.IID_IMMDeviceEnumerator,
		&mmde,
	); err != nil {
		return nil, fmt.Errorf("CoCreateInstance MMDeviceEnumerator: %w", err)
	}

	var mmd *wca.IMMDevice
	if err := mmde.GetDefaultAudioEndpoint(wca.ERender, wca.EConsole, &mmd); err != nil {
		if errMM := mmde.GetDefaultAudioEndpoint(wca.ERender, wca.EMultimedia, &mmd); errMM != nil {
			mmde.Release()
			return nil, fmt.Errorf("GetDefaultAudioEndpoint: %w", err)
		}
	}

	var ac *wca.IAudioClient
	if err := mmd.Activate(wca.IID_IAudioClient, wca.CLSCTX_ALL, nil, &ac); err != nil {
		mmd.Release()
		mmde.Release()
		return nil, fmt.Errorf("Activate IAudioClient: %w", err)
	}

	var wfx *wca.WAVEFORMATEX
	if err := ac.GetMixFormat(&wfx); err != nil || wfx == nil {
		ac.Release()
		mmd.Release()
		mmde.Release()
		return nil, fmt.Errorf("GetMixFormat: %w", err)
	}

	isFloat := wfx.WFormatTag == waveFormatIEEEFloat
	if wfx.WFormatTag == waveFormatExtensible && wfx.CbSize >= 22 {
		// WAVEFORMATEXTENSIBLE.SubFormat commence à l'offset 24 (Data1 = uint32 LE : 3 = IEEE_FLOAT, 1 = PCM)
		subData1 := *(*uint32)(unsafe.Add(unsafe.Pointer(wfx), 24))
		isFloat = subData1 == 3
	} else if wfx.WFormatTag != wca.WAVE_FORMAT_PCM && wfx.WBitsPerSample == 32 {
		isFloat = true
	}

	// Buffer loopback 1 seconde (10^7 unités de 100ns).
	if err := ac.Initialize(
		wca.AUDCLNT_SHAREMODE_SHARED,
		wca.AUDCLNT_STREAMFLAGS_LOOPBACK,
		10000000,
		0,
		wfx,
		nil,
	); err != nil {
		ole.CoTaskMemFree(uintptr(unsafe.Pointer(wfx)))
		ac.Release()
		mmd.Release()
		mmde.Release()
		return nil, fmt.Errorf("IAudioClient.Initialize loopback: %w", err)
	}

	var acc *wca.IAudioCaptureClient
	if err := ac.GetService(wca.IID_IAudioCaptureClient, &acc); err != nil {
		ole.CoTaskMemFree(uintptr(unsafe.Pointer(wfx)))
		ac.Release()
		mmd.Release()
		mmde.Release()
		return nil, fmt.Errorf("GetService IAudioCaptureClient: %w", err)
	}

	if err := ac.Start(); err != nil {
		acc.Release()
		ole.CoTaskMemFree(uintptr(unsafe.Pointer(wfx)))
		ac.Release()
		mmd.Release()
		mmde.Release()
		return nil, fmt.Errorf("IAudioClient.Start: %w", err)
	}

	return &wasapiLoopback{
		mmde:       mmde,
		mmd:        mmd,
		ac:         ac,
		acc:        acc,
		wfx:        wfx,
		sampleRate: int(wfx.NSamplesPerSec),
		channels:   int(wfx.NChannels),
		bits:       int(wfx.WBitsPerSample),
		isFloat:    isFloat,
	}, nil
}

func (l *wasapiLoopback) close() {
	if l.ac != nil {
		_ = l.ac.Stop()
	}
	if l.acc != nil {
		l.acc.Release()
	}
	if l.wfx != nil {
		ole.CoTaskMemFree(uintptr(unsafe.Pointer(l.wfx)))
	}
	if l.ac != nil {
		l.ac.Release()
	}
	if l.mmd != nil {
		l.mmd.Release()
	}
	if l.mmde != nil {
		l.mmde.Release()
	}
}

func (l *wasapiLoopback) decodePacket(data *byte, frames uint32, flags uint32) []float32 {
	totalSamples := int(frames) * l.channels
	if totalSamples <= 0 {
		return nil
	}
	if (flags&wca.AUDCLNT_BUFFERFLAGS_SILENT) != 0 || data == nil {
		return make([]float32, totalSamples)
	}

	bytesPerSample := l.bits / 8
	if bytesPerSample <= 0 {
		return make([]float32, totalSamples)
	}
	raw := unsafe.Slice(data, totalSamples*bytesPerSample)
	decoded := decodePCMSamples(raw, l.channels, l.bits, l.isFloat)
	if len(decoded) == 0 {
		return make([]float32, totalSamples)
	}
	return decoded
}

func initCOMForThread() (bool, error) {
	err := ole.CoInitializeEx(0, ole.COINIT_MULTITHREADED)
	if err == nil {
		return true, nil
	}
	var oleErr *ole.OleError
	if errors.As(err, &oleErr) {
		switch uint32(oleErr.Code()) {
		case comSFalse:
			// Déjà initialisé en MTA sur ce thread : décrément requis au exit.
			return true, nil
		case rpcEChangedMode:
			// Déjà initialisé en STA sur ce thread : COM utilisable sans CoUninitialize.
			return false, nil
		}
	}
	return false, fmt.Errorf("CoInitializeEx: %w", err)
}

func isDeviceInvalidated(err error) bool {
	var oleErr *ole.OleError
	if errors.As(err, &oleErr) {
		return uint32(oleErr.Code()) == audclntEDeviceInvalidated
	}
	return false
}

func reopenWASAPILoopback(ctx context.Context, expectedSR, expectedCh int) (*wasapiLoopback, error) {
	var lastErr error
	for attempt := 0; attempt < wasapiReopenAttempts; attempt++ {
		if attempt > 0 {
			timer := time.NewTimer(wasapiReopenDelay)
			select {
			case <-ctx.Done():
				timer.Stop()
				return nil, ctx.Err()
			case <-timer.C:
			}
		}
		newLB, err := openWASAPILoopback()
		if err != nil {
			lastErr = err
			continue
		}
		if newLB.sampleRate != expectedSR || newLB.channels != expectedCh {
			sr, ch := newLB.sampleRate, newLB.channels
			newLB.close()
			return nil, fmt.Errorf("WASAPI audio format changed (%dHz/%dch -> %dHz/%dch)", expectedSR, expectedCh, sr, ch)
		}
		return newLB, nil
	}
	return nil, fmt.Errorf("WASAPI device invalidated and reopen failed: %w", lastErr)
}

// LoopbackPCMStream gère le flux continu d'échantillons PCM float32 (f32le) capturé via WASAPI loopback.
type LoopbackPCMStream struct {
	cancel context.CancelFunc
	doneCh chan struct{}
	mu     sync.Mutex
	err    error
}

func (s *LoopbackPCMStream) setErr(err error) {
	if err == nil {
		return
	}
	s.mu.Lock()
	if s.err == nil {
		s.err = err
	}
	s.mu.Unlock()
}

// Done retourne un canal fermé lorsque la capture PCM WASAPI se termine.
func (s *LoopbackPCMStream) Done() <-chan struct{} {
	if s == nil {
		return nil
	}
	return s.doneCh
}

// Err retourne l'erreur éventuelle ayant interrompu la capture PCM WASAPI.
func (s *LoopbackPCMStream) Err() error {
	if s == nil {
		return nil
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.err
}

// StartLoopbackPCM démarre la capture WASAPI loopback et invoque onPCM avec des tampons f32le.
func StartLoopbackPCM(ctx context.Context, onPCM func(pcmBytes []byte) error) (*LoopbackPCMStream, int, int, error) {
	if onPCM == nil {
		return nil, 0, 0, errors.New("onPCM callback required")
	}

	runCtx, cancel := context.WithCancel(ctx)
	doneCh := make(chan struct{})
	stream := &LoopbackPCMStream{cancel: cancel, doneCh: doneCh}
	type initResult struct {
		sampleRate int
		channels   int
		err        error
	}
	initCh := make(chan initResult, 1)

	go func() {
		var loopErr error
		defer func() {
			if loopErr != nil && runCtx.Err() == nil {
				stream.setErr(loopErr)
			}
			close(doneCh)
		}()
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()

		needUninit, err := initCOMForThread()
		if err != nil {
			initCh <- initResult{err: err}
			return
		}
		if needUninit {
			defer ole.CoUninitialize()
		}

		lb, err := openWASAPILoopback()
		if err != nil {
			initCh <- initResult{err: err}
			return
		}
		defer func() {
			if lb != nil {
				lb.close()
			}
		}()

		if lb.sampleRate <= 0 || lb.channels <= 0 {
			initCh <- initResult{err: errors.New("invalid WASAPI audio format")}
			return
		}

		expectedSR := lb.sampleRate
		expectedCh := lb.channels

		initCh <- initResult{
			sampleRate: expectedSR,
			channels:   expectedCh,
		}

		ticker := time.NewTicker(silenceTickInterval)
		defer ticker.Stop()

		silenceFrames := expectedSR / 50 // 20 ms de silence f32le
		if silenceFrames < 1 {
			silenceFrames = 320
		}
		silenceBytes := make([]byte, silenceFrames*expectedCh*4)
		nextSilenceAt := time.Now().Add(silenceTickInterval)

		for {
			select {
			case <-runCtx.Done():
				return
			case <-ticker.C:
			}

			gotPacket := false
			for {
				var packetLen uint32
				if err := lb.acc.GetNextPacketSize(&packetLen); err != nil {
					if isDeviceInvalidated(err) {
						lb.close()
						lb = nil
						newLB, reopenErr := reopenWASAPILoopback(runCtx, expectedSR, expectedCh)
						if reopenErr != nil {
							loopErr = reopenErr
							return
						}
						lb = newLB
						nextSilenceAt = time.Now().Add(silenceTickInterval)
					}
					break
				}
				if packetLen == 0 {
					break
				}
				var data *byte
				var framesToRead uint32
				var flags uint32
				if err := lb.acc.GetBuffer(&data, &framesToRead, &flags, nil, nil); err != nil {
					if isDeviceInvalidated(err) {
						lb.close()
						lb = nil
						newLB, reopenErr := reopenWASAPILoopback(runCtx, expectedSR, expectedCh)
						if reopenErr != nil {
							loopErr = reopenErr
							return
						}
						lb = newLB
						nextSilenceAt = time.Now().Add(silenceTickInterval)
					}
					break
				}
				if framesToRead > 0 {
					gotPacket = true
					nextSilenceAt = time.Now().Add(silenceTickInterval)
					samples := lb.decodePacket(data, framesToRead, flags)
					_ = lb.acc.ReleaseBuffer(framesToRead)

					raw := make([]byte, len(samples)*4)
					for i, f := range samples {
						binary.LittleEndian.PutUint32(raw[i*4:i*4+4], math.Float32bits(f))
					}
					if err := onPCM(raw); err != nil {
						loopErr = err
						return
					}
				} else {
					_ = lb.acc.ReleaseBuffer(framesToRead)
				}
			}

			if !gotPacket {
				now := time.Now()
				sent := 0
				for !now.Before(nextSilenceAt) && sent < maxSilenceCatchupFrames {
					if err := onPCM(silenceBytes); err != nil {
						loopErr = err
						return
					}
					nextSilenceAt = nextSilenceAt.Add(silenceTickInterval)
					sent++
				}
				if sent == maxSilenceCatchupFrames && !now.Before(nextSilenceAt) {
					nextSilenceAt = now.Add(silenceTickInterval)
				}
			}
		}
	}()

	res := <-initCh
	if res.err != nil {
		cancel()
		<-doneCh
		return nil, 0, 0, res.err
	}
	return stream, res.sampleRate, res.channels, nil
}

// Stop interrompt proprement la capture PCM WASAPI et attend la fin de la goroutine COM.
func (s *LoopbackPCMStream) Stop() {
	if s == nil {
		return
	}
	if s.cancel != nil {
		s.cancel()
	}
	if s.doneCh != nil {
		<-s.doneCh
	}
}

// LiveAudioStreamer diffuse l'audio loopback WASAPI encodé en WebM/Opus via ffmpeg.
type LiveAudioStreamer struct {
	cancel  context.CancelFunc
	doneCh  chan struct{}
	stopped atomic.Bool
	mu      sync.Mutex
	err     error
}

func (s *LiveAudioStreamer) setErr(err error) {
	if err == nil {
		return
	}
	s.mu.Lock()
	if s.err == nil {
		s.err = err
	}
	s.mu.Unlock()
}

// Done retourne un canal fermé à la terminaison complète du flux audio live.
func (s *LiveAudioStreamer) Done() <-chan struct{} {
	if s == nil {
		return nil
	}
	return s.doneCh
}

// Err retourne l'erreur éventuelle ayant interrompu le flux audio live.
func (s *LiveAudioStreamer) Err() error {
	if s == nil {
		return nil
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.err
}

// StartLiveAudio démarre le streaming audio continu préfixé par ChanAudio (0x02).
func StartLiveAudio(ctx context.Context, onChunk func([]byte)) (*LiveAudioStreamer, error) {
	ffmpegPath, err := ffmpegbin.FindFFmpeg()
	if err != nil {
		return nil, fmt.Errorf("ffmpeg required for Opus audio streaming: %w", err)
	}

	runCtx, cancel := context.WithCancel(ctx)
	pcmCh := make(chan []byte, 64)

	pcmStream, sampleRate, channels, err := StartLoopbackPCM(runCtx, func(pcmBytes []byte) error {
		if len(pcmBytes) == 0 {
			return nil
		}
		cp := append([]byte(nil), pcmBytes...)
		select {
		case pcmCh <- cp:
			return nil
		case <-runCtx.Done():
			return runCtx.Err()
		}
	})
	if err != nil {
		cancel()
		return nil, err
	}

	cmd := exec.Command(
		ffmpegPath,
		"-hide_banner",
		"-loglevel", "error",
		"-fflags", "+nobuffer",
		"-probesize", "32",
		"-analyzeduration", "0",
		"-f", "f32le",
		"-ar", fmt.Sprintf("%d", sampleRate),
		"-ac", fmt.Sprintf("%d", channels),
		"-i", "pipe:0",
		"-ar", "48000",
		"-ac", "2",
		"-c:a", "libopus",
		"-b:a", "64k",
		"-application", "lowdelay",
		"-frame_duration", "20",
		"-f", "webm",
		"-live", "1",
		"-cluster_time_limit", "100",
		"-flush_packets", "1",
		"pipe:1",
	)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}
	stderrBuf := newBoundedBuffer(ffmpegStderrMaxBytes)
	cmd.Stderr = stderrBuf

	stdin, err := cmd.StdinPipe()
	if err != nil {
		cancel()
		pcmStream.Stop()
		return nil, err
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		_ = stdin.Close()
		cancel()
		pcmStream.Stop()
		return nil, err
	}
	if err := cmd.Start(); err != nil {
		_ = stdin.Close()
		_ = stdout.Close()
		cancel()
		pcmStream.Stop()
		return nil, err
	}

	doneCh := make(chan struct{})
	streamer := &LiveAudioStreamer{cancel: cancel, doneCh: doneCh}
	var closeStdinOnce sync.Once
	closeStdin := func() {
		closeStdinOnce.Do(func() {
			_ = stdin.Close()
		})
	}

	var ioWG sync.WaitGroup
	ioWG.Add(2)

	// Surveillance d'un arrêt prématuré de la capture WASAPI (changement de format ou perte périphérique).
	go func() {
		select {
		case <-pcmStream.Done():
			if pErr := pcmStream.Err(); pErr != nil {
				streamer.setErr(pErr)
			} else if !streamer.stopped.Load() && ctx.Err() == nil {
				streamer.setErr(errors.New("WASAPI loopback stream ended unexpectedly"))
			}
			cancel()
		case <-runCtx.Done():
		}
	}()

	// Lecture stdout WebM/Opus -> onChunk préfixé par ChanAudio (stdout fermé par cmd.Wait() après ioWG).
	go func() {
		defer ioWG.Done()
		buf := make([]byte, 16*1024)
		for {
			n, readErr := stdout.Read(buf)
			if n > 0 && onChunk != nil {
				pkt := make([]byte, 1+n)
				pkt[0] = config.ChanAudio
				copy(pkt[1:], buf[:n])
				onChunk(pkt)
			}
			if readErr != nil {
				if readErr != io.EOF && !streamer.stopped.Load() && ctx.Err() == nil {
					streamer.setErr(fmt.Errorf("ffmpeg stdout read: %w", readErr))
				}
				cancel()
				return
			}
		}
	}()

	// Écriture PCM f32le -> stdin FFmpeg.
	go func() {
		defer ioWG.Done()
		defer closeStdin()
		for {
			select {
			case <-runCtx.Done():
				return
			case raw := <-pcmCh:
				if _, writeErr := stdin.Write(raw); writeErr != nil {
					if !streamer.stopped.Load() && ctx.Err() == nil {
						streamer.setErr(fmt.Errorf("ffmpeg stdin write: %w", writeErr))
					}
					cancel()
					return
				}
			}
		}
	}()

	go func() {
		defer close(doneCh)
		<-runCtx.Done()
		pcmStream.Stop()
		closeStdin()

		ioDone := make(chan struct{})
		go func() {
			ioWG.Wait()
			close(ioDone)
		}()

		select {
		case <-ioDone:
		case <-time.After(2 * time.Second):
			if cmd.Process != nil {
				_ = cmd.Process.Kill()
			}
			<-ioDone
		}

		waitErr := cmd.Wait()
		if !streamer.stopped.Load() && ctx.Err() == nil {
			if waitErr != nil {
				if errMsg := stderrBuf.String(); errMsg != "" {
					streamer.setErr(fmt.Errorf("ffmpeg audio exited: %w (%s)", waitErr, errMsg))
				} else {
					streamer.setErr(fmt.Errorf("ffmpeg audio exited: %w", waitErr))
				}
			} else if streamer.Err() == nil {
				streamer.setErr(errors.New("ffmpeg audio exited unexpectedly"))
			}
		}
	}()

	return streamer, nil
}

// Stop interrompt proprement la capture audio live.
func (s *LiveAudioStreamer) Stop() {
	if s == nil {
		return
	}
	s.stopped.Store(true)
	if s.cancel != nil {
		s.cancel()
	}
	if s.doneCh != nil {
		<-s.doneCh
	}
}
