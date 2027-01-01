// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { afterEach, describe, expect, it, vi } from 'vitest';
import {
	CONFIGURABLE_SHORTCUTS,
	CONTEXTUAL_SHORTCUTS,
	DEFAULT_KEYBINDINGS,
	SHORTCUT_DEFINITIONS,
	Shortcut,
	formatShortcutKeys,
	loadKeybindings,
	matchesShortcut,
	resetKeybindings,
	saveKeybindings
} from '$lib/shortcuts';

afterEach(() => {
	vi.unstubAllGlobals();
});

const makeKeyEvent = (overrides: Partial<KeyboardEvent> = {}) => ({
	key: 'k',
	code: 'KeyK',
	metaKey: false,
	ctrlKey: false,
	altKey: false,
	shiftKey: false,
	isComposing: false,
	...overrides
});

describe('shortcuts registry (31 configurable + 8 contextual = 39)', () => {
	it('contains exactly 31 configurable and 8 contextual shortcuts without OPEN_COMMENTS', () => {
		expect(CONFIGURABLE_SHORTCUTS).toHaveLength(31);
		expect(CONTEXTUAL_SHORTCUTS).toHaveLength(8);
		expect(Object.keys(SHORTCUT_DEFINITIONS)).toHaveLength(39);
		expect(Object.values(Shortcut)).toHaveLength(39);
		expect('OPEN_COMMENTS' in Shortcut).toBe(false);
		expect(CONTEXTUAL_SHORTCUTS).toEqual([
			Shortcut.ACCEPT_AUTOCOMPLETE,
			Shortcut.PREVENT_FILE_CREATION,
			Shortcut.ATTACH_FILE,
			Shortcut.ADD_PROMPT,
			Shortcut.TALK_TO_MODEL,
			Shortcut.NAVIGATE_PROMPT_HISTORY_UP,
			Shortcut.STOP_GENERATING,
			Shortcut.TOGGLE_MUTE
		]);
	});

	it('matches configurable and contextual shortcuts accurately', () => {
		expect(
			matchesShortcut(makeKeyEvent({ key: 'k', ctrlKey: true }), Shortcut.SEARCH, {
				mac: false,
				bindings: DEFAULT_KEYBINDINGS
			})
		).toBe(true);
		expect(
			matchesShortcut(makeKeyEvent({ key: 'k', metaKey: true }), Shortcut.SEARCH, {
				mac: true,
				bindings: DEFAULT_KEYBINDINGS
			})
		).toBe(true);
		expect(
			matchesShortcut(makeKeyEvent({ key: 'Escape' }), Shortcut.STOP_GENERATING, { mac: false })
		).toBe(true);
		expect(
			matchesShortcut(makeKeyEvent({ key: 'Tab' }), Shortcut.ACCEPT_AUTOCOMPLETE, { mac: false })
		).toBe(true);
		expect(
			matchesShortcut(makeKeyEvent({ key: 'k', ctrlKey: true, isComposing: true }), Shortcut.SEARCH, {
				mac: false
			})
		).toBe(false);
	});

	it('formats shortcut keys for Windows and macOS and persists overrides', () => {
		const mem = new Map<string, string>();
		vi.stubGlobal('localStorage', {
			getItem: (k: string) => mem.get(k) ?? null,
			setItem: (k: string, v: string) => void mem.set(k, v),
			removeItem: (k: string) => void mem.delete(k)
		});
		expect(formatShortcutKeys(['mod', 'shift', 'K'], false)).toEqual(['Ctrl', 'Shift', 'K']);
		expect(formatShortcutKeys(['mod', 'shift', 'K'], true)).toEqual(['⌘', '⇧', 'K']);

		saveKeybindings({ [Shortcut.SEARCH]: 'Cmd+Shift+F' });
		const loaded = loadKeybindings();
		expect(loaded[Shortcut.SEARCH]).toBe('Cmd+Shift+F');
		resetKeybindings();
		expect(loadKeybindings()[Shortcut.SEARCH]).toBe(DEFAULT_KEYBINDINGS[Shortcut.SEARCH]);
	});
});
