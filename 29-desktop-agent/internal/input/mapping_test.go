// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package input

import (
	"reflect"
	"testing"

	"echo-desktop-agent/internal/capture"
)

func TestMonitorMapping(t *testing.T) {
	primary := capture.MonitorInfo{ID: 1, Width: 1920, Height: 1080, Left: 0, Top: 0, Primary: true}
	secondaryLeft := capture.MonitorInfo{ID: 2, Width: 1920, Height: 1080, Left: -1920, Top: 100}

	x, y := MapNormalizedToMonitor(0, 0, primary)
	if x != 0 || y != 0 {
		t.Fatalf("primary (0,0) got (%d,%d)", x, y)
	}
	x, y = MapNormalizedToMonitor(1000, 1000, primary)
	if x != 1919 || y != 1079 {
		t.Fatalf("primary (1000,1000) got (%d,%d)", x, y)
	}
	x, y = MapNormalizedToMonitor(-50, 1500, primary)
	if x != 0 || y != 1079 {
		t.Fatalf("clamp primary got (%d,%d)", x, y)
	}

	x, y = MapNormalizedToMonitor(0, 0, secondaryLeft)
	if x != -1920 || y != 100 {
		t.Fatalf("secondary (0,0) got (%d,%d)", x, y)
	}
	x, y = MapNormalizedToMonitor(1000, 1000, secondaryLeft)
	if x != -1 || y != 1179 {
		t.Fatalf("secondary (1000,1000) got (%d,%d)", x, y)
	}

	px, py := MapClientPixelToMonitor(100, 200, secondaryLeft)
	if px != -1820 || py != 300 {
		t.Fatalf("MapClientPixelToMonitor got (%d,%d)", px, py)
	}
}

func TestCodeToVKAndParseKeyCombo(t *testing.T) {
	validCodes := []string{"KeyA", "Digit5", "Enter", "Escape", "ControlLeft", "ArrowUp", "F11"}
	for _, c := range validCodes {
		if vk, _, _, ok := CodeToVK(c); !ok || vk == 0 {
			t.Fatalf("expected valid VK for %q", c)
		}
	}
	if _, _, _, ok := CodeToVK("UnknownFancyKey"); ok {
		t.Fatalf("expected false for unknown code")
	}

	tests := map[string][]string{
		"Ctrl+Shift+T": {"ControlLeft", "ShiftLeft", "KeyT"},
		"Alt+Tab":      {"AltLeft", "Tab"},
		"Win+R":        {"MetaLeft", "KeyR"},
		"Enter":        {"Enter"},
	}
	for combo, want := range tests {
		got := ParseKeyCombo(combo)
		if !reflect.DeepEqual(got, want) {
			t.Fatalf("ParseKeyCombo(%q) = %v, want %v", combo, got, want)
		}
	}
}

func TestSplitTypedText(t *testing.T) {
	tests := []struct {
		name  string
		input string
		want  []TypedSegment
	}{
		{
			name:  "crlf",
			input: "dir\r\n",
			want:  []TypedSegment{{Text: "dir"}, {Combo: "enter"}},
		},
		{
			name:  "ctrl_c",
			input: "\x03",
			want:  []TypedSegment{{Combo: "ctrl+c"}},
		},
		{
			name:  "tab",
			input: "a\tb",
			want:  []TypedSegment{{Text: "a"}, {Combo: "tab"}, {Text: "b"}},
		},
		{
			name:  "unicode",
			input: "é😀",
			want:  []TypedSegment{{Text: "é😀"}},
		},
		{
			name:  "escape",
			input: "\x1b",
			want:  []TypedSegment{{Combo: "escape"}},
		},
		{
			name:  "nul_ignored",
			input: "\x00x",
			want:  []TypedSegment{{Text: "x"}},
		},
		{
			name:  "backspace_del_lf",
			input: "\b\x7f\n",
			want:  []TypedSegment{{Combo: "backspace"}, {Combo: "backspace"}, {Combo: "enter"}},
		},
	}

	for _, tc := range tests {
		got := SplitTypedText(tc.input)
		if !reflect.DeepEqual(got, tc.want) {
			t.Fatalf("%s: SplitTypedText(%q) = %#v, want %#v", tc.name, tc.input, got, tc.want)
		}
	}
}
