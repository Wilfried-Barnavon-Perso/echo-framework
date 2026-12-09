// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package input

import (
	"errors"
	"math"
	"strings"

	"echo-desktop-agent/internal/capture"
)

// ErrUIPIBlocked indique qu'une fenêtre cible possède un niveau d'intégrité Windows supérieur (UIPI).
var ErrUIPIBlocked = errors.New("input blocked by Windows UIPI: target window runs at a higher integrity level (elevated/administrator)")

type vkEntry struct {
	vk       uint16
	scan     uint16
	extended bool
}

var codeToVKMap = map[string]vkEntry{
	// Lettres
	"KeyA": {vk: 0x41}, "KeyB": {vk: 0x42}, "KeyC": {vk: 0x43}, "KeyD": {vk: 0x44},
	"KeyE": {vk: 0x45}, "KeyF": {vk: 0x46}, "KeyG": {vk: 0x47}, "KeyH": {vk: 0x48},
	"KeyI": {vk: 0x49}, "KeyJ": {vk: 0x4A}, "KeyK": {vk: 0x4B}, "KeyL": {vk: 0x4C},
	"KeyM": {vk: 0x4D}, "KeyN": {vk: 0x4E}, "KeyO": {vk: 0x4F}, "KeyP": {vk: 0x50},
	"KeyQ": {vk: 0x51}, "KeyR": {vk: 0x52}, "KeyS": {vk: 0x53}, "KeyT": {vk: 0x54},
	"KeyU": {vk: 0x55}, "KeyV": {vk: 0x56}, "KeyW": {vk: 0x57}, "KeyX": {vk: 0x58},
	"KeyY": {vk: 0x59}, "KeyZ": {vk: 0x5A},

	// Chiffres rangée supérieure
	"Digit0": {vk: 0x30}, "Digit1": {vk: 0x31}, "Digit2": {vk: 0x32}, "Digit3": {vk: 0x33},
	"Digit4": {vk: 0x34}, "Digit5": {vk: 0x35}, "Digit6": {vk: 0x36}, "Digit7": {vk: 0x37},
	"Digit8": {vk: 0x38}, "Digit9": {vk: 0x39},

	// Touches de fonction
	"F1": {vk: 0x70}, "F2": {vk: 0x71}, "F3": {vk: 0x72}, "F4": {vk: 0x73},
	"F5": {vk: 0x74}, "F6": {vk: 0x75}, "F7": {vk: 0x76}, "F8": {vk: 0x77},
	"F9": {vk: 0x78}, "F10": {vk: 0x79}, "F11": {vk: 0x7A}, "F12": {vk: 0x7B},
	"F13": {vk: 0x7C}, "F14": {vk: 0x7D}, "F15": {vk: 0x7E}, "F16": {vk: 0x7F},
	"F17": {vk: 0x80}, "F18": {vk: 0x81}, "F19": {vk: 0x82}, "F20": {vk: 0x83},
	"F21": {vk: 0x84}, "F22": {vk: 0x85}, "F23": {vk: 0x86}, "F24": {vk: 0x87},

	// Modificateurs
	"ShiftLeft":    {vk: 0xA0, scan: 0x2A},
	"ShiftRight":   {vk: 0xA1, scan: 0x36},
	"ControlLeft":  {vk: 0xA2, scan: 0x1D},
	"ControlRight": {vk: 0xA3, scan: 0x1D, extended: true},
	"AltLeft":      {vk: 0xA4, scan: 0x38},
	"AltRight":     {vk: 0xA5, scan: 0x38, extended: true},
	"MetaLeft":     {vk: 0x5B, extended: true},
	"MetaRight":    {vk: 0x5C, extended: true},
	"ContextMenu":  {vk: 0x5D, extended: true},

	// Contrôle & édition
	"Backspace":   {vk: 0x08},
	"Tab":         {vk: 0x09},
	"Enter":       {vk: 0x0D},
	"Pause":       {vk: 0x13},
	"CapsLock":    {vk: 0x14},
	"Escape":      {vk: 0x1B},
	"Space":       {vk: 0x20},
	"PrintScreen": {vk: 0x2C, extended: true},
	"ScrollLock":  {vk: 0x91},
	"NumLock":     {vk: 0x90, extended: true},

	// Navigation (touches étendues)
	"PageUp":     {vk: 0x21, extended: true},
	"PageDown":   {vk: 0x22, extended: true},
	"End":        {vk: 0x23, extended: true},
	"Home":       {vk: 0x24, extended: true},
	"ArrowLeft":  {vk: 0x25, extended: true},
	"ArrowUp":    {vk: 0x26, extended: true},
	"ArrowRight": {vk: 0x27, extended: true},
	"ArrowDown":  {vk: 0x28, extended: true},
	"Insert":     {vk: 0x2D, extended: true},
	"Delete":     {vk: 0x2E, extended: true},

	// Ponctuation OEM
	"Semicolon":     {vk: 0xBA},
	"Equal":         {vk: 0xBB},
	"Comma":         {vk: 0xBC},
	"Minus":         {vk: 0xBD},
	"Period":        {vk: 0xBE},
	"Slash":         {vk: 0xBF},
	"Backquote":     {vk: 0xC0},
	"BracketLeft":   {vk: 0xDB},
	"Backslash":     {vk: 0xDC},
	"BracketRight":  {vk: 0xDD},
	"Quote":         {vk: 0xDE},
	"IntlBackslash": {vk: 0xE2},

	// Pavé numérique
	"Numpad0":        {vk: 0x60},
	"Numpad1":        {vk: 0x61},
	"Numpad2":        {vk: 0x62},
	"Numpad3":        {vk: 0x63},
	"Numpad4":        {vk: 0x64},
	"Numpad5":        {vk: 0x65},
	"Numpad6":        {vk: 0x66},
	"Numpad7":        {vk: 0x67},
	"Numpad8":        {vk: 0x68},
	"Numpad9":        {vk: 0x69},
	"NumpadMultiply": {vk: 0x6A},
	"NumpadAdd":      {vk: 0x6B},
	"NumpadSubtract": {vk: 0x6D},
	"NumpadDecimal":  {vk: 0x6E},
	"NumpadDivide":   {vk: 0x6F, extended: true},
	"NumpadEnter":    {vk: 0x0D, extended: true},

	// Multimédia
	"AudioVolumeMute":    {vk: 0xAD, extended: true},
	"AudioVolumeDown":    {vk: 0xAE, extended: true},
	"AudioVolumeUp":      {vk: 0xAF, extended: true},
	"MediaTrackNext":     {vk: 0xB0, extended: true},
	"MediaTrackPrevious": {vk: 0xB1, extended: true},
	"MediaStop":          {vk: 0xB2, extended: true},
	"MediaPlayPause":     {vk: 0xB3, extended: true},
}

var keyAliasMap = map[string]string{
	"ctrl":          "ControlLeft",
	"control":       "ControlLeft",
	"lctrl":         "ControlLeft",
	"rctrl":         "ControlRight",
	"shift":         "ShiftLeft",
	"lshift":        "ShiftLeft",
	"rshift":        "ShiftRight",
	"alt":           "AltLeft",
	"lalt":          "AltLeft",
	"option":        "AltLeft",
	"ralt":          "AltRight",
	"altgr":         "AltRight",
	"win":           "MetaLeft",
	"super":         "MetaLeft",
	"meta":          "MetaLeft",
	"cmd":           "MetaLeft",
	"command":       "MetaLeft",
	"lwin":          "MetaLeft",
	"rwin":          "MetaRight",
	"enter":         "Enter",
	"return":        "Enter",
	"esc":           "Escape",
	"escape":        "Escape",
	"tab":           "Tab",
	"space":         "Space",
	"spacebar":      "Space",
	"backspace":     "Backspace",
	"bs":            "Backspace",
	"del":           "Delete",
	"delete":        "Delete",
	"ins":           "Insert",
	"insert":        "Insert",
	"home":          "Home",
	"end":           "End",
	"pgup":          "PageUp",
	"pageup":        "PageUp",
	"pgdn":          "PageDown",
	"pagedown":      "PageDown",
	"up":            "ArrowUp",
	"arrowup":       "ArrowUp",
	"down":          "ArrowDown",
	"arrowdown":     "ArrowDown",
	"left":          "ArrowLeft",
	"arrowleft":     "ArrowLeft",
	"right":         "ArrowRight",
	"arrowright":    "ArrowRight",
	"prtsc":         "PrintScreen",
	"printscreen":   "PrintScreen",
	"capslock":      "CapsLock",
	"numlock":       "NumLock",
	"scrolllock":    "ScrollLock",
	"pause":         "Pause",
	"menu":          "ContextMenu",
	"contextmenu":   "ContextMenu",
	"minus":         "Minus",
	"-":             "Minus",
	"equal":         "Equal",
	"=":             "Equal",
	"plus":          "Equal",
	"comma":         "Comma",
	",":             "Comma",
	"period":        "Period",
	".":             "Period",
	"slash":         "Slash",
	"/":             "Slash",
	"semicolon":     "Semicolon",
	";":             "Semicolon",
	"quote":         "Quote",
	"'":             "Quote",
	"bracketleft":   "BracketLeft",
	"[":             "BracketLeft",
	"bracketright":  "BracketRight",
	"]":             "BracketRight",
	"backslash":     "Backslash",
	`\`:             "Backslash",
	"backquote":     "Backquote",
	"`":             "Backquote",
}

func clampNorm(v float64) float64 {
	if v < 0 {
		return 0
	}
	if v > 1000 {
		return 1000
	}
	return v
}

// MapNormalizedToMonitor convertit des coordonnées normalisées 0..1000 en pixels absolus du bureau virtuel.
func MapNormalizedToMonitor(normX, normY float64, mon capture.MonitorInfo) (int, int) {
	if mon.Width <= 0 || mon.Height <= 0 {
		return mon.Left, mon.Top
	}
	nx := clampNorm(normX)
	ny := clampNorm(normY)

	px := int(math.Round((nx / 1000.0) * float64(mon.Width-1)))
	py := int(math.Round((ny / 1000.0) * float64(mon.Height-1)))
	return MapClientPixelToMonitor(px, py, mon)
}

// MapClientPixelToMonitor convertit des pixels locaux d'un moniteur en coordonnées du bureau virtuel.
func MapClientPixelToMonitor(px, py int, mon capture.MonitorInfo) (int, int) {
	if mon.Width <= 0 || mon.Height <= 0 {
		return mon.Left, mon.Top
	}
	if px < 0 {
		px = 0
	} else if px >= mon.Width {
		px = mon.Width - 1
	}
	if py < 0 {
		py = 0
	} else if py >= mon.Height {
		py = mon.Height - 1
	}
	return mon.Left + px, mon.Top + py
}

// UIKeyActionKind définit la stratégie d'injection Win32 pour un événement clavier opérateur.
type UIKeyActionKind int

const (
	UIKeyIgnore UIKeyActionKind = iota
	UIKeyUnicode
	UIKeyVK
)

// UIKeyEvent décrit un événement clavier navigateur transmis par l'interface opérateur.
type UIKeyEvent struct {
	Code     string
	Key      string
	Down     bool
	Ctrl     bool
	Alt      bool
	Shift    bool
	Meta     bool
	AltGraph bool
}

// ResolvedUIKey représente le résultat de résolution d'un événement clavier opérateur.
type ResolvedUIKey struct {
	Kind     UIKeyActionKind
	Text     string
	VK       uint16
	Scan     uint16
	Extended bool
}

// ResolveUIKeyEvent résout un événement clavier navigateur vers une injection Unicode, VK ou ignorée.
func ResolveUIKeyEvent(ev UIKeyEvent) ResolvedUIKey {
	switch ev.Key {
	case "Dead", "Process", "Unidentified":
		return ResolvedUIKey{Kind: UIKeyIgnore}
	}

	runes := []rune(ev.Key)
	isAltGr := ev.AltGraph || (ev.Ctrl && ev.Alt && !ev.Meta)
	if len(runes) == 1 && ((!ev.Ctrl && !ev.Meta && !ev.Alt) || isAltGr) {
		if !ev.Down {
			return ResolvedUIKey{Kind: UIKeyIgnore}
		}
		return ResolvedUIKey{
			Kind: UIKeyUnicode,
			Text: ev.Key,
		}
	}

	if (ev.Ctrl || ev.Meta || ev.Alt) && !isAltGr && len(ev.Key) == 1 {
		lower := strings.ToLower(ev.Key)
		ch := lower[0]
		var mappedCode string
		if ch >= 'a' && ch <= 'z' {
			mappedCode = "Key" + strings.ToUpper(lower)
		} else if ch >= '0' && ch <= '9' {
			mappedCode = "Digit" + lower
		}
		if mappedCode != "" {
			if vk, scan, ext, ok := CodeToVK(mappedCode); ok {
				return ResolvedUIKey{
					Kind:     UIKeyVK,
					VK:       vk,
					Scan:     scan,
					Extended: ext,
				}
			}
		}
	}

	if vk, scan, ext, ok := CodeToVK(ev.Code); ok {
		return ResolvedUIKey{
			Kind:     UIKeyVK,
			VK:       vk,
			Scan:     scan,
			Extended: ext,
		}
	}
	return ResolvedUIKey{Kind: UIKeyIgnore}
}

// CodeToVK convertit un KeyboardEvent.code navigateur en code virtuel Windows (VK) + scan code.
func CodeToVK(code string) (vk uint16, scan uint16, extended bool, ok bool) {
	e, found := codeToVKMap[code]
	if !found {
		return 0, 0, false, false
	}
	return e.vk, e.scan, e.extended, true
}

// ParseKeyCombo découpe une combinaison lisible (ex: "Ctrl+Shift+T", "Alt+F4") en KeyboardEvent.code.
func ParseKeyCombo(combo string) []string {
	trimmed := strings.TrimSpace(combo)
	if trimmed == "" {
		return nil
	}

	// Gère les combinaisons se terminant par "++" (ex: "Ctrl++").
	var rawParts []string
	if strings.HasSuffix(trimmed, "++") {
		head := strings.TrimSuffix(trimmed, "++")
		if head != "" {
			rawParts = append(rawParts, strings.Split(head, "+")...)
		}
		rawParts = append(rawParts, "plus")
	} else if trimmed == "+" {
		rawParts = []string{"plus"}
	} else {
		rawParts = strings.Split(trimmed, "+")
	}

	out := make([]string, 0, len(rawParts))
	for _, part := range rawParts {
		tok := strings.TrimSpace(part)
		if tok == "" {
			continue
		}
		if _, _, _, ok := CodeToVK(tok); ok {
			out = append(out, tok)
			continue
		}
		lower := strings.ToLower(tok)
		if mapped, ok := keyAliasMap[lower]; ok {
			out = append(out, mapped)
			continue
		}
		if len(tok) == 1 {
			ch := tok[0]
			if ch >= 'a' && ch <= 'z' {
				out = append(out, "Key"+strings.ToUpper(tok))
				continue
			}
			if ch >= 'A' && ch <= 'Z' {
				out = append(out, "Key"+tok)
				continue
			}
			if ch >= '0' && ch <= '9' {
				out = append(out, "Digit"+tok)
				continue
			}
		}
		if strings.HasPrefix(lower, "f") && len(lower) >= 2 && len(lower) <= 3 {
			upper := "F" + lower[1:]
			if _, _, _, ok := CodeToVK(upper); ok {
				out = append(out, upper)
				continue
			}
		}
		out = append(out, tok)
	}
	return out
}

// TypedSegment représente un segment atomique de saisie clavier (texte Unicode ou combinaison).
type TypedSegment struct {
	Text  string
	Combo string
}

// SplitTypedText découpe une chaîne en segments de texte imprimable et combinaisons de contrôle.
func SplitTypedText(s string) []TypedSegment {
	var out []TypedSegment
	var buf strings.Builder
	flushText := func() {
		if buf.Len() > 0 {
			out = append(out, TypedSegment{Text: buf.String()})
			buf.Reset()
		}
	}
	runes := []rune(s)
	for i := 0; i < len(runes); i++ {
		r := runes[i]
		if r >= 0x20 && r != 0x7f {
			buf.WriteRune(r)
			continue
		}
		var combo string
		switch {
		case r == '\r':
			if i+1 < len(runes) && runes[i+1] == '\n' {
				i++
			}
			combo = "enter"
		case r == '\n':
			combo = "enter"
		case r == '\t':
			combo = "tab"
		case r == '\b' || r == 0x7f:
			combo = "backspace"
		case r == 0x1b:
			combo = "escape"
		case r >= 0x01 && r <= 0x1a:
			combo = "ctrl+" + string(rune('a'+r-1))
		}
		if combo != "" {
			flushText()
			out = append(out, TypedSegment{Combo: combo})
		}
	}
	flushText()
	return out
}
