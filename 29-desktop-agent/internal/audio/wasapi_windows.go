// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package audio

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"math"
	"os/exec"
	"runtime"
	"sync"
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
	waveFormatIEEEFloat  = 0x0003
	waveFormatExtensible = 0xFFFE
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
		mmde.Release()
		return nil, fmt.Errorf("GetDefaultAudioEndpoint: %w", err)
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
	out := make([]float32, totalSamples)
	if (flags&wca.AUDCLNT_BUFFERFLAGS_SILENT) != 0 || data == nil {
		return out
	}

	bytesPerSample := l.bits / 8
	if bytesPerSample <= 0 {
		return out
	}
	raw := unsafe.Slice(data, totalSamples*bytesPerSample)
	if l.isFloat && l.bits == 32 {
		for i := 0; i < totalSamples; i++ {
			bits := binary.LittleEndian.Uint32(raw[i*4 : i*4+4])
			out[i] = math.Float32frombits(bits)
		}
		return out
	}
	if l.bits == 16 {
		for i := 0; i < totalSamples; i++ {
			s := int16(binary.LittleEndian.Uint16(raw[i*2 : i*2+2]))
			out[i] = float32(s) / 32768.0
		}
		return out
	}
	if l.bits == 32 {
		for i := 0; i < totalSamples; i++ {
			s := int32(binary.LittleEndian.Uint32(raw[i*4 : i*4+4]))
			out[i] = float32(float64(s) / 2147483648.0)
		}
	}
	return out
}

// LoopbackPCMStream gère le flux continu d'échantillons PCM float32 (f32le) capturé via WASAPI loopback.
type LoopbackPCMStream struct {
	cancel context.CancelFunc
	doneCh chan struct{}
}

// StartLoopbackPCM démarre la capture WASAPI loopback et invoque onPCM avec des tampons f32le.
func StartLoopbackPCM(ctx context.Context, onPCM func(pcmBytes []byte) error) (*LoopbackPCMStream, int, int, error) {
	if onPCM == nil {
		return nil, 0, 0, errors.New("callback onPCM requis")
	}

	runCtx, cancel := context.WithCancel(ctx)
	doneCh := make(chan struct{})
	type initResult struct {
		sampleRate int
		channels   int
		err        error
	}
	initCh := make(chan initResult, 1)

	go func() {
		defer close(doneCh)
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()

		if err := ole.CoInitializeEx(0, ole.COINIT_MULTITHREADED); err != nil {
			initCh <- initResult{err: fmt.Errorf("CoInitializeEx: %w", err)}
			return
		}
		defer ole.CoUninitialize()

		lb, err := openWASAPILoopback()
		if err != nil {
			initCh <- initResult{err: err}
			return
		}
		defer lb.close()

		if lb.sampleRate <= 0 || lb.channels <= 0 {
			initCh <- initResult{err: errors.New("format audio WASAPI invalide")}
			return
		}

		initCh <- initResult{
			sampleRate: lb.sampleRate,
			channels:   lb.channels,
		}

		ticker := time.NewTicker(20 * time.Millisecond)
		defer ticker.Stop()

		silenceFrames := lb.sampleRate / 50 // 20 ms de silence f32le
		if silenceFrames < 1 {
			silenceFrames = 320
		}
		silenceBytes := make([]byte, silenceFrames*lb.channels*4)
		lastDataAt := time.Now()

		for {
			select {
			case <-runCtx.Done():
				return
			case <-ticker.C:
			}

			gotPacket := false
			for {
				var packetLen uint32
				if err := lb.acc.GetNextPacketSize(&packetLen); err != nil || packetLen == 0 {
					break
				}
				var data *byte
				var framesToRead uint32
				var flags uint32
				if err := lb.acc.GetBuffer(&data, &framesToRead, &flags, nil, nil); err != nil {
					break
				}
				if framesToRead > 0 {
					gotPacket = true
					lastDataAt = time.Now()
					samples := lb.decodePacket(data, framesToRead, flags)
					_ = lb.acc.ReleaseBuffer(framesToRead)

					raw := make([]byte, len(samples)*4)
					for i, f := range samples {
						binary.LittleEndian.PutUint32(raw[i*4:i*4+4], math.Float32bits(f))
					}
					if err := onPCM(raw); err != nil {
						return
					}
				} else {
					_ = lb.acc.ReleaseBuffer(framesToRead)
				}
			}

			if !gotPacket && time.Since(lastDataAt) >= 20*time.Millisecond {
				if err := onPCM(silenceBytes); err != nil {
					return
				}
				lastDataAt = time.Now()
			}
		}
	}()

	res := <-initCh
	if res.err != nil {
		cancel()
		<-doneCh
		return nil, 0, 0, res.err
	}
	return &LoopbackPCMStream{cancel: cancel, doneCh: doneCh}, res.sampleRate, res.channels, nil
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
	cancel context.CancelFunc
	doneCh chan struct{}
}

// StartLiveAudio démarre le streaming audio continu préfixé par ChanAudio (0x02).
func StartLiveAudio(ctx context.Context, onChunk func([]byte)) (*LiveAudioStreamer, error) {
	ffmpegPath, err := ffmpegbin.FindFFmpeg()
	if err != nil {
		return nil, fmt.Errorf("ffmpeg requis pour le streaming audio Opus: %w", err)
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

	cmd := exec.CommandContext(
		runCtx,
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
		cancel()
		pcmStream.Stop()
		return nil, err
	}

	doneCh := make(chan struct{})
	var closeStdinOnce sync.Once
	closeStdin := func() {
		closeStdinOnce.Do(func() {
			_ = stdin.Close()
		})
	}

	var ioWG sync.WaitGroup
	ioWG.Add(2)

	// Lecture stdout WebM/Opus -> onChunk préfixé par ChanAudio.
	go func() {
		defer ioWG.Done()
		defer stdout.Close()
		buf := make([]byte, 16*1024)
		for {
			n, err := stdout.Read(buf)
			if n > 0 && onChunk != nil {
				pkt := make([]byte, 1+n)
				pkt[0] = config.ChanAudio
				copy(pkt[1:], buf[:n])
				onChunk(pkt)
			}
			if err != nil {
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
				if _, err := stdin.Write(raw); err != nil {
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
		if cmd.Process != nil {
			waitDone := make(chan struct{})
			go func() {
				_ = cmd.Wait()
				close(waitDone)
			}()
			select {
			case <-waitDone:
			case <-time.After(2 * time.Second):
				_ = cmd.Process.Kill()
				<-waitDone
			}
		}
		ioWG.Wait()
	}()

	return &LiveAudioStreamer{cancel: cancel, doneCh: doneCh}, nil
}

// Stop interrompt proprement la capture audio live.
func (s *LiveAudioStreamer) Stop() {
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
