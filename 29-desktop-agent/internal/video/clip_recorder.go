// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package video

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"image"
	"io"
	"math"
	"os/exec"
	"strconv"
	"sync"
	"time"

	"echo-desktop-agent/internal/audio"
	"echo-desktop-agent/internal/capture"
	"echo-desktop-agent/internal/config"
	"echo-desktop-agent/internal/ffmpegbin"
)

// ClipResult contient le clip MP4 fragmenté capturé en RAM et ses métadonnées.
type ClipResult struct {
	Data            []byte
	DurationSec     float64
	FPS             float64
	AudioIncluded   bool
	TruncatedBySize bool
}

// ClampObserveFPS borne le FPS dans [ObserveMinFPS, ObserveMaxFPS] arrondi à 2 décimales.
func ClampObserveFPS(fps float64) float64 {
	if math.IsNaN(fps) || math.IsInf(fps, 0) || fps <= 0 {
		return config.ObserveDefaultFPS
	}
	if fps < config.ObserveMinFPS {
		fps = config.ObserveMinFPS
	} else if fps > config.ObserveMaxFPS {
		fps = config.ObserveMaxFPS
	}
	return math.Round(fps*100) / 100
}

// ClampObserveDuration borne la durée dans [ObserveMinDurationSec, ObserveMaxDurationSec] (ou [0, ObserveMaxDurationSec] si allowZero).
func ClampObserveDuration(dur float64, allowZero bool) float64 {
	if math.IsNaN(dur) || math.IsInf(dur, 0) {
		if allowZero {
			return 0.0
		}
		return config.ObserveDefaultDurationSec
	}
	if allowZero {
		if dur <= 0 {
			return 0.0
		}
		if dur > config.ObserveMaxDurationSec {
			return config.ObserveMaxDurationSec
		}
		return dur
	}
	if dur <= 0 {
		return config.ObserveDefaultDurationSec
	}
	if dur < config.ObserveMinDurationSec {
		return config.ObserveMinDurationSec
	}
	if dur > config.ObserveMaxDurationSec {
		return config.ObserveMaxDurationSec
	}
	return dur
}

// PackClipChunk construit une trame binaire ChanClip (0x03) :
// [0]=0x03, [1..32]=reqID ASCII fixe 32 octets, [33..36]=seq BE uint32, [37..N]=payload.
func PackClipChunk(reqID string, seq uint32, payload []byte) []byte {
	pkt := make([]byte, 37+len(payload))
	pkt[0] = config.ChanClip
	copy(pkt[1:33], reqID)
	binary.BigEndian.PutUint32(pkt[33:37], seq)
	copy(pkt[37:], payload)
	return pkt
}

func readBMFFBox(r io.Reader) (string, []byte, error) {
	var hdr [8]byte
	if _, err := io.ReadFull(r, hdr[:]); err != nil {
		return "", nil, err
	}
	size32 := binary.BigEndian.Uint32(hdr[0:4])
	boxType := string(hdr[4:8])

	if size32 == 1 {
		var ext [8]byte
		if _, err := io.ReadFull(r, ext[:]); err != nil {
			return "", nil, err
		}
		size64 := binary.BigEndian.Uint64(ext[:])
		if size64 < 16 {
			return "", nil, fmt.Errorf("taille boîte BMFF 64-bit invalide (%d)", size64)
		}
		maxInt := uint64(^uint(0) >> 1)
		if size64 > maxInt {
			return "", nil, fmt.Errorf("boîte BMFF 64-bit trop volumineuse (%d)", size64)
		}
		box := make([]byte, int(size64))
		copy(box[0:8], hdr[:])
		copy(box[8:16], ext[:])
		if _, err := io.ReadFull(r, box[16:]); err != nil {
			return "", nil, err
		}
		return boxType, box, nil
	}

	if size32 < 8 {
		return "", nil, fmt.Errorf("taille boîte BMFF invalide (%d)", size32)
	}

	box := make([]byte, int(size32))
	copy(box[0:8], hdr[:])
	if _, err := io.ReadFull(r, box[8:]); err != nil {
		return "", nil, err
	}
	return boxType, box, nil
}

// readCappedFMP4 lit un flux ISO BMFF fMP4 en conservant les en-têtes et chaque paire complète (moof+mdat)
// dans la limite maxBytes. Au dépassement, onCapReached est invoqué et le reste du flux est drainé.
func readCappedFMP4(r io.Reader, maxBytes int, onCapReached func()) ([]byte, bool, error) {
	var out bytes.Buffer
	var pendingMoof []byte

	drainAndCap := func() ([]byte, bool, error) {
		if onCapReached != nil {
			onCapReached()
		}
		_, _ = io.Copy(io.Discard, r)
		return append([]byte(nil), out.Bytes()...), true, nil
	}

	for {
		boxType, box, err := readBMFFBox(r)
		if err != nil {
			if errors.Is(err, io.EOF) {
				return append([]byte(nil), out.Bytes()...), false, nil
			}
			return append([]byte(nil), out.Bytes()...), false, err
		}

		if pendingMoof != nil {
			if boxType == "mdat" {
				pairLen := len(pendingMoof) + len(box)
				if maxBytes > 0 && out.Len()+pairLen > maxBytes {
					pendingMoof = nil
					return drainAndCap()
				}
				out.Write(pendingMoof)
				out.Write(box)
				pendingMoof = nil
				continue
			}

			// Boîte inattendue après moof : on tente de conserver le moof seul s'il tient dans le budget.
			if maxBytes > 0 && out.Len()+len(pendingMoof) > maxBytes {
				pendingMoof = nil
				return drainAndCap()
			}
			out.Write(pendingMoof)
			pendingMoof = nil
		}

		if boxType == "moof" {
			pendingMoof = box
			continue
		}

		if maxBytes > 0 && out.Len()+len(box) > maxBytes {
			return drainAndCap()
		}
		out.Write(box)
	}
}

// ClipRecorder enregistre un clip fMP4 (H.264 + AAC optionnel) intégralement en RAM.
type ClipRecorder struct {
	captureFn func() (*image.RGBA, error)
	fps       float64
	maxDurSec float64
	startedAt time.Time

	width  int
	height int
	rowBuf []byte

	ctx    context.Context
	cancel context.CancelFunc

	cmd           *exec.Cmd
	stdin         io.WriteCloser
	closeStdin    sync.Once
	audioPipe     *audioNamedPipe
	pcmStream     *audio.LoopbackPCMStream
	audioIncluded bool
	audioStopCh   chan struct{}
	audioStopOnce sync.Once
	audioWriterWG sync.WaitGroup

	stopCapCh   chan struct{}
	stopCapOnce sync.Once
	capDoneCh   chan struct{}

	capReachedCh   chan struct{}
	capReachedOnce sync.Once

	fmp4DoneCh    chan struct{}
	cmdWaitDoneCh chan struct{}

	mu          sync.Mutex
	aborted     bool
	stopped     bool
	fmp4Bytes   []byte
	fmp4Trunc   bool
	fmp4Err     error
	cmdWaitErr  error
	audioClosed bool
}

func startClipRecorder(
	ctx context.Context,
	captureFn func() (*image.RGBA, error),
	fps float64,
	includeAudio bool,
	maxDurationSec float64,
) (*ClipRecorder, error) {
	if captureFn == nil {
		return nil, errors.New("captureFn requis")
	}

	ffmpegPath, err := ffmpegbin.FindFFmpeg()
	if err != nil {
		return nil, fmt.Errorf("ffmpeg requis pour l'enregistrement clip: %w", err)
	}

	img0, err := captureFn()
	if err != nil || img0 == nil {
		if err == nil {
			err = errors.New("image initiale vide")
		}
		return nil, fmt.Errorf("capture initiale clip: %w", err)
	}

	resized0 := capture.ResizeMaxDim(img0, 1280)
	b0 := resized0.Bounds()
	w := b0.Dx() &^ 1
	h := b0.Dy() &^ 1
	if w < 2 || h < 2 {
		return nil, errors.New("dimensions vidéo clip invalides")
	}

	clampedFPS := ClampObserveFPS(fps)
	clampedMaxDur := ClampObserveDuration(maxDurationSec, true)

	runCtx, cancel := context.WithCancel(ctx)
	r := &ClipRecorder{
		captureFn:     captureFn,
		fps:           clampedFPS,
		maxDurSec:     clampedMaxDur,
		startedAt:     time.Now(),
		width:         w,
		height:        h,
		rowBuf:        make([]byte, w*h*4),
		ctx:           runCtx,
		cancel:        cancel,
		stopCapCh:     make(chan struct{}),
		capDoneCh:     make(chan struct{}),
		capReachedCh:  make(chan struct{}),
		fmp4DoneCh:    make(chan struct{}),
		cmdWaitDoneCh: make(chan struct{}),
		audioStopCh:   make(chan struct{}),
	}

	var sampleRate, channels int
	var audioCh chan []byte
	if includeAudio {
		pipe, pipeErr := newAudioNamedPipe()
		if pipeErr == nil {
			audioCh = make(chan []byte, 64)
			pcmStream, sr, ch, pcmErr := audio.StartLoopbackPCM(runCtx, func(pcmBytes []byte) error {
				if len(pcmBytes) == 0 {
					return nil
				}
				cp := append([]byte(nil), pcmBytes...)
				select {
				case audioCh <- cp:
					return nil
				case <-r.audioStopCh:
					return errors.New("flux audio arrêté")
				case <-runCtx.Done():
					return runCtx.Err()
				}
			})
			if pcmErr == nil {
				r.audioPipe = pipe
				r.pcmStream = pcmStream
				r.audioIncluded = true
				sampleRate = sr
				channels = ch
			} else {
				_ = pipe.Close()
				audioCh = nil
			}
		}
	}

	gop := int(math.Ceil(clampedFPS * 2.0))
	if gop < 1 {
		gop = 1
	}

	args := []string{
		"-hide_banner",
		"-loglevel", "error",
		"-f", "rawvideo",
		"-pix_fmt", "rgba",
		"-s", fmt.Sprintf("%dx%d", w, h),
		"-r", strconv.FormatFloat(clampedFPS, 'f', 2, 64),
		"-i", "pipe:0",
	}
	if r.audioIncluded {
		args = append(args,
			"-f", "f32le",
			"-ar", fmt.Sprintf("%d", sampleRate),
			"-ac", fmt.Sprintf("%d", channels),
			"-i", r.audioPipe.Path(),
			"-map", "0:v:0",
			"-map", "1:a:0",
			"-c:a", "aac",
			"-b:a", "64k",
			"-ac", "1",
			"-ar", "24000",
		)
	} else {
		args = append(args, "-an")
	}
	args = append(args,
		"-c:v", "libx264",
		"-preset", "ultrafast",
		"-crf", "26",
		"-pix_fmt", "yuv420p",
		"-g", fmt.Sprintf("%d", gop),
		"-f", "mp4",
		"-movflags", "frag_keyframe+empty_moov+default_base_moof",
		"pipe:1",
	)

	cmd := exec.CommandContext(runCtx, ffmpegPath, args...)
	configureHiddenCmd(cmd)

	stdin, err := cmd.StdinPipe()
	if err != nil {
		r.cleanupStartFailure()
		return nil, err
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		_ = stdin.Close()
		r.cleanupStartFailure()
		return nil, err
	}
	var stderrBuf bytes.Buffer
	cmd.Stderr = &stderrBuf

	if err := cmd.Start(); err != nil {
		_ = stdin.Close()
		r.cleanupStartFailure()
		return nil, fmt.Errorf("démarrage ffmpeg clip: %w", err)
	}
	r.cmd = cmd
	r.stdin = stdin

	if r.audioIncluded && audioCh != nil {
		r.audioWriterWG.Add(1)
		go func() {
			defer r.audioWriterWG.Done()
			defer r.closeAudioPipe()
			for {
				select {
				case <-r.audioStopCh:
					return
				case <-runCtx.Done():
					return
				case pcm := <-audioCh:
					if _, err := r.audioPipe.Write(pcm); err != nil {
						return
					}
				}
			}
		}()
	}

	// Lecteur fMP4 en RAM borné à ClipMaxBytes.
	go func() {
		defer close(r.fmp4DoneCh)
		defer stdout.Close()
		data, trunc, readErr := readCappedFMP4(stdout, config.ClipMaxBytes, func() {
			r.capReachedOnce.Do(func() {
				close(r.capReachedCh)
			})
			r.signalStopCapture()
		})
		r.mu.Lock()
		r.fmp4Bytes = data
		r.fmp4Trunc = trunc
		if readErr != nil {
			r.fmp4Err = readErr
		}
		r.mu.Unlock()
	}()

	// Attente terminaison FFmpeg.
	go func() {
		defer close(r.cmdWaitDoneCh)
		waitErr := cmd.Wait()
		r.mu.Lock()
		if waitErr != nil && stderrBuf.Len() > 0 {
			r.cmdWaitErr = fmt.Errorf("%w (%s)", waitErr, stderrBuf.String())
		} else {
			r.cmdWaitErr = waitErr
		}
		r.mu.Unlock()
	}()

	// Écriture immédiate de la frame t=0 puis boucle périodique.
	firstRGBA := r.extractFrameBytes(resized0)
	if _, err := r.stdin.Write(firstRGBA); err != nil {
		r.Abort()
		return nil, fmt.Errorf("écriture frame initiale clip: %w", err)
	}

	go r.captureLoop()

	if clampedMaxDur > 0 {
		go func() {
			timer := time.NewTimer(time.Duration(clampedMaxDur * float64(time.Second)))
			defer timer.Stop()
			select {
			case <-timer.C:
				r.signalStopCapture()
			case <-r.stopCapCh:
			case <-runCtx.Done():
			}
		}()
	}

	return r, nil
}

func (r *ClipRecorder) cleanupStartFailure() {
	r.signalAudioStop()
	if r.pcmStream != nil {
		r.pcmStream.Stop()
	}
	r.closeAudioPipe()
	r.cancel()
}

func (r *ClipRecorder) signalStopCapture() {
	r.stopCapOnce.Do(func() {
		close(r.stopCapCh)
	})
}

func (r *ClipRecorder) signalAudioStop() {
	r.audioStopOnce.Do(func() {
		close(r.audioStopCh)
	})
}

func (r *ClipRecorder) closeVideoStdin() {
	r.closeStdin.Do(func() {
		if r.stdin != nil {
			_ = r.stdin.Close()
		}
	})
}

func (r *ClipRecorder) closeAudioPipe() {
	r.mu.Lock()
	if r.audioClosed {
		r.mu.Unlock()
		return
	}
	r.audioClosed = true
	pipe := r.audioPipe
	r.mu.Unlock()
	if pipe != nil {
		_ = pipe.Close()
	}
}

func (r *ClipRecorder) extractFrameBytes(img *image.RGBA) []byte {
	resized := capture.ResizeMaxDim(img, 1280)
	b := resized.Bounds()
	w, h := r.width, r.height
	if resized.Stride == w*4 && b.Min.X == 0 && b.Min.Y == 0 && b.Dx() == w && b.Dy() == h && len(resized.Pix) >= w*h*4 {
		cp := make([]byte, w*h*4)
		copy(cp, resized.Pix[:w*h*4])
		return cp
	}

	clear(r.rowBuf)
	copyW := b.Dx()
	if copyW > w {
		copyW = w
	}
	copyH := b.Dy()
	if copyH > h {
		copyH = h
	}
	for y := 0; y < copyH; y++ {
		sOff := resized.PixOffset(b.Min.X, b.Min.Y+y)
		dOff := y * w * 4
		copy(r.rowBuf[dOff:dOff+copyW*4], resized.Pix[sOff:sOff+copyW*4])
	}
	cp := make([]byte, len(r.rowBuf))
	copy(cp, r.rowBuf)
	return cp
}

func (r *ClipRecorder) captureLoop() {
	defer close(r.capDoneCh)
	defer r.closeVideoStdin()

	interval := time.Duration(float64(time.Second) / r.fps)
	if interval < time.Millisecond {
		interval = time.Millisecond
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()

	for {
		select {
		case <-r.stopCapCh:
			return
		case <-r.ctx.Done():
			return
		case <-ticker.C:
		}

		img, err := r.captureFn()
		if err != nil || img == nil {
			continue
		}
		frameBytes := r.extractFrameBytes(img)
		if _, err := r.stdin.Write(frameBytes); err != nil {
			return
		}
	}
}

// StopAndDrain attend optionnellement tailWaitSec, clôt proprement le muxer FFmpeg et retourne le fMP4 RAM.
func (r *ClipRecorder) StopAndDrain(tailWaitSec float64) (*ClipResult, error) {
	if r == nil {
		return nil, errors.New("ClipRecorder nil")
	}

	tailWait := ClampObserveDuration(tailWaitSec, true)
	if tailWait > 0 {
		timer := time.NewTimer(time.Duration(tailWait * float64(time.Second)))
		select {
		case <-timer.C:
		case <-r.stopCapCh:
		case <-r.capReachedCh:
		case <-r.ctx.Done():
		}
		timer.Stop()
	}

	r.signalStopCapture()
	<-r.capDoneCh

	r.signalAudioStop()
	if r.pcmStream != nil {
		r.pcmStream.Stop()
	}
	r.closeAudioPipe()
	r.audioWriterWG.Wait()

	waitDone := make(chan struct{})
	go func() {
		<-r.fmp4DoneCh
		<-r.cmdWaitDoneCh
		close(waitDone)
	}()

	select {
	case <-waitDone:
	case <-time.After(15 * time.Second):
		if r.cmd != nil && r.cmd.Process != nil {
			_ = r.cmd.Process.Kill()
		}
		r.cancel()
		<-waitDone
	}

	r.mu.Lock()
	data := r.fmp4Bytes
	r.fmp4Bytes = nil // Libère immédiatement la mémoire interne du recorder.
	trunc := r.fmp4Trunc
	fmp4Err := r.fmp4Err
	waitErr := r.cmdWaitErr
	aborted := r.aborted
	r.stopped = true
	r.mu.Unlock()

	r.cancel()

	if aborted {
		return nil, errors.New("enregistrement clip interrompu")
	}
	if len(data) == 0 {
		if fmp4Err != nil {
			return nil, fmp4Err
		}
		if waitErr != nil {
			return nil, fmt.Errorf("échec ffmpeg clip: %w", waitErr)
		}
		return nil, errors.New("aucune donnée fMP4 générée")
	}

	dur := math.Round(time.Since(r.startedAt).Seconds()*1000) / 1000
	return &ClipResult{
		Data:            data,
		DurationSec:     dur,
		FPS:             r.fps,
		AudioIncluded:   r.audioIncluded,
		TruncatedBySize: trunc,
	}, nil
}

// Abort interrompt immédiatement l'enregistrement, libère WASAPI/pipe/FFmpeg et purge le tampon RAM.
func (r *ClipRecorder) Abort() {
	if r == nil {
		return
	}
	r.mu.Lock()
	if r.aborted || r.stopped {
		r.fmp4Bytes = nil
		r.mu.Unlock()
		return
	}
	r.aborted = true
	r.fmp4Bytes = nil
	r.mu.Unlock()

	r.signalStopCapture()
	r.signalAudioStop()
	r.cancel()

	if r.cmd != nil && r.cmd.Process != nil {
		_ = r.cmd.Process.Kill()
	}
	r.closeVideoStdin()
	r.closeAudioPipe()

	if r.pcmStream != nil {
		r.pcmStream.Stop()
	}
	r.audioWriterWG.Wait()
	<-r.capDoneCh
	<-r.fmp4DoneCh
	<-r.cmdWaitDoneCh

	r.mu.Lock()
	r.fmp4Bytes = nil
	r.mu.Unlock()
}

// ClipManager garantit un slot unique exclusif d'enregistrement clip par agent.
type ClipManager struct {
	mu     sync.Mutex
	active *ClipRecorder
}

// NewClipManager crée un gestionnaire de clips vidéo RAM à slot exclusif.
func NewClipManager() *ClipManager {
	return &ClipManager{}
}

// Start démarre un enregistrement en avortant préalablement tout enregistrement actif.
func (m *ClipManager) Start(
	ctx context.Context,
	captureFn func() (*image.RGBA, error),
	fps float64,
	includeAudio bool,
	maxDurationSec float64,
) error {
	m.mu.Lock()
	prev := m.active
	m.active = nil
	m.mu.Unlock()

	if prev != nil {
		prev.Abort()
	}

	rec, err := startClipRecorder(ctx, captureFn, fps, includeAudio, maxDurationSec)
	if err != nil {
		return err
	}

	m.mu.Lock()
	if m.active != nil {
		// Un autre appel concurrent a pris le slot pendant startClipRecorder.
		m.mu.Unlock()
		rec.Abort()
		return errors.New("enregistrement clip supplanté par une requête plus récente")
	}
	m.active = rec
	m.mu.Unlock()
	return nil
}

// Observe démarre un clip (en avortant tout précédent) puis attend durationSec et retourne le fMP4 RAM.
func (m *ClipManager) Observe(
	ctx context.Context,
	captureFn func() (*image.RGBA, error),
	durationSec float64,
	fps float64,
	includeAudio bool,
) (*ClipResult, error) {
	dur := ClampObserveDuration(durationSec, false)
	if err := m.Start(ctx, captureFn, fps, includeAudio, dur); err != nil {
		return nil, err
	}

	m.mu.Lock()
	rec := m.active
	m.mu.Unlock()
	if rec == nil {
		return nil, errors.New("enregistrement clip interrompu avant drainage")
	}

	defer func() {
		m.mu.Lock()
		if m.active == rec {
			m.active = nil
		}
		m.mu.Unlock()
	}()

	return rec.StopAndDrain(dur)
}

// Stop termine l'enregistrement actif après tailWaitSec et retourne le résultat fMP4 RAM.
func (m *ClipManager) Stop(tailWaitSec float64) (*ClipResult, error) {
	m.mu.Lock()
	rec := m.active
	m.active = nil
	m.mu.Unlock()

	if rec == nil {
		return nil, errors.New("aucun enregistrement actif")
	}
	return rec.StopAndDrain(tailWaitSec)
}

// Abort interrompt et purge immédiatement l'enregistrement actif s'il existe.
func (m *ClipManager) Abort() {
	m.mu.Lock()
	rec := m.active
	m.active = nil
	m.mu.Unlock()

	if rec != nil {
		rec.Abort()
	}
}
