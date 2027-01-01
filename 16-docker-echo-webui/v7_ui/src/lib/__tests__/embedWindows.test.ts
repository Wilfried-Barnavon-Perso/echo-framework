// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	isAllowedExternalMapUrl,
	isEmbedWindow,
	registerEmbedWindow,
	unregisterEmbedWindow
} from '$lib/utils/embedWindows';

describe('embedWindows', () => {
	it('tracks registered embed windows in a WeakSet', () => {
		const fakeWin = {} as Window;
		expect(isEmbedWindow(fakeWin)).toBe(false);
		expect(isEmbedWindow(null)).toBe(false);

		registerEmbedWindow(fakeWin);
		expect(isEmbedWindow(fakeWin)).toBe(true);

		unregisterEmbedWindow(fakeWin);
		expect(isEmbedWindow(fakeWin)).toBe(false);
	});

	it('validates Google Maps URLs against strict allowlist', () => {
		expect(isAllowedExternalMapUrl('https://www.google.com/maps/place/Paris')).toBe(true);
		expect(isAllowedExternalMapUrl('https://maps.google.fr/maps?q=48.85,2.35')).toBe(true);
		expect(isAllowedExternalMapUrl('https://maps.app.goo.gl/abc123')).toBe(true);

		expect(isAllowedExternalMapUrl('http://www.google.com/maps/place/Paris')).toBe(false);
		expect(isAllowedExternalMapUrl('https://evil.example.com/maps')).toBe(false);
		expect(isAllowedExternalMapUrl('https://google.com/search?q=maps')).toBe(false);
		expect(isAllowedExternalMapUrl('javascript:alert(1)')).toBe(false);
		expect(isAllowedExternalMapUrl('')).toBe(false);
	});
});
