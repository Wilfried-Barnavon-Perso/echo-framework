// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package video

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"image"
	"io"
	"os/exec"
	"strconv"
	"sync"
	"time"

	"echo-desktop-agent/internal/config"
	"echo-desktop-agent/internal/ffmpegbin"
)

const (
	h264ReadBufBytes = 512 * 1024
	h264FlushDelay   = 3 * time.Millisecond
)

var h264Candidates = []string{"h264_nvenc", "h264_qsv", "h264_amf", "libx264"}

// DetectEncoders teste les encodeurs H.264 disponibles via ffmpeg et inclut toujours "jpeg".
func DetectEncoders() []string {
	var encoders []string
	ffmpegPath, err := ffmpegbin.FindFFmpeg()
	if err == nil && ffmpegPath != "" {
		for _, enc := range h264Candidates {
			if probeFFmpegEncoder(ffmpegPath, enc) {
				encoders = append(encoders, enc)
				break
			}
		}
	}
	encoders = append(encoders, "jpeg")
	return encoders
}

func probeFFmpegEncoder(ffmpegPath, encoder string) bool {
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()

	cmd := exec.CommandContext(
		ctx,
		ffmpegPath,
		"-hide_banner",
		"-loglevel", "error",
		"-f", "lavfi",
		"-i", "color=black:s=64x64:d=0.04",
		"-frames:v", "1",
		"-c:v", encoder,
		"-pix_fmt", "yuv420p",
		"-f", "null",
		"-",
	)
	configureHiddenCmd(cmd)
	return cmd.Run() == nil
}

// FFmpegH264Session pilote un sous-processus ffmpeg persistant en streaming H.264 bas-délai.
type FFmpegH264Session struct {
	width   int
	height  int
	encoder string
	onFrame func(packet []byte, isKey bool)

	mu      sync.Mutex
	cmd     *exec.Cmd
	stdin   io.WriteCloser
	closed  bool
	sps     []byte
	pps     []byte
	rowBuf  []byte
	doneCh  chan struct{}
	cancel  context.CancelFunc
	failed  bool
}

func buildH264FFmpegArgs(w, h int, encoder string) []string {
	return buildH264FFmpegArgsWithFormat(w, h, encoder, "rgba", config.LiveDefaultFPS)
}

func buildH264FFmpegArgsWithFormat(w, h int, encoder, pixFmt string, fps int) []string {
	if pixFmt != "bgra" {
		pixFmt = "rgba"
	}
	fps = config.ClampLiveFPS(fps)
	args := []string{
		"-hide_banner",
		"-loglevel", "error",
		"-f", "rawvideo",
		"-pix_fmt", pixFmt,
		"-s", fmt.Sprintf("%dx%d", w, h),
		"-r", strconv.Itoa(fps),
		"-i", "pipe:0",
		"-an",
	}
	switch encoder {
	case "h264_nvenc":
		args = append(args, "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull", "-zerolatency", "1")
	case "h264_qsv":
		args = append(args, "-c:v", "h264_qsv", "-preset", "veryfast", "-look_ahead", "0")
	case "h264_amf":
		args = append(args, "-c:v", "h264_amf", "-usage", "ultralowlatency", "-quality", "speed")
	default:
		args = append(args, "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-profile:v", "baseline")
	}
	args = append(args,
		"-b:v", "6M",
		"-maxrate", "8M",
		"-bufsize", "4M",
		"-pix_fmt", "yuv420p",
		"-bf", "0",
		"-g", strconv.Itoa(fps*2),
		"-aud", "1",
		"-flush_packets", "1",
		"-f", "h264",
		"pipe:1",
	)
	return args
}

// StartFFmpegH264 démarre une session ffmpeg H.264 pour la résolution et l'encodeur donnés.
func StartFFmpegH264(width, height int, encoder string, onFrame func(packet []byte, isKey bool)) (*FFmpegH264Session, error) {
	return StartFFmpegH264WithFormat(width, height, encoder, "rgba", config.LiveDefaultFPS, onFrame)
}

// StartFFmpegH264WithFormat démarre une session ffmpeg H.264 avec format pixel et FPS configurables.
func StartFFmpegH264WithFormat(width, height int, encoder, pixFmt string, fps int, onFrame func(packet []byte, isKey bool)) (*FFmpegH264Session, error) {
	w := width &^ 1
	h := height &^ 1
	if w < 2 || h < 2 {
		return nil, errors.New("invalid H.264 video dimensions")
	}
	ffmpegPath, err := ffmpegbin.FindFFmpeg()
	if err != nil {
		return nil, fmt.Errorf("ffmpeg not found: %w", err)
	}
	switch encoder {
	case "h264_nvenc", "h264_qsv", "h264_amf":
	default:
		encoder = "libx264"
	}

	args := buildH264FFmpegArgsWithFormat(w, h, encoder, pixFmt, fps)

	ctx, cancel := context.WithCancel(context.Background())
	cmd := exec.CommandContext(ctx, ffmpegPath, args...)
	configureHiddenCmd(cmd)

	stdin, err := cmd.StdinPipe()
	if err != nil {
		cancel()
		return nil, err
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		cancel()
		return nil, err
	}

	if err := cmd.Start(); err != nil {
		cancel()
		return nil, err
	}

	sess := &FFmpegH264Session{
		width:   w,
		height:  h,
		encoder: encoder,
		onFrame: onFrame,
		cmd:     cmd,
		stdin:   stdin,
		rowBuf:  make([]byte, w*h*4),
		doneCh:  make(chan struct{}),
		cancel:  cancel,
	}

	go sess.readLoop(stdout)
	go func() {
		_ = cmd.Wait()
		sess.mu.Lock()
		sess.failed = true
		sess.mu.Unlock()
		close(sess.doneCh)
	}()
	return sess, nil
}

func (s *FFmpegH264Session) IsFailed() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.failed
}

func (s *FFmpegH264Session) WriteFrame(img *image.RGBA) error {
	if img == nil {
		return nil
	}
	s.mu.Lock()
	if s.closed || s.failed || s.stdin == nil {
		s.mu.Unlock()
		return errors.New("H.264 ffmpeg session closed")
	}

	b := img.Bounds()
	w, h := s.width, s.height
	if b.Dx() < w || b.Dy() < h {
		s.mu.Unlock()
		return fmt.Errorf("image resolution (%dx%d) smaller than session (%dx%d)", b.Dx(), b.Dy(), w, h)
	}

	var payload []byte
	if img.Stride == w*4 && b.Min.X == 0 && b.Min.Y == 0 && len(img.Pix) >= w*h*4 {
		payload = img.Pix[:w*h*4]
	} else {
		for y := 0; y < h; y++ {
			sOff := img.PixOffset(b.Min.X, b.Min.Y+y)
			dOff := y * w * 4
			copy(s.rowBuf[dOff:dOff+w*4], img.Pix[sOff:sOff+w*4])
		}
		payload = s.rowBuf
	}
	stdin := s.stdin
	s.mu.Unlock()

	_, err := stdin.Write(payload)
	if err != nil {
		s.mu.Lock()
		s.failed = true
		s.mu.Unlock()
	}
	return err
}

// WriteBGRA écrit une trame BGRA brute vers stdin sans conversion préalable.
func (s *FFmpegH264Session) WriteBGRA(bgra []byte, w, h int) error {
	if len(bgra) == 0 {
		return nil
	}
	s.mu.Lock()
	if s.closed || s.failed || s.stdin == nil {
		s.mu.Unlock()
		return errors.New("H.264 ffmpeg session closed")
	}

	sw, sh := s.width, s.height
	if w < sw || h < sh || len(bgra) < w*h*4 {
		s.mu.Unlock()
		return fmt.Errorf("BGRA buffer (%dx%d, len=%d) smaller than session (%dx%d)", w, h, len(bgra), sw, sh)
	}

	var payload []byte
	if w == sw {
		payload = bgra[:sw*sh*4]
	} else {
		rowBytes := sw * 4
		srcStride := w * 4
		for y := 0; y < sh; y++ {
			sOff := y * srcStride
			dOff := y * rowBytes
			copy(s.rowBuf[dOff:dOff+rowBytes], bgra[sOff:sOff+rowBytes])
		}
		payload = s.rowBuf
	}
	stdin := s.stdin
	s.mu.Unlock()

	_, err := stdin.Write(payload)
	if err != nil {
		s.mu.Lock()
		s.failed = true
		s.mu.Unlock()
	}
	return err
}

func (s *FFmpegH264Session) ForceKeyframe() error {
	s.Close()
	return nil
}

func (s *FFmpegH264Session) Close() {
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return
	}
	s.closed = true
	stdin := s.stdin
	s.stdin = nil
	cancel := s.cancel
	s.mu.Unlock()

	if stdin != nil {
		_ = stdin.Close()
	}
	if cancel != nil {
		cancel()
	}
	select {
	case <-s.doneCh:
	case <-time.After(1500 * time.Millisecond):
		if s.cmd != nil && s.cmd.Process != nil {
			_ = s.cmd.Process.Kill()
		}
	}
}

func findAUDStart(buf []byte, from int) int {
	for i := from; i+4 <= len(buf); i++ {
		if buf[i] == 0 && buf[i+1] == 0 {
			if buf[i+2] == 1 && (buf[i+3]&0x1F) == 9 {
				return i
			}
			if i+5 <= len(buf) && buf[i+2] == 0 && buf[i+3] == 1 && (buf[i+4]&0x1F) == 9 {
				return i
			}
		}
	}
	return -1
}

func hasVCLNAL(buf []byte) bool {
	for _, nal := range SplitAnnexBNALs(buf) {
		if len(nal) > 0 {
			nt := nal[0] & 0x1F
			if nt >= 1 && nt <= 5 {
				return true
			}
		}
	}
	return false
}

func (s *FFmpegH264Session) emitAccessUnit(au []byte) {
	if len(au) == 0 {
		return
	}
	avccCfg, avccPayload, isKey, err := annexBToAVCCStateful(au, &s.sps, &s.pps)
	if err != nil || len(avccPayload) == 0 {
		return
	}
	if isKey && len(avccCfg) == 0 {
		// Aucun SPS/PPS encore capturé pour configurer WebCodecs.
		return
	}
	if !isKey {
		avccCfg = nil
	}
	pkt := PackH264Frame(uint16(s.width), uint16(s.height), avccCfg, avccPayload)
	if s.onFrame != nil {
		s.onFrame(pkt, isKey)
	}
}

func (s *FFmpegH264Session) readLoop(stdout io.ReadCloser) {
	defer stdout.Close()
	chunkCh := make(chan []byte, 16)
	go func() {
		defer close(chunkCh)
		buf := make([]byte, h264ReadBufBytes)
		for {
			n, err := stdout.Read(buf)
			if n > 0 {
				cp := make([]byte, n)
				copy(cp, buf[:n])
				chunkCh <- cp
			}
			if err != nil {
				return
			}
		}
	}()

	var acc bytes.Buffer
	flushTimer := time.NewTimer(time.Hour)
	if !flushTimer.Stop() {
		select {
		case <-flushTimer.C:
		default:
		}
	}
	defer flushTimer.Stop()

	drainTimer := func() {
		if !flushTimer.Stop() {
			select {
			case <-flushTimer.C:
			default:
			}
		}
	}

	for {
		select {
		case chunk, ok := <-chunkCh:
			if !ok {
				if acc.Len() > 0 {
					s.emitAccessUnit(acc.Bytes())
					acc.Reset()
				}
				return
			}
			drainTimer()
			acc.Write(chunk)

			data := acc.Bytes()
			searchFrom := 0
			if len(data) >= 5 && data[0] == 0 && data[1] == 0 {
				if data[2] == 1 && (data[3]&0x1F) == 9 {
					searchFrom = 4
				} else if data[2] == 0 && data[3] == 1 && (data[4]&0x1F) == 9 {
					searchFrom = 5
				}
			}

			consumed := 0
			for {
				idx := findAUDStart(data, consumed+searchFrom)
				if idx < 0 {
					break
				}
				s.emitAccessUnit(data[consumed:idx])
				consumed = idx
				searchFrom = 5
			}
			if consumed > 0 {
				rem := append([]byte(nil), data[consumed:]...)
				acc.Reset()
				acc.Write(rem)
			}
			if acc.Len() > 0 && hasVCLNAL(acc.Bytes()) {
				flushTimer.Reset(h264FlushDelay)
			}

		case <-flushTimer.C:
			if acc.Len() > 0 {
				s.emitAccessUnit(acc.Bytes())
				acc.Reset()
			}
		}
	}
}

// StreamEncoder unifie H.264 ffmpeg (si préféré et disponible) avec repli JPEG différentiel instantané.
type StreamEncoder struct {
	mu           sync.Mutex
	encoders     []string
	h264Enc      string
	preferH264   bool
	activeEnc    string
	fps          int
	dirty        *DirtyRectEncoder
	h264Sess     *FFmpegH264Session
	h264W        int
	h264H        int
	h264PixFmt   string
	onH264Packet func(packet []byte, isKey bool)
}

// NewStreamEncoder crée un encodeur vidéo unifié avec détection H.264 et repli JPEG.
func NewStreamEncoder(encoders []string, preferH264 bool, onH264Packet func(packet []byte, isKey bool)) *StreamEncoder {
	if len(encoders) == 0 {
		encoders = []string{"jpeg"}
	}
	var h264Enc string
	for _, enc := range encoders {
		if enc != "jpeg" {
			h264Enc = enc
			break
		}
	}
	active := "jpeg"
	if preferH264 && h264Enc != "" {
		active = h264Enc
	}
	return &StreamEncoder{
		encoders:     append([]string(nil), encoders...),
		h264Enc:      h264Enc,
		preferH264:   preferH264 && h264Enc != "",
		activeEnc:    active,
		fps:          config.LiveDefaultFPS,
		dirty:        NewDirtyRectEncoder(),
		onH264Packet: onH264Packet,
	}
}

// SetFPS met à jour le framerate cible (clampé) et réinitialise la session H.264 uniquement si le FPS change.
func (se *StreamEncoder) SetFPS(fps int) {
	clamped := config.ClampLiveFPS(fps)
	se.mu.Lock()
	if se.fps == clamped {
		se.mu.Unlock()
		return
	}
	se.fps = clamped
	sess := se.h264Sess
	se.h264Sess = nil
	se.mu.Unlock()
	if sess != nil {
		sess.Close()
	}
}

// ActiveEncoder retourne le nom de l'encodeur actuellement utilisé.
func (se *StreamEncoder) ActiveEncoder() string {
	se.mu.Lock()
	defer se.mu.Unlock()
	return se.activeEnc
}

// SetPreferH264 active ou désactive H.264 à chaud (repli instantané vers JPEG si false).
func (se *StreamEncoder) SetPreferH264(prefer bool) {
	se.mu.Lock()
	want := prefer && se.h264Enc != ""
	changed := se.preferH264 != want
	se.preferH264 = want
	if !want {
		se.activeEnc = "jpeg"
		if se.h264Sess != nil {
			sess := se.h264Sess
			se.h264Sess = nil
			se.mu.Unlock()
			sess.Close()
			se.dirty.Reset()
			return
		}
	} else if changed {
		se.activeEnc = se.h264Enc
	}
	se.mu.Unlock()
	if changed {
		se.dirty.Reset()
	}
}

// ForceKeyframe réinitialise l'état de l'encodeur courant pour produire une image clé/complète.
func (se *StreamEncoder) ForceKeyframe() {
	se.mu.Lock()
	sess := se.h264Sess
	se.h264Sess = nil
	se.mu.Unlock()
	if sess != nil {
		sess.Close()
	}
	se.dirty.Reset()
}

func (se *StreamEncoder) ensureH264SessionLocked(w, h int, pixFmt string, forceFull bool) (*FFmpegH264Session, string, bool) {
	if !se.preferH264 || se.h264Enc == "" || w < 2 || h < 2 {
		return nil, "jpeg", false
	}
	if forceFull && se.h264Sess != nil {
		se.h264Sess.Close()
		se.h264Sess = nil
	}
	if se.h264Sess != nil && (se.h264W != w || se.h264H != h || se.h264PixFmt != pixFmt || se.h264Sess.IsFailed()) {
		se.h264Sess.Close()
		se.h264Sess = nil
	}
	if se.h264Sess == nil {
		fps := config.ClampLiveFPS(se.fps)
		sess, err := StartFFmpegH264WithFormat(w, h, se.h264Enc, pixFmt, fps, se.onH264Packet)
		if err != nil {
			se.preferH264 = false
			se.activeEnc = "jpeg"
			return nil, "jpeg", false
		}
		se.h264Sess = sess
		se.h264W = w
		se.h264H = h
		se.h264PixFmt = pixFmt
		se.activeEnc = se.h264Enc
	}
	return se.h264Sess, se.activeEnc, true
}

func (se *StreamEncoder) fallbackFromFailedH264(sess *FFmpegH264Session) {
	se.mu.Lock()
	if se.h264Sess == sess {
		se.h264Sess = nil
	}
	se.preferH264 = false
	se.activeEnc = "jpeg"
	se.mu.Unlock()
	sess.Close()
	se.dirty.Reset()
}

func bgraToRGBAImage(bgra []byte, w, h int) *image.RGBA {
	img := image.NewRGBA(image.Rect(0, 0, w, h))
	total := w * h * 4
	dst := img.Pix
	for i := 0; i < total; i += 4 {
		dst[i+0] = bgra[i+2]
		dst[i+1] = bgra[i+1]
		dst[i+2] = bgra[i+0]
		dst[i+3] = 255
	}
	return img
}

// PushFrame soumet une trame RGBA à l'encodeur actif (retourne un paquet JPEG synchrone ou nil si émis via onH264Packet).
func (se *StreamEncoder) PushFrame(img *image.RGBA, forceFull bool) ([]byte, string, error) {
	if img == nil {
		return nil, se.ActiveEncoder(), nil
	}
	b := img.Bounds()
	w := b.Dx() &^ 1
	h := b.Dy() &^ 1

	se.mu.Lock()
	if sess, encName, ok := se.ensureH264SessionLocked(w, h, "rgba", forceFull); ok && sess != nil {
		se.mu.Unlock()
		if err := sess.WriteFrame(img); err == nil {
			return nil, encName, nil
		}
		se.fallbackFromFailedH264(sess)
		pkt, _, err := se.dirty.Encode(img, true)
		return pkt, "jpeg", err
	}
	se.activeEnc = "jpeg"
	se.mu.Unlock()

	pkt, _, err := se.dirty.Encode(img, forceFull)
	return pkt, "jpeg", err
}

// PushFrameBGRA soumet une trame BGRA brute sans conversion CPU préalable en mode H.264.
func (se *StreamEncoder) PushFrameBGRA(bgra []byte, w, h int, forceFull bool, changed bool) ([]byte, string, error) {
	if w <= 0 || h <= 0 || len(bgra) < w*h*4 {
		return nil, se.ActiveEncoder(), nil
	}
	ew := w &^ 1
	eh := h &^ 1

	se.mu.Lock()
	if se.preferH264 && se.h264Enc != "" && ew >= 2 && eh >= 2 {
		if !changed && !forceFull && se.h264Sess != nil && se.h264W == ew && se.h264H == eh && !se.h264Sess.IsFailed() {
			encName := se.activeEnc
			se.mu.Unlock()
			return nil, encName, nil
		}
		if sess, encName, ok := se.ensureH264SessionLocked(ew, eh, "bgra", forceFull); ok && sess != nil {
			se.mu.Unlock()
			if err := sess.WriteBGRA(bgra, w, h); err == nil {
				return nil, encName, nil
			}
			se.fallbackFromFailedH264(sess)
			img := bgraToRGBAImage(bgra, w, h)
			pkt, _, err := se.dirty.Encode(img, true)
			return pkt, "jpeg", err
		}
	}
	se.activeEnc = "jpeg"
	se.mu.Unlock()

	if !changed && !forceFull {
		return nil, "jpeg", nil
	}
	img := bgraToRGBAImage(bgra, w, h)
	pkt, _, err := se.dirty.Encode(img, forceFull)
	return pkt, "jpeg", err
}

// Close libère les ressources de l'encodeur.
func (se *StreamEncoder) Close() {
	se.mu.Lock()
	sess := se.h264Sess
	se.h264Sess = nil
	se.mu.Unlock()
	if sess != nil {
		sess.Close()
	}
	se.dirty.Reset()
}
