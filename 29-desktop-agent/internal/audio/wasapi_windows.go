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

// CaptureAudioWAV capture l'audio système Windows via WASAPI loopback et retourne un WAV mono 16 kHz.
func CaptureAudioWAV(ctx context.Context, durationSec int) ([]byte, int, error) {
	if durationSec < 1 {
		durationSec = 1
	} else if durationSec > config.CaptureAudioMaxSec {
		durationSec = config.CaptureAudioMaxSec
	}

	type result struct {
		wav []byte
		err error
	}
	resCh := make(chan result, 1)

	go func() {
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()

		if err := ole.CoInitializeEx(0, ole.COINIT_MULTITHREADED); err != nil {
			resCh <- result{err: fmt.Errorf("CoInitializeEx: %w", err)}
			return
		}
		defer ole.CoUninitialize()

		lb, err := openWASAPILoopback()
		if err != nil {
			resCh <- result{err: err}
			return
		}
		defer lb.close()

		var pcm []float32
		deadline := time.Now().Add(time.Duration(durationSec) * time.Second)
		ticker := time.NewTicker(10 * time.Millisecond)
		defer ticker.Stop()

		for time.Now().Before(deadline) {
			select {
			case <-ctx.Done():
				resCh <- result{err: ctx.Err()}
				return
			case <-ticker.C:
			}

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
					samples := lb.decodePacket(data, framesToRead, flags)
					pcm = append(pcm, samples...)
				}
				_ = lb.acc.ReleaseBuffer(framesToRead)
			}
		}

		mono16k := DownsampleAndMono16k(pcm, lb.sampleRate, lb.channels)
		targetSamples := durationSec * TargetSampleRate
		if len(mono16k) == 0 {
			mono16k = make([]int16, targetSamples)
		} else if len(mono16k) > targetSamples {
			mono16k = mono16k[:targetSamples]
		}
		resCh <- result{wav: EncodeWAVMono16k(mono16k)}
	}()

	select {
	case <-ctx.Done():
		return nil, durationSec, ctx.Err()
	case r := <-resCh:
		return r.wav, durationSec, r.err
	}
}

// LiveAudioStreamer diffuse l'audio loopback WASAPI encodé en WebM/Opus via ffmpeg.
type LiveAudioStreamer struct {
	cancel context.CancelFunc
	doneCh chan struct{}
}

// StartLiveAudio démarre le streaming audio continu préfixé par ChanAudio (0x02).
func StartLiveAudio(ctx context.Context, onChunk func([]byte)) (*LiveAudioStreamer, error) {
	ffmpegPath, err := exec.LookPath("ffmpeg")
	if err != nil {
		return nil, fmt.Errorf("ffmpeg requis pour le streaming audio Opus: %w", err)
	}

	runCtx, cancel := context.WithCancel(ctx)
	doneCh := make(chan struct{})
	initCh := make(chan error, 1)

	go func() {
		defer close(doneCh)
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()

		if err := ole.CoInitializeEx(0, ole.COINIT_MULTITHREADED); err != nil {
			initCh <- fmt.Errorf("CoInitializeEx: %w", err)
			return
		}
		defer ole.CoUninitialize()

		lb, err := openWASAPILoopback()
		if err != nil {
			initCh <- err
			return
		}
		defer lb.close()

		if lb.sampleRate <= 0 || lb.channels <= 0 {
			initCh <- errors.New("format audio WASAPI invalide")
			return
		}

		cmd := exec.CommandContext(
			runCtx,
			ffmpegPath,
			"-hide_banner",
			"-loglevel", "error",
			"-f", "f32le",
			"-ar", fmt.Sprintf("%d", lb.sampleRate),
			"-ac", fmt.Sprintf("%d", lb.channels),
			"-i", "pipe:0",
			"-c:a", "libopus",
			"-b:a", "64k",
			"-f", "webm",
			"-flush_packets", "1",
			"pipe:1",
		)
		cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}

		stdin, err := cmd.StdinPipe()
		if err != nil {
			initCh <- err
			return
		}
		stdout, err := cmd.StdoutPipe()
		if err != nil {
			_ = stdin.Close()
			initCh <- err
			return
		}
		if err := cmd.Start(); err != nil {
			_ = stdin.Close()
			initCh <- err
			return
		}
		initCh <- nil

		var wg sync.WaitGroup
		wg.Add(1)
		go func() {
			defer wg.Done()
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

		ticker := time.NewTicker(20 * time.Millisecond)
		defer ticker.Stop()
		silenceFrames := lb.sampleRate / 50 // 20 ms de silence f32le
		if silenceFrames < 1 {
			silenceFrames = 320
		}
		silenceBytes := make([]byte, silenceFrames*lb.channels*4)
		lastDataAt := time.Now()

		writeFloats := func(samples []float32) error {
			raw := make([]byte, len(samples)*4)
			for i, f := range samples {
				binary.LittleEndian.PutUint32(raw[i*4:i*4+4], math.Float32bits(f))
			}
			_, err := stdin.Write(raw)
			return err
		}

	loop:
		for {
			select {
			case <-runCtx.Done():
				break loop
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
					if err := writeFloats(samples); err != nil {
						_ = lb.acc.ReleaseBuffer(framesToRead)
						break loop
					}
				}
				_ = lb.acc.ReleaseBuffer(framesToRead)
			}

			if !gotPacket && time.Since(lastDataAt) >= 100*time.Millisecond {
				if _, err := stdin.Write(silenceBytes); err != nil {
					break loop
				}
				lastDataAt = time.Now()
			}
		}

		_ = stdin.Close()
		_ = cmd.Wait()
		wg.Wait()
	}()

	if err := <-initCh; err != nil {
		cancel()
		<-doneCh
		return nil, err
	}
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
