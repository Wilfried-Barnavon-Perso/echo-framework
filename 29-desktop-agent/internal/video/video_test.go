// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package video

import (
	"bytes"
	"encoding/binary"
	"image"
	"image/color"
	"strings"
	"testing"
	"time"

	"echo-desktop-agent/internal/config"
)

func TestSplitAnnexBNALsAndAVCC(t *testing.T) {
	sps := []byte{0x67, 0x42, 0xE0, 0x1E, 0x8D, 0x68}
	pps := []byte{0x68, 0xCE, 0x3C, 0x80}
	aud := []byte{0x09, 0xF0}
	idr := []byte{0x65, 0x88, 0x84, 0x21}

	var annexbKey []byte
	annexbKey = append(annexbKey, 0x00, 0x00, 0x00, 0x01)
	annexbKey = append(annexbKey, aud...)
	annexbKey = append(annexbKey, 0x00, 0x00, 0x00, 0x01)
	annexbKey = append(annexbKey, sps...)
	annexbKey = append(annexbKey, 0x00, 0x00, 0x01)
	annexbKey = append(annexbKey, pps...)
	annexbKey = append(annexbKey, 0x00, 0x00, 0x00, 0x01)
	annexbKey = append(annexbKey, idr...)

	nals := SplitAnnexBNALs(annexbKey)
	if len(nals) != 4 {
		t.Fatalf("expected 4 NALs, got %d", len(nals))
	}

	cfg, err := BuildAVCCConfig(sps, pps)
	if err != nil {
		t.Fatalf("BuildAVCCConfig failed: %v", err)
	}
	if cfg[0] != 0x01 || cfg[1] != 0x42 || cfg[2] != 0xE0 || cfg[3] != 0x1E || cfg[4] != 0xFF || cfg[5] != 0xE1 {
		t.Fatalf("unexpected avcC header: %x", cfg[:6])
	}
	if int(binary.BigEndian.Uint16(cfg[6:8])) != len(sps) {
		t.Fatalf("unexpected SPS length in avcC")
	}

	avccCfg, payload, isKey, err := AnnexBToAVCC(annexbKey)
	if err != nil {
		t.Fatalf("AnnexBToAVCC keyframe failed: %v", err)
	}
	if !isKey || !bytes.Equal(avccCfg, cfg) {
		t.Fatalf("expected keyframe with valid avcC config")
	}
	if len(payload) != 4+len(idr) || int(binary.BigEndian.Uint32(payload[0:4])) != len(idr) {
		t.Fatalf("unexpected AVCC payload framing: %x", payload)
	}

	pkt := PackH264Frame(1920, 1080, avccCfg, payload)
	if pkt[0] != config.ChanVideo {
		t.Fatalf("expected ChanVideo 0x01, got %x", pkt[0])
	}
	w := binary.BigEndian.Uint16(pkt[1:3])
	h := binary.BigEndian.Uint16(pkt[3:5])
	xw := binary.BigEndian.Uint16(pkt[9:11])
	xh := binary.BigEndian.Uint16(pkt[11:13])
	cfgLen := binary.BigEndian.Uint16(pkt[13:15])
	if w != 1920 || h != 1080 || xw != 0 || xh != 0 || int(cfgLen) != len(avccCfg) {
		t.Fatalf("invalid H264 header fields")
	}

	// P-frame (NAL type 1) -> pas d'avcC, isKey=false
	pFrame := []byte{0x00, 0x00, 0x00, 0x01, 0x41, 0x9A, 0x12}
	pCfg, pPay, pKey, err := AnnexBToAVCC(pFrame)
	if err != nil {
		t.Fatalf("AnnexBToAVCC delta failed: %v", err)
	}
	if pKey || len(pCfg) != 0 || len(pPay) != 4+3 {
		t.Fatalf("unexpected delta frame result: isKey=%v cfg=%d pay=%d", pKey, len(pCfg), len(pPay))
	}
}

func makeSolidRGBA(w, h int, c color.RGBA) *image.RGBA {
	img := image.NewRGBA(image.Rect(0, 0, w, h))
	for y := 0; y < h; y++ {
		for x := 0; x < w; x++ {
			img.SetRGBA(x, y, c)
		}
	}
	return img
}

func TestDirtyRectEncoder(t *testing.T) {
	enc := NewDirtyRectEncoder()
	img1 := makeSolidRGBA(256, 256, color.RGBA{R: 10, G: 20, B: 30, A: 255})

	pkt1, changed1, err := enc.Encode(img1, false)
	if err != nil || !changed1 || len(pkt1) < 15 {
		t.Fatalf("first frame encode failed: changed=%v err=%v", changed1, err)
	}
	w := binary.BigEndian.Uint16(pkt1[1:3])
	h := binary.BigEndian.Uint16(pkt1[3:5])
	x := binary.BigEndian.Uint16(pkt1[5:7])
	y := binary.BigEndian.Uint16(pkt1[7:9])
	rw := binary.BigEndian.Uint16(pkt1[9:11])
	rh := binary.BigEndian.Uint16(pkt1[11:13])
	if w != 256 || h != 256 || x != 0 || y != 0 || rw != 256 || rh != 256 {
		t.Fatalf("expected full frame header, got w=%d h=%d x=%d y=%d rw=%d rh=%d", w, h, x, y, rw, rh)
	}

	// Deuxième frame identique -> nil
	pkt2, changed2, err := enc.Encode(img1, false)
	if err != nil || changed2 || pkt2 != nil {
		t.Fatalf("expected unchanged nil frame, got changed=%v len=%d err=%v", changed2, len(pkt2), err)
	}

	// Modification localisée dans le bloc (128..192, 64..128)
	img3 := makeSolidRGBA(256, 256, color.RGBA{R: 10, G: 20, B: 30, A: 255})
	for py := 64; py < 128; py++ {
		for px := 128; px < 192; px++ {
			img3.SetRGBA(px, py, color.RGBA{R: 250, G: 10, B: 10, A: 255})
		}
	}
	pkt3, changed3, err := enc.Encode(img3, false)
	if err != nil || !changed3 || len(pkt3) < 15 {
		t.Fatalf("dirty rect encode failed: changed=%v err=%v", changed3, err)
	}
	rx := binary.BigEndian.Uint16(pkt3[5:7])
	ry := binary.BigEndian.Uint16(pkt3[7:9])
	rrw := binary.BigEndian.Uint16(pkt3[9:11])
	rrh := binary.BigEndian.Uint16(pkt3[11:13])
	if rx != 128 || ry != 64 || rrw != 64 || rrh != 64 {
		t.Fatalf("expected dirty tile (128,64,64,64), got (%d,%d,%d,%d)", rx, ry, rrw, rrh)
	}
}

func TestBuildH264FFmpegArgsRawvideoNoBufferDisabled(t *testing.T) {
	args := buildH264FFmpegArgs(1920, 1080, "libx264")
	joined := make(map[string]bool, len(args))
	hasRawvideo := false
	hasBufsize4M := false
	for i, a := range args {
		joined[a] = true
		if a == "-f" && i+1 < len(args) && args[i+1] == "rawvideo" {
			hasRawvideo = true
		}
		if a == "-bufsize" && i+1 < len(args) && args[i+1] == "4M" {
			hasBufsize4M = true
		}
	}
	if !hasRawvideo {
		t.Fatalf("expected -f rawvideo in args: %v", args)
	}
	if !hasBufsize4M {
		t.Fatalf("expected -bufsize 4M in args: %v", args)
	}
	for _, forbidden := range []string{"+nobuffer", "-probesize", "-analyzeduration"} {
		if joined[forbidden] {
			t.Fatalf("forbidden flag %q present in H.264 rawvideo args: %v", forbidden, args)
		}
	}
}

func TestBuildH264FFmpegArgsWithFormatBGRA(t *testing.T) {
	hasPair := func(args []string, key, val string) bool {
		for i := 0; i+1 < len(args); i++ {
			if args[i] == key && args[i+1] == val {
				return true
			}
		}
		return false
	}

	args := buildH264FFmpegArgsWithFormat(1920, 1080, "libx264", "bgra", 12)
	for _, pair := range [][2]string{
		{"-f", "rawvideo"},
		{"-pix_fmt", "bgra"},
		{"-r", "12"},
		{"-g", "24"},
		{"-b:v", "6M"},
		{"-maxrate", "8M"},
		{"-bufsize", "4M"},
	} {
		if !hasPair(args, pair[0], pair[1]) {
			t.Fatalf("expected %s %s in args: %v", pair[0], pair[1], args)
		}
	}

	clampedArgs := buildH264FFmpegArgsWithFormat(1920, 1080, "libx264", "bgra", 60)
	if !hasPair(clampedArgs, "-r", "24") || !hasPair(clampedArgs, "-g", "48") {
		t.Fatalf("expected clamped 24fps args (-r 24 -g 48), got %v", clampedArgs)
	}
}

func TestH264ReadLoopFlushDelayAndBuffer(t *testing.T) {
	if h264FlushDelay != 3*time.Millisecond {
		t.Fatalf("expected h264FlushDelay=3ms, got %v", h264FlushDelay)
	}
	if h264ReadBufBytes != 512*1024 {
		t.Fatalf("expected h264ReadBufBytes=512KiB, got %d", h264ReadBufBytes)
	}
}

func TestPushFrameBGRASkipUnchangedH264AndSetFPS(t *testing.T) {
	closedDone := make(chan struct{})
	close(closedDone)
	stubSess := &FFmpegH264Session{
		width:  1280,
		height: 720,
		doneCh: closedDone,
	}

	se := NewStreamEncoder([]string{"libx264", "jpeg"}, true, nil)
	se.mu.Lock()
	se.h264Sess = stubSess
	se.h264W = 1280
	se.h264H = 720
	se.h264PixFmt = "bgra"
	se.mu.Unlock()

	bgra := make([]byte, 1280*720*4)
	pkt, enc, err := se.PushFrameBGRA(bgra, 1280, 720, false, false)
	if err != nil || pkt != nil || enc != "libx264" {
		t.Fatalf("expected unchanged H264 skip (nil, libx264, nil), got (len=%d, %q, %v)", len(pkt), enc, err)
	}
	se.mu.Lock()
	sameSess := se.h264Sess == stubSess
	se.mu.Unlock()
	if !sameSess {
		t.Fatalf("expected H.264 session preserved on unchanged frame skip")
	}

	// SetFPS avec la même valeur ne doit pas fermer ni réinitialiser la session.
	se.SetFPS(config.LiveDefaultFPS)
	se.mu.Lock()
	stillSame := se.h264Sess == stubSess
	se.mu.Unlock()
	if !stillSame {
		t.Fatalf("expected H.264 session preserved when FPS does not change")
	}

	// SetFPS avec une valeur différente doit fermer et réinitialiser h264Sess.
	se.SetFPS(60)
	se.mu.Lock()
	gotFPS := se.fps
	gotSess := se.h264Sess
	se.mu.Unlock()
	if gotFPS != config.LiveMaxFPS || gotSess != nil {
		t.Fatalf("expected fps=%d and h264Sess=nil after FPS change, got fps=%d sess=%v", config.LiveMaxFPS, gotFPS, gotSess)
	}

	// Repli JPEG : skip si !changed && !forceFull, encode si changed || forceFull.
	seJPEG := NewStreamEncoder([]string{"jpeg"}, false, nil)
	smallBGRA := make([]byte, 64*64*4)
	p1, enc1, err1 := seJPEG.PushFrameBGRA(smallBGRA, 64, 64, false, true)
	if err1 != nil || enc1 != "jpeg" || len(p1) == 0 {
		t.Fatalf("expected first JPEG PushFrameBGRA packet, got len=%d enc=%q err=%v", len(p1), enc1, err1)
	}
	p2, enc2, err2 := seJPEG.PushFrameBGRA(smallBGRA, 64, 64, false, false)
	if err2 != nil || enc2 != "jpeg" || p2 != nil {
		t.Fatalf("expected unchanged JPEG skip, got len=%d enc=%q err=%v", len(p2), enc2, err2)
	}
	p3, enc3, err3 := seJPEG.PushFrameBGRA(smallBGRA, 64, 64, true, false)
	if err3 != nil || enc3 != "jpeg" || len(p3) == 0 {
		t.Fatalf("expected forced full JPEG PushFrameBGRA packet, got len=%d enc=%q err=%v", len(p3), enc3, err3)
	}
}

func hasArgPair(args []string, key, val string) bool {
	for i := 0; i+1 < len(args); i++ {
		if args[i] == key && args[i+1] == val {
			return true
		}
	}
	return false
}

func hasArgFlag(args []string, flag string) bool {
	for _, a := range args {
		if a == flag {
			return true
		}
	}
	return false
}

func TestBuildH264FFmpegArgsPerEncoder(t *testing.T) {
	nvenc := buildH264FFmpegArgsWithFormat(1920, 1080, "h264_nvenc", "bgra", 15)
	for _, pair := range [][2]string{
		{"-c:v", "h264_nvenc"},
		{"-preset", "p1"},
		{"-tune", "ull"},
		{"-zerolatency", "1"},
		{"-pix_fmt", "nv12"},
		{"-aud", "1"},
	} {
		if !hasArgPair(nvenc, pair[0], pair[1]) {
			t.Fatalf("h264_nvenc missing %s %s in %v", pair[0], pair[1], nvenc)
		}
	}

	qsv := buildH264FFmpegArgsWithFormat(1920, 1080, "h264_qsv", "bgra", 15)
	for _, pair := range [][2]string{
		{"-c:v", "h264_qsv"},
		{"-async_depth", "1"},
		{"-pix_fmt", "nv12"},
		{"-aud", "1"},
	} {
		if !hasArgPair(qsv, pair[0], pair[1]) {
			t.Fatalf("h264_qsv missing %s %s in %v", pair[0], pair[1], qsv)
		}
	}

	amf := buildH264FFmpegArgsWithFormat(1920, 1080, "h264_amf", "bgra", 15)
	for _, pair := range [][2]string{
		{"-c:v", "h264_amf"},
		{"-pix_fmt", "nv12"},
		{"-aud", "1"},
	} {
		if !hasArgPair(amf, pair[0], pair[1]) {
			t.Fatalf("h264_amf missing %s %s in %v", pair[0], pair[1], amf)
		}
	}

	mf := buildH264FFmpegArgsWithFormat(1920, 1080, "h264_mf", "bgra", 15)
	for _, pair := range [][2]string{
		{"-c:v", "h264_mf"},
		{"-hw_encoding", "1"},
		{"-scenario", "display_remoting"},
		{"-rate_control", "cbr"},
		{"-pix_fmt", "nv12"},
	} {
		if !hasArgPair(mf, pair[0], pair[1]) {
			t.Fatalf("h264_mf missing %s %s in %v", pair[0], pair[1], mf)
		}
	}
	if hasArgFlag(mf, "-aud") {
		t.Fatalf("h264_mf must not include -aud: %v", mf)
	}

	x264 := buildH264FFmpegArgsWithFormat(1920, 1080, "libx264", "rgba", 15)
	for _, pair := range [][2]string{
		{"-c:v", "libx264"},
		{"-pix_fmt", "yuv420p"},
		{"-aud", "1"},
	} {
		if !hasArgPair(x264, pair[0], pair[1]) {
			t.Fatalf("libx264 missing %s %s in %v", pair[0], pair[1], x264)
		}
	}
}

func TestSupportsDDAGrabZeroCopyAndBuildArgs(t *testing.T) {
	if !SupportsDDAGrabZeroCopy("h264_nvenc") || !SupportsDDAGrabZeroCopy("h264_amf") || !SupportsDDAGrabZeroCopy("h264_qsv") {
		t.Fatalf("expected h264_nvenc, h264_amf and h264_qsv to support ddagrab zero-copy")
	}
	for _, enc := range []string{"h264_mf", "libx264", "jpeg"} {
		if SupportsDDAGrabZeroCopy(enc) {
			t.Fatalf("expected %s not to support ddagrab zero-copy", enc)
		}
	}

	evenArgs := buildDDAGrabFFmpegArgs(1, 1920, 1080, "h264_nvenc", 15)
	if hasArgFlag(evenArgs, "-pix_fmt") {
		t.Fatalf("ddagrab zero-copy args must not include -pix_fmt: %v", evenArgs)
	}
	evenFilter := ""
	for i := 0; i+1 < len(evenArgs); i++ {
		if evenArgs[i] == "-filter_complex" {
			evenFilter = evenArgs[i+1]
			break
		}
	}
	if !strings.Contains(evenFilter, "ddagrab=output_idx=1:framerate=15:draw_mouse=1:dup_frames=0") {
		t.Fatalf("unexpected ddagrab filter: %q", evenFilter)
	}
	if strings.Contains(evenFilter, ":video_size=") {
		t.Fatalf("even dimensions must not include :video_size= in %q", evenFilter)
	}

	oddArgs := buildDDAGrabFFmpegArgs(0, 1921, 1081, "h264_amf", 15)
	if hasArgFlag(oddArgs, "-pix_fmt") {
		t.Fatalf("ddagrab h264_amf zero-copy args must not include -pix_fmt: %v", oddArgs)
	}
	oddFilter := ""
	for i := 0; i+1 < len(oddArgs); i++ {
		if oddArgs[i] == "-filter_complex" {
			oddFilter = oddArgs[i+1]
			break
		}
	}
	if !strings.Contains(oddFilter, ":video_size=1920x1080") {
		t.Fatalf("odd dimensions must include :video_size=1920x1080 in %q", oddFilter)
	}

	qsvEvenArgs := buildDDAGrabFFmpegArgs(0, 1920, 1080, "h264_qsv", 15)
	if hasArgFlag(qsvEvenArgs, "-pix_fmt") {
		t.Fatalf("ddagrab h264_qsv zero-copy args must not include -pix_fmt: %v", qsvEvenArgs)
	}
	if !hasArgPair(qsvEvenArgs, "-async_depth", "1") {
		t.Fatalf("ddagrab h264_qsv zero-copy args missing -async_depth 1: %v", qsvEvenArgs)
	}
	qsvEvenFilter := ""
	for i := 0; i+1 < len(qsvEvenArgs); i++ {
		if qsvEvenArgs[i] == "-filter_complex" {
			qsvEvenFilter = qsvEvenArgs[i+1]
			break
		}
	}
	wantQSVEvenFilter := "ddagrab=output_idx=0:framerate=15:draw_mouse=1:dup_frames=0,hwmap=derive_device=qsv,format=qsv,vpp_qsv=format=nv12:async_depth=1"
	if qsvEvenFilter != wantQSVEvenFilter {
		t.Fatalf("unexpected ddagrab h264_qsv filter: got %q want %q", qsvEvenFilter, wantQSVEvenFilter)
	}

	qsvOddArgs := buildDDAGrabFFmpegArgs(1, 1921, 1081, "h264_qsv", 15)
	qsvOddFilter := ""
	for i := 0; i+1 < len(qsvOddArgs); i++ {
		if qsvOddArgs[i] == "-filter_complex" {
			qsvOddFilter = qsvOddArgs[i+1]
			break
		}
	}
	if !strings.Contains(qsvOddFilter, ":video_size=1920x1080,hwmap=derive_device=qsv,format=qsv,vpp_qsv=format=nv12:async_depth=1") {
		t.Fatalf("odd dimensions h264_qsv filter must include :video_size=1920x1080 and qsv hwmap chain in %q", qsvOddFilter)
	}
}

func TestStreamEncoderOrderedFallback(t *testing.T) {
	se := NewStreamEncoder([]string{"h264_nvenc", "libx264", "jpeg"}, true, nil)
	if got := se.PrimaryH264Encoder(); got != "h264_nvenc" {
		t.Fatalf("expected PrimaryH264Encoder=h264_nvenc, got %q", got)
	}
	if got := se.ActiveEncoder(); got != "h264_nvenc" {
		t.Fatalf("expected initial ActiveEncoder=h264_nvenc, got %q", got)
	}

	closed1 := make(chan struct{})
	close(closed1)
	sess1 := &FFmpegH264Session{doneCh: closed1}
	se.mu.Lock()
	se.h264Sess = sess1
	se.mu.Unlock()

	se.fallbackFromFailedH264(sess1)
	if got := se.ActiveEncoder(); got != "libx264" {
		t.Fatalf("expected fallback to libx264, got %q", got)
	}
	se.mu.Lock()
	preferAfterFirst := se.preferH264
	se.mu.Unlock()
	if !preferAfterFirst {
		t.Fatalf("expected preferH264=true while libx264 fallback remains")
	}

	closed2 := make(chan struct{})
	close(closed2)
	sess2 := &FFmpegH264Session{doneCh: closed2}
	se.mu.Lock()
	se.h264Sess = sess2
	se.mu.Unlock()

	se.fallbackFromFailedH264(sess2)
	if got := se.ActiveEncoder(); got != "jpeg" {
		t.Fatalf("expected final fallback to jpeg, got %q", got)
	}
	se.mu.Lock()
	preferAfterSecond := se.preferH264
	se.mu.Unlock()
	if preferAfterSecond {
		t.Fatalf("expected preferH264=false after exhausting all H.264 encoders")
	}
}
