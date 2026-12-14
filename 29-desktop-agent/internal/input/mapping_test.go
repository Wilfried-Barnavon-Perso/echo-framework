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

func TestResolveUIKeyEvent(t *testing.T) {
	tests := []struct {
		name string
		ev   UIKeyEvent
		want ResolvedUIKey
	}{
		{
			name: "azerty_a_down_unicode",
			ev:   UIKeyEvent{Code: "KeyQ", Key: "a", Down: true},
			want: ResolvedUIKey{Kind: UIKeyUnicode, Text: "a"},
		},
		{
			name: "azerty_a_up_ignored",
			ev:   UIKeyEvent{Code: "KeyQ", Key: "a", Down: false},
			want: ResolvedUIKey{Kind: UIKeyIgnore},
		},
		{
			name: "azerty_accented_e_acute",
			ev:   UIKeyEvent{Code: "Digit2", Key: "é", Down: true},
			want: ResolvedUIKey{Kind: UIKeyUnicode, Text: "é"},
		},
		{
			name: "azerty_altgr_at_flag",
			ev:   UIKeyEvent{Code: "Digit0", Key: "@", Down: true, AltGraph: true},
			want: ResolvedUIKey{Kind: UIKeyUnicode, Text: "@"},
		},
		{
			name: "azerty_altgr_at_ctrl_alt",
			ev:   UIKeyEvent{Code: "Digit0", Key: "@", Down: true, Ctrl: true, Alt: true},
			want: ResolvedUIKey{Kind: UIKeyUnicode, Text: "@"},
		},
		{
			name: "azerty_ctrl_a_uses_vk_a",
			ev:   UIKeyEvent{Code: "KeyQ", Key: "a", Down: true, Ctrl: true},
			want: ResolvedUIKey{Kind: UIKeyVK, VK: 0x41},
		},
		{
			name: "azerty_ctrl_c_x_v_z_uppercase_key",
			ev:   UIKeyEvent{Code: "KeyW", Key: "Z", Down: true, Ctrl: true, Shift: true},
			want: ResolvedUIKey{Kind: UIKeyVK, VK: 0x5A},
		},
		{
			name: "ctrl_c_shortcut",
			ev:   UIKeyEvent{Code: "KeyC", Key: "c", Down: true, Ctrl: true},
			want: ResolvedUIKey{Kind: UIKeyVK, VK: 0x43},
		},
		{
			name: "ctrl_x_shortcut",
			ev:   UIKeyEvent{Code: "KeyX", Key: "x", Down: true, Ctrl: true},
			want: ResolvedUIKey{Kind: UIKeyVK, VK: 0x58},
		},
		{
			name: "ctrl_v_shortcut",
			ev:   UIKeyEvent{Code: "KeyV", Key: "v", Down: true, Ctrl: true},
			want: ResolvedUIKey{Kind: UIKeyVK, VK: 0x56},
		},
		{
			name: "dead_key_ignored",
			ev:   UIKeyEvent{Code: "BracketLeft", Key: "Dead", Down: true},
			want: ResolvedUIKey{Kind: UIKeyIgnore},
		},
		{
			name: "process_key_ignored",
			ev:   UIKeyEvent{Code: "KeyA", Key: "Process", Down: true},
			want: ResolvedUIKey{Kind: UIKeyIgnore},
		},
		{
			name: "unidentified_key_ignored",
			ev:   UIKeyEvent{Code: "", Key: "Unidentified", Down: true},
			want: ResolvedUIKey{Kind: UIKeyIgnore},
		},
		{
			name: "arrow_left_vk_extended",
			ev:   UIKeyEvent{Code: "ArrowLeft", Key: "ArrowLeft", Down: true},
			want: ResolvedUIKey{Kind: UIKeyVK, VK: 0x25, Extended: true},
		},
		{
			name: "f1_f12_vk",
			ev:   UIKeyEvent{Code: "F12", Key: "F12", Down: true},
			want: ResolvedUIKey{Kind: UIKeyVK, VK: 0x7B},
		},
		{
			name: "legacy_without_key_field",
			ev:   UIKeyEvent{Code: "KeyA", Down: true},
			want: ResolvedUIKey{Kind: UIKeyVK, VK: 0x41},
		},
		{
			name: "legacy_without_key_field_up",
			ev:   UIKeyEvent{Code: "KeyA", Down: false},
			want: ResolvedUIKey{Kind: UIKeyVK, VK: 0x41},
		},
	}

	for _, tc := range tests {
		got := ResolveUIKeyEvent(tc.ev)
		if got != tc.want {
			t.Fatalf("%s: ResolveUIKeyEvent(%+v) = %+v, want %+v", tc.name, tc.ev, got, tc.want)
		}
	}
}
