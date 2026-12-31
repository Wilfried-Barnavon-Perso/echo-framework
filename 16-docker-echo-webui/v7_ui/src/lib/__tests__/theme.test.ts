// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { afterEach, describe, expect, it, vi } from 'vitest';
import { SOVEREIGN_THEMES } from '$lib/constants';
import { applyTheme, normalizeTheme, resolveIsDark, setTheme } from '$lib/utils/theme';

describe('v7_ui sovereign themes', () => {
	afterEach(() => {
		vi.unstubAllGlobals();
	});

	it('restricts themes to the 4 sovereign values without her', () => {
		expect([...SOVEREIGN_THEMES]).toEqual(['system', 'light', 'dark', 'oled-dark']);
		expect(normalizeTheme('her')).toBe('system');
		expect(normalizeTheme('oled-dark')).toBe('oled-dark');
		expect(normalizeTheme('light')).toBe('light');
		expect(normalizeTheme('dark')).toBe('dark');
		expect(normalizeTheme('unknown')).toBe('system');
	});

	it('resolves dark mode properly for system and explicit themes', () => {
		expect(resolveIsDark('system', true)).toBe(true);
		expect(resolveIsDark('system', false)).toBe(false);
		expect(resolveIsDark('light', true)).toBe(false);
		expect(resolveIsDark('dark', false)).toBe(true);
		expect(resolveIsDark('oled-dark', false)).toBe(true);
	});

	it('applies oled-dark CSS variables and clears them for light', () => {
		const classSet = new Set<string>();
		const styleMap = new Map<string, string>();
		let themeColor = '';
		vi.stubGlobal('window', {
			matchMedia: () => ({ matches: false })
		});
		vi.stubGlobal('localStorage', {
			setItem: vi.fn()
		});
		vi.stubGlobal('document', {
			documentElement: {
				classList: {
					toggle: (name: string, force: boolean) => {
						if (force) classSet.add(name);
						else classSet.delete(name);
					}
				},
				style: {
					setProperty: (k: string, v: string) => styleMap.set(k, v),
					removeProperty: (k: string) => styleMap.delete(k)
				}
			},
			querySelector: () => ({
				setAttribute: (_: string, v: string) => {
					themeColor = v;
				}
			})
		});

		expect(setTheme('oled-dark')).toBe('oled-dark');
		expect(classSet.has('dark')).toBe(true);
		expect(styleMap.get('--color-gray-900')).toBe('#000000');
		expect(styleMap.get('--color-gray-800')).toBe('#101010');
		expect(themeColor).toBe('#000000');

		applyTheme('light');
		expect(classSet.has('light')).toBe(true);
		expect(styleMap.has('--color-gray-900')).toBe(false);
		expect(themeColor).toBe('#ffffff');
	});
});
