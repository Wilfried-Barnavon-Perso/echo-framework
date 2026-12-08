// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package capture

import (
	"image"
	"image/color"
	"testing"
)

func TestCropNormalizedResizeAndEncodeJPEG(t *testing.T) {
	img := image.NewRGBA(image.Rect(0, 0, 100, 80))
	for y := 0; y < 80; y++ {
		for x := 0; x < 100; x++ {
			var c color.RGBA
			if x < 50 && y < 40 {
				c = color.RGBA{R: 255, A: 255}
			} else if x >= 50 && y < 40 {
				c = color.RGBA{G: 255, A: 255}
			} else if x < 50 && y >= 40 {
				c = color.RGBA{B: 255, A: 255}
			} else {
				c = color.RGBA{R: 255, G: 255, A: 255}
			}
			img.SetRGBA(x, y, c)
		}
	}

	cropped := CropNormalized(img, &Region{X1: 250, Y1: 250, X2: 750, Y2: 750})
	if cropped.Bounds().Dx() != 50 || cropped.Bounds().Dy() != 40 {
		t.Fatalf("expected 50x40 crop, got %dx%d", cropped.Bounds().Dx(), cropped.Bounds().Dy())
	}
	// Pixel haut-gauche du crop provient du quadrant rouge (x=25, y=20)
	tl := cropped.RGBAAt(1, 1)
	if tl.R != 255 || tl.G != 0 || tl.B != 0 {
		t.Fatalf("unexpected top-left pixel color: %+v", tl)
	}
	// Pixel bas-droit du crop provient du quadrant jaune (x=74, y=59)
	br := cropped.RGBAAt(48, 38)
	if br.R != 255 || br.G != 255 || br.B != 0 {
		t.Fatalf("unexpected bottom-right pixel color: %+v", br)
	}

	// Clamp hors bornes
	clamped := CropNormalized(img, &Region{X1: -100, Y1: -50, X2: 2000, Y2: 2000})
	if clamped.Bounds().Dx() != 100 || clamped.Bounds().Dy() != 80 {
		t.Fatalf("expected clamped 100x80, got %dx%d", clamped.Bounds().Dx(), clamped.Bounds().Dy())
	}

	big := image.NewRGBA(image.Rect(0, 0, 3200, 1600))
	resized := ResizeMaxDim(big, 1600)
	if resized.Bounds().Dx() != 1600 || resized.Bounds().Dy() != 800 {
		t.Fatalf("expected 1600x800 resize, got %dx%d", resized.Bounds().Dx(), resized.Bounds().Dy())
	}

	jpegBytes, err := EncodeJPEG(cropped, 85)
	if err != nil {
		t.Fatalf("EncodeJPEG failed: %v", err)
	}
	if len(jpegBytes) < 4 || jpegBytes[0] != 0xFF || jpegBytes[1] != 0xD8 {
		t.Fatalf("invalid JPEG magic bytes")
	}
}
