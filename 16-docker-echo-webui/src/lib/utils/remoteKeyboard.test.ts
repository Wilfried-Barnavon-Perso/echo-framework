// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

import { afterEach, describe, expect, it, vi } from 'vitest';
import {
	buildRemoteKeyPayload,
	isCopyOrCutShortcut,
	isPasteShortcut,
	readBrowserClipboardText,
	writeBrowserClipboardText
} from './remoteKeyboard';

const makeKeyEvent = (overrides: Partial<KeyboardEvent> & { altGraph?: boolean } = {}): KeyboardEvent => {
	const { altGraph = false, ...rest } = overrides;
	return {
		code: 'KeyA',
		key: 'a',
		ctrlKey: false,
		altKey: false,
		shiftKey: false,
		metaKey: false,
		getModifierState: (modifier: string) => modifier === 'AltGraph' && altGraph,
		...rest
	} as unknown as KeyboardEvent;
};

describe('remoteKeyboard helpers', () => {
	afterEach(() => {
		vi.unstubAllGlobals();
	});

	it('buildRemoteKeyPayload extracts key, code, modifiers and AltGraph state', () => {
		const event = makeKeyEvent({
			code: 'Digit2',
			key: '@',
			ctrlKey: true,
			altKey: true,
			shiftKey: false,
			metaKey: false,
			altGraph: true
		});

		expect(buildRemoteKeyPayload(event, true)).toEqual({
			type: 'key',
			code: 'Digit2',
			key: '@',
			down: true,
			ctrl: true,
			alt: true,
			shift: false,
			meta: false,
			altGraph: true
		});

		expect(buildRemoteKeyPayload(makeKeyEvent({ getModifierState: undefined }), false)).toEqual({
			type: 'key',
			code: 'KeyA',
			key: 'a',
			down: false,
			ctrl: false,
			alt: false,
			shift: false,
			meta: false,
			altGraph: false
		});
	});

	it('isPasteShortcut detects Ctrl+V / Cmd+V without Alt', () => {
		expect(isPasteShortcut(makeKeyEvent({ key: 'v', ctrlKey: true }))).toBe(true);
		expect(isPasteShortcut(makeKeyEvent({ key: 'V', metaKey: true }))).toBe(true);
		expect(isPasteShortcut(makeKeyEvent({ key: 'v', ctrlKey: true, altKey: true }))).toBe(false);
		expect(isPasteShortcut(makeKeyEvent({ key: 'c', ctrlKey: true }))).toBe(false);
		expect(isPasteShortcut(makeKeyEvent({ key: 'v' }))).toBe(false);
	});

	it('isCopyOrCutShortcut detects Ctrl/Cmd + C or X without Alt', () => {
		expect(isCopyOrCutShortcut(makeKeyEvent({ key: 'c', ctrlKey: true }))).toBe(true);
		expect(isCopyOrCutShortcut(makeKeyEvent({ key: 'X', metaKey: true }))).toBe(true);
		expect(isCopyOrCutShortcut(makeKeyEvent({ key: 'c', ctrlKey: true, altKey: true }))).toBe(false);
		expect(isCopyOrCutShortcut(makeKeyEvent({ key: 'v', ctrlKey: true }))).toBe(false);
		expect(isCopyOrCutShortcut(makeKeyEvent({ key: 'a', ctrlKey: true }))).toBe(false);
	});

	it('readBrowserClipboardText returns text or empty string on error/unavailability', async () => {
		vi.stubGlobal('navigator', {
			clipboard: {
				readText: vi.fn().mockResolvedValue('hello clipboard')
			}
		});
		expect(await readBrowserClipboardText()).toBe('hello clipboard');

		vi.stubGlobal('navigator', {
			clipboard: {
				readText: vi.fn().mockRejectedValue(new Error('Permission denied'))
			}
		});
		expect(await readBrowserClipboardText()).toBe('');

		vi.stubGlobal('navigator', {});
		expect(await readBrowserClipboardText()).toBe('');
	});

	it('writeBrowserClipboardText returns boolean status', async () => {
		const writeText = vi.fn().mockResolvedValue(undefined);
		vi.stubGlobal('navigator', {
			clipboard: { writeText }
		});
		expect(await writeBrowserClipboardText('copied')).toBe(true);
		expect(writeText).toHaveBeenCalledWith('copied');

		vi.stubGlobal('navigator', {
			clipboard: {
				writeText: vi.fn().mockRejectedValue(new Error('Blocked'))
			}
		});
		expect(await writeBrowserClipboardText('copied')).toBe(false);

		vi.stubGlobal('navigator', {});
		expect(await writeBrowserClipboardText('copied')).toBe(false);
	});
});
