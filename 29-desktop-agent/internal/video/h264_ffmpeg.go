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
	"sync/atomic"
	"time"

	"echo-desktop-agent/internal/config"
	"echo-desktop-agent/internal/ffmpegbin"
)

const (
	h264ReadBufBytes = 512 * 1024
	h264FlushDelay   = 3 * time.Millisecond
)

var h264Candidates = []string{"h264_nvenc", "h264_qsv", "h264_amf", "h264_mf", "libx264"}

// DetectEncoders teste les encodeurs H.264 disponibles via ffmpeg et inclut toujours "jpeg".
func DetectEncoders() []string {
	var encoders []string
	ffmpegPath, err := ffmpegbin.FindFFmpeg()
	if err == nil && ffmpegPath != "" {
		firstH264 := ""
		for _, enc := range h264Candidates {
			if probeFFmpegEncoder(ffmpegPath, enc) {
				encoders = append(encoders, enc)
				firstH264 = enc
				break
			}
		}
		if firstH264 != "" && firstH264 != "libx264" && probeFFmpegEncoder(ffmpegPath, "libx264") {
			encoders = append(encoders, "libx264")
		}
	}
	encoders = append(encoders, "jpeg")
	return encoders
}

func appendH264EncoderArgs(args []string, encoder string, d3d11ZeroCopy bool) []string {
	switch encoder {
	case "h264_nvenc":
		args = append(args, "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull", "-zerolatency", "1", "-profile:v", "main", "-rc-lookahead", "0", "-spatial-aq", "0")
		if !d3d11ZeroCopy {
			args = append(args, "-pix_fmt", "nv12")
		}
		args = append(args, "-aud", "1")
	case "h264_qsv":
		args = append(args, "-c:v", "h264_qsv", "-preset", "veryfast", "-look_ahead", "0", "-async_depth", "1")
		if !d3d11ZeroCopy {
			args = append(args, "-pix_fmt", "nv12")
		}
		args = append(args, "-aud", "1")
	case "h264_amf":
		args = append(args, "-c:v", "h264_amf", "-usage", "ultralowlatency", "-quality", "speed", "-profile:v", "main")
		if !d3d11ZeroCopy {
			args = append(args, "-pix_fmt", "nv12")
		}
		args = append(args, "-aud", "1")
	case "h264_mf":
		args = append(args, "-c:v", "h264_mf", "-hw_encoding", "1", "-scenario", "display_remoting", "-rate_control", "cbr", "-pix_fmt", "nv12")
	default:
		args = append(args, "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-profile:v", "baseline", "-pix_fmt", "yuv420p", "-aud", "1")
	}
	return args
}

// SupportsDDAGrabZeroCopy indique si l'encodeur accepte les surfaces D3D11 directes de ddagrab.
func SupportsDDAGrabZeroCopy(encoder string) bool {
	return encoder == "h264_nvenc" || encoder == "h264_amf" || encoder == "h264_qsv"
}

func probeFFmpegEncoder(ffmpegPath, encoder string) bool {
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()

	args := []string{
		"-hide_banner",
		"-loglevel", "error",
		"-f", "lavfi",
		"-i", "color=black:s=256x256:d=0.04",
		"-frames:v", "1",
	}
	args = appendH264EncoderArgs(args, encoder, false)
	args = append(args, "-f", "null", "-")

	cmd := exec.CommandContext(ctx, ffmpegPath, args...)
	configureHiddenCmd(cmd)
	return cmd.Run() == nil
}

// FFmpegH264Session pilote un sous-processus ffmpeg persistant en streaming H.264 bas-délai.
type FFmpegH264Session struct {
	width   int
	height  int
	encoder string
	onFrame func(packet []byte, isKey bool)

	mu        sync.Mutex
	cmd       *exec.Cmd
	stdin     io.WriteCloser
	closed    bool
	sps       []byte
	pps       []byte
	rowBuf    []byte
	doneCh    chan struct{}
	cancel    context.CancelFunc
	failed    bool
	hasOutput atomic.Bool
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
	args = appendH264EncoderArgs(args, encoder, false)
	args = append(args,
		"-b:v", "6M",
		"-maxrate", "8M",
		"-bufsize", "4M",
		"-bf", "0",
		"-g", strconv.Itoa(fps*2),
		"-flush_packets", "1",
		"-f", "h264",
		"pipe:1",
	)
	return args
}

func buildDDAGrabFFmpegArgs(outputIdx, w, h int, encoder string, fps int) []string {
	fps = config.ClampLiveFPS(fps)
	ew := w &^ 1
	eh := h &^ 1
	filter := fmt.Sprintf("ddagrab=output_idx=%d:framerate=%d:draw_mouse=1:dup_frames=0", outputIdx, fps)
	if ew != w || eh != h {
		filter += fmt.Sprintf(":video_size=%dx%d", ew, eh)
	}
	if encoder == "h264_qsv" {
		filter += ",hwmap=derive_device=qsv,format=qsv,vpp_qsv=format=nv12:async_depth=1"
	}
	args := []string{
		"-hide_banner",
		"-loglevel", "error",
		"-filter_complex", filter,
		"-an",
	}
	args = appendH264EncoderArgs(args, encoder, true)
	args = append(args,
		"-b:v", "6M",
		"-maxrate", "8M",
		"-bufsize", "4M",
		"-bf", "0",
		"-g", strconv.Itoa(fps*2),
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
	case "h264_nvenc", "h264_qsv", "h264_amf", "h264_mf":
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

// StartFFmpegDDAGrab démarre une session ffmpeg zero-copy via ddagrab sur l'output DXGI indiqué.
func StartFFmpegDDAGrab(outputIdx, width, height int, encoder string, fps int, onFrame func(packet []byte, isKey bool)) (*FFmpegH264Session, error) {
	if outputIdx < 0 {
		return nil, fmt.Errorf("invalid DXGI output index: %d", outputIdx)
	}
	ew := width &^ 1
	eh := height &^ 1
	if ew < 2 || eh < 2 {
		return nil, errors.New("invalid H.264 video dimensions")
	}
	if !SupportsDDAGrabZeroCopy(encoder) {
		return nil, fmt.Errorf("encoder %q does not support ddagrab zero-copy", encoder)
	}
	ffmpegPath, err := ffmpegbin.FindFFmpeg()
	if err != nil {
		return nil, fmt.Errorf("ffmpeg not found: %w", err)
	}

	args := buildDDAGrabFFmpegArgs(outputIdx, width, height, encoder, fps)

	ctx, cancel := context.WithCancel(context.Background())
	cmd := exec.CommandContext(ctx, ffmpegPath, args...)
	configureHiddenCmd(cmd)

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
		width:   ew,
		height:  eh,
		encoder: encoder,
		onFrame: onFrame,
		cmd:     cmd,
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

// Done retourne un canal fermé à la terminaison du processus ffmpeg.
func (s *FFmpegH264Session) Done() <-chan struct{} {
	return s.doneCh
}

// HasOutput indique si au moins une unité d'accès H.264 a déjà été émise.
func (s *FFmpegH264Session) HasOutput() bool {
	return s.hasOutput.Load()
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
	s.hasOutput.Store(true)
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
	h264Encoders []string
	h264Idx      int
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
	var h264Encoders []string
	seen := make(map[string]bool, len(encoders))
	for _, enc := range encoders {
		if enc != "" && enc != "jpeg" && !seen[enc] {
			seen[enc] = true
			h264Encoders = append(h264Encoders, enc)
		}
	}
	hasH264 := len(h264Encoders) > 0
	active := "jpeg"
	if preferH264 && hasH264 {
		active = h264Encoders[0]
	}
	return &StreamEncoder{
		encoders:     append([]string(nil), encoders...),
		h264Encoders: h264Encoders,
		preferH264:   preferH264 && hasH264,
		activeEnc:    active,
		fps:          config.LiveDefaultFPS,
		dirty:        NewDirtyRectEncoder(),
		onH264Packet: onH264Packet,
	}
}

// PrimaryH264Encoder retourne le premier encodeur H.264 configuré ou "".
func (se *StreamEncoder) PrimaryH264Encoder() string {
	se.mu.Lock()
	defer se.mu.Unlock()
	if len(se.h264Encoders) == 0 {
		return ""
	}
	return se.h264Encoders[0]
}

func (se *StreamEncoder) currentH264EncoderLocked() string {
	if se.h264Idx < 0 || se.h264Idx >= len(se.h264Encoders) {
		return ""
	}
	return se.h264Encoders[se.h264Idx]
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
	curEnc := se.currentH264EncoderLocked()
	want := prefer && curEnc != ""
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
		se.activeEnc = curEnc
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
	if !se.preferH264 || se.currentH264EncoderLocked() == "" || w < 2 || h < 2 {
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
		for se.h264Idx < len(se.h264Encoders) {
			enc := se.h264Encoders[se.h264Idx]
			sess, err := StartFFmpegH264WithFormat(w, h, enc, pixFmt, fps, se.onH264Packet)
			if err != nil {
				se.h264Idx++
				continue
			}
			se.h264Sess = sess
			se.h264W = w
			se.h264H = h
			se.h264PixFmt = pixFmt
			se.activeEnc = enc
			break
		}
		if se.h264Sess == nil {
			se.preferH264 = false
			se.activeEnc = "jpeg"
			return nil, "jpeg", false
		}
	}
	return se.h264Sess, se.activeEnc, true
}

func (se *StreamEncoder) fallbackFromFailedH264(sess *FFmpegH264Session) {
	se.mu.Lock()
	if se.h264Sess == sess {
		se.h264Sess = nil
	}
	if se.h264Idx < len(se.h264Encoders) {
		se.h264Idx++
	}
	if next := se.currentH264EncoderLocked(); next != "" {
		se.preferH264 = true
		se.activeEnc = next
	} else {
		se.preferH264 = false
		se.activeEnc = "jpeg"
	}
	se.mu.Unlock()
	if sess != nil {
		sess.Close()
	}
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

	fellBack := false
	for {
		se.mu.Lock()
		sess, encName, ok := se.ensureH264SessionLocked(w, h, "rgba", forceFull)
		if !ok || sess == nil {
			se.activeEnc = "jpeg"
			se.mu.Unlock()
			break
		}
		se.mu.Unlock()

		if err := sess.WriteFrame(img); err == nil {
			return nil, encName, nil
		}
		se.fallbackFromFailedH264(sess)
		fellBack = true

		se.mu.Lock()
		retry := se.preferH264 && se.currentH264EncoderLocked() != ""
		se.mu.Unlock()
		if !retry {
			break
		}
		forceFull = true
	}

	pkt, _, err := se.dirty.Encode(img, forceFull || fellBack)
	return pkt, "jpeg", err
}

// PushFrameBGRA soumet une trame BGRA brute sans conversion CPU préalable en mode H.264.
func (se *StreamEncoder) PushFrameBGRA(bgra []byte, w, h int, forceFull bool, changed bool) ([]byte, string, error) {
	if w <= 0 || h <= 0 || len(bgra) < w*h*4 {
		return nil, se.ActiveEncoder(), nil
	}
	ew := w &^ 1
	eh := h &^ 1

	fellBack := false
	for {
		se.mu.Lock()
		if !se.preferH264 || se.currentH264EncoderLocked() == "" || ew < 2 || eh < 2 {
			se.activeEnc = "jpeg"
			se.mu.Unlock()
			break
		}
		if !changed && !forceFull && se.h264Sess != nil && se.h264W == ew && se.h264H == eh && !se.h264Sess.IsFailed() {
			encName := se.activeEnc
			se.mu.Unlock()
			return nil, encName, nil
		}
		sess, encName, ok := se.ensureH264SessionLocked(ew, eh, "bgra", forceFull)
		if !ok || sess == nil {
			se.activeEnc = "jpeg"
			se.mu.Unlock()
			break
		}
		se.mu.Unlock()

		if err := sess.WriteBGRA(bgra, w, h); err == nil {
			return nil, encName, nil
		}
		se.fallbackFromFailedH264(sess)
		fellBack = true

		se.mu.Lock()
		retry := se.preferH264 && se.currentH264EncoderLocked() != ""
		se.mu.Unlock()
		if !retry {
			break
		}
		forceFull = true
	}

	if !changed && !forceFull && !fellBack {
		return nil, "jpeg", nil
	}
	img := bgraToRGBAImage(bgra, w, h)
	pkt, _, err := se.dirty.Encode(img, forceFull || fellBack)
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
