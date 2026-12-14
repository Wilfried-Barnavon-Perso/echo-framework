// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package capture

import (
	"bytes"
	"image"
	"image/jpeg"
	"math"
)

// MonitorInfo décrit un écran logique/physique détecté sur la machine hôte.
type MonitorInfo struct {
	ID      int    `json:"id"`
	Name    string `json:"name"`
	Width   int    `json:"width"`
	Height  int    `json:"height"`
	Left    int    `json:"left"`
	Top     int    `json:"top"`
	Primary bool   `json:"primary"`
}

// Region représente une zone normalisée (0..1000) pour le recadrage avant redimensionnement.
type Region struct {
	X1 float64 `json:"x1"`
	Y1 float64 `json:"y1"`
	X2 float64 `json:"x2"`
	Y2 float64 `json:"y2"`
}

func clampFloat(v, minV, maxV float64) float64 {
	if v < minV {
		return minV
	}
	if v > maxV {
		return maxV
	}
	return v
}

func clampInt(v, minV, maxV int) int {
	if v < minV {
		return minV
	}
	if v > maxV {
		return maxV
	}
	return v
}

// CropNormalized recadre img en résolution native selon region (coordonnées 0..1000).
func CropNormalized(img *image.RGBA, region *Region) *image.RGBA {
	if img == nil || region == nil {
		return img
	}
	b := img.Bounds()
	w, h := b.Dx(), b.Dy()
	if w <= 0 || h <= 0 {
		return img
	}

	x1 := clampFloat(region.X1, 0, 1000)
	y1 := clampFloat(region.Y1, 0, 1000)
	x2 := clampFloat(region.X2, 0, 1000)
	y2 := clampFloat(region.Y2, 0, 1000)
	if x2 < x1 {
		x1, x2 = x2, x1
	}
	if y2 < y1 {
		y1, y2 = y2, y1
	}

	px1 := clampInt(int(math.Floor(x1*float64(w)/1000.0)), 0, w-1)
	py1 := clampInt(int(math.Floor(y1*float64(h)/1000.0)), 0, h-1)
	px2 := clampInt(int(math.Ceil(x2*float64(w)/1000.0)), px1+1, w)
	py2 := clampInt(int(math.Ceil(y2*float64(h)/1000.0)), py1+1, h)

	cw := px2 - px1
	ch := py2 - py1
	out := image.NewRGBA(image.Rect(0, 0, cw, ch))
	for row := 0; row < ch; row++ {
		srcOff := img.PixOffset(b.Min.X+px1, b.Min.Y+py1+row)
		dstOff := out.PixOffset(0, row)
		copy(out.Pix[dstOff:dstOff+cw*4], img.Pix[srcOff:srcOff+cw*4])
	}
	return out
}

// ResizeMaxDim redimensionne img par rééchantillonnage bilinéaire si max(w, h) > maxDim.
func ResizeMaxDim(img *image.RGBA, maxDim int) *image.RGBA {
	if img == nil || maxDim <= 0 {
		return img
	}
	b := img.Bounds()
	srcW, srcH := b.Dx(), b.Dy()
	if srcW <= 0 || srcH <= 0 || (srcW <= maxDim && srcH <= maxDim) {
		return img
	}

	var dstW, dstH int
	if srcW >= srcH {
		dstW = maxDim
		dstH = int(math.Round(float64(srcH) * float64(maxDim) / float64(srcW)))
	} else {
		dstH = maxDim
		dstW = int(math.Round(float64(srcW) * float64(maxDim) / float64(srcH)))
	}
	if dstW < 1 {
		dstW = 1
	}
	if dstH < 1 {
		dstH = 1
	}

	out := image.NewRGBA(image.Rect(0, 0, dstW, dstH))
	xScale := float64(srcW) / float64(dstW)
	yScale := float64(srcH) / float64(dstH)

	for dy := 0; dy < dstH; dy++ {
		sy := (float64(dy)+0.5)*yScale - 0.5
		if sy < 0 {
			sy = 0
		}
		y0 := int(sy)
		if y0 >= srcH-1 {
			y0 = srcH - 1
		}
		y1 := y0 + 1
		if y1 >= srcH {
			y1 = srcH - 1
		}
		fy := sy - float64(y0)
		fyInv := 1.0 - fy

		row0 := img.PixOffset(b.Min.X, b.Min.Y+y0)
		row1 := img.PixOffset(b.Min.X, b.Min.Y+y1)
		dstRow := out.PixOffset(0, dy)

		for dx := 0; dx < dstW; dx++ {
			sx := (float64(dx)+0.5)*xScale - 0.5
			if sx < 0 {
				sx = 0
			}
			x0 := int(sx)
			if x0 >= srcW-1 {
				x0 = srcW - 1
			}
			x1 := x0 + 1
			if x1 >= srcW {
				x1 = srcW - 1
			}
			fx := sx - float64(x0)
			fxInv := 1.0 - fx

			w00 := fxInv * fyInv
			w10 := fx * fyInv
			w01 := fxInv * fy
			w11 := fx * fy

			p00 := row0 + x0*4
			p10 := row0 + x1*4
			p01 := row1 + x0*4
			p11 := row1 + x1*4
			dp := dstRow + dx*4

			out.Pix[dp+0] = uint8(float64(img.Pix[p00+0])*w00 + float64(img.Pix[p10+0])*w10 + float64(img.Pix[p01+0])*w01 + float64(img.Pix[p11+0])*w11 + 0.5)
			out.Pix[dp+1] = uint8(float64(img.Pix[p00+1])*w00 + float64(img.Pix[p10+1])*w10 + float64(img.Pix[p01+1])*w01 + float64(img.Pix[p11+1])*w11 + 0.5)
			out.Pix[dp+2] = uint8(float64(img.Pix[p00+2])*w00 + float64(img.Pix[p10+2])*w10 + float64(img.Pix[p01+2])*w01 + float64(img.Pix[p11+2])*w11 + 0.5)
			out.Pix[dp+3] = 255
		}
	}
	return out
}

// EncodeJPEG encode une image en JPEG avec la qualité spécifiée (1..100).
func EncodeJPEG(img image.Image, quality int) ([]byte, error) {
	if quality <= 0 {
		quality = 80
	} else if quality > 100 {
		quality = 100
	}
	var buf bytes.Buffer
	if err := jpeg.Encode(&buf, img, &jpeg.Options{Quality: quality}); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}
