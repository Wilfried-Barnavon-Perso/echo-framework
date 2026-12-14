// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package video

import (
	"image"
	"sync"

	"echo-desktop-agent/internal/capture"
)

const (
	dirtyBlockSize    = 64
	dirtyPixelStep    = 4
	dirtyJPEGQuality  = 72
	dirtyMaxAreaRatio = 0.65
)

// DirtyRectEncoder encode uniquement la bounding box des blocs 64x64 modifiés en JPEG.
type DirtyRectEncoder struct {
	mu   sync.Mutex
	prev *image.RGBA
}

// NewDirtyRectEncoder crée un encodeur JPEG différentiel par blocs 64x64.
func NewDirtyRectEncoder() *DirtyRectEncoder {
	return &DirtyRectEncoder{}
}

// Reset efface la référence précédente afin de forcer une trame complète au prochain appel.
func (e *DirtyRectEncoder) Reset() {
	e.mu.Lock()
	e.prev = nil
	e.mu.Unlock()
}

func cloneRGBA(src *image.RGBA) *image.RGBA {
	b := src.Bounds()
	w, h := b.Dx(), b.Dy()
	dst := image.NewRGBA(image.Rect(0, 0, w, h))
	if src.Stride == dst.Stride && b.Min.X == 0 && b.Min.Y == 0 {
		copy(dst.Pix, src.Pix)
		return dst
	}
	for y := 0; y < h; y++ {
		sOff := src.PixOffset(b.Min.X, b.Min.Y+y)
		dOff := dst.PixOffset(0, y)
		copy(dst.Pix[dOff:dOff+w*4], src.Pix[sOff:sOff+w*4])
	}
	return dst
}

func blockChanged(cur, prev *image.RGBA, bx, by, bw, bh int) bool {
	cb := cur.Bounds()
	pb := prev.Bounds()
	for y := by; y < by+bh; y += dirtyPixelStep {
		cRow := cur.PixOffset(cb.Min.X, cb.Min.Y+y)
		pRow := prev.PixOffset(pb.Min.X, pb.Min.Y+y)
		for x := bx; x < bx+bw; x += dirtyPixelStep {
			ci := cRow + x*4
			pi := pRow + x*4
			if cur.Pix[ci] != prev.Pix[pi] ||
				cur.Pix[ci+1] != prev.Pix[pi+1] ||
				cur.Pix[ci+2] != prev.Pix[pi+2] {
				return true
			}
		}
	}
	return false
}

// Encode encode img en trame JPEG (complète ou sous-rectangle modifié). Retourne (nil, false, nil) si inchangé.
func (e *DirtyRectEncoder) Encode(img *image.RGBA, forceFull bool) ([]byte, bool, error) {
	if img == nil {
		return nil, false, nil
	}
	b := img.Bounds()
	w, h := b.Dx(), b.Dy()
	if w <= 0 || h <= 0 {
		return nil, false, nil
	}

	e.mu.Lock()
	defer e.mu.Unlock()

	if forceFull || e.prev == nil || e.prev.Bounds().Dx() != w || e.prev.Bounds().Dy() != h {
		jpegBytes, err := capture.EncodeJPEG(img, dirtyJPEGQuality)
		if err != nil {
			return nil, false, err
		}
		e.prev = cloneRGBA(img)
		return PackJPEGFrame(uint16(w), uint16(h), 0, 0, uint16(w), uint16(h), jpegBytes), true, nil
	}

	minX, minY := w, h
	maxX, maxY := 0, 0
	anyChanged := false

	for by := 0; by < h; by += dirtyBlockSize {
		bh := dirtyBlockSize
		if by+bh > h {
			bh = h - by
		}
		for bx := 0; bx < w; bx += dirtyBlockSize {
			bw := dirtyBlockSize
			if bx+bw > w {
				bw = w - bx
			}
			if blockChanged(img, e.prev, bx, by, bw, bh) {
				anyChanged = true
				if bx < minX {
					minX = bx
				}
				if by < minY {
					minY = by
				}
				if bx+bw > maxX {
					maxX = bx + bw
				}
				if by+bh > maxY {
					maxY = by + bh
				}
			}
		}
	}

	if !anyChanged {
		return nil, false, nil
	}

	rw := maxX - minX
	rh := maxY - minY
	if float64(rw*rh)/float64(w*h) > dirtyMaxAreaRatio {
		minX, minY, rw, rh = 0, 0, w, h
	}

	var encodeTarget image.Image = img
	if minX != 0 || minY != 0 || rw != w || rh != h {
		encodeTarget = img.SubImage(image.Rect(b.Min.X+minX, b.Min.Y+minY, b.Min.X+minX+rw, b.Min.Y+minY+rh))
	}

	jpegBytes, err := capture.EncodeJPEG(encodeTarget, dirtyJPEGQuality)
	if err != nil {
		return nil, false, err
	}
	e.prev = cloneRGBA(img)
	return PackJPEGFrame(uint16(w), uint16(h), uint16(minX), uint16(minY), uint16(rw), uint16(rh), jpegBytes), true, nil
}
