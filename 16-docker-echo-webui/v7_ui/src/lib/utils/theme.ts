// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { SOVEREIGN_THEMES } from '$lib/constants';
import { theme } from '$lib/stores';
import type { SovereignTheme } from '$lib/types';

const OLED_GRAY_VARS: Record<string, string> = {
	'--color-gray-800': '#101010',
	'--color-gray-850': '#050505',
	'--color-gray-900': '#000000',
	'--color-gray-950': '#000000'
};

export function normalizeTheme(value: unknown): SovereignTheme {
	if (typeof value === 'string') {
		const candidate = value.trim() as SovereignTheme;
		if ((SOVEREIGN_THEMES as readonly string[]).includes(candidate)) {
			return candidate;
		}
	}
	return 'system';
}

export function resolveIsDark(value: SovereignTheme, prefersDark = false): boolean {
	if (value === 'system') return prefersDark;
	return value !== 'light';
}

export function applyTheme(value: SovereignTheme): void {
	if (typeof document === 'undefined' || typeof window === 'undefined') return;
	const prefersDark = window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? false;
	const isDark = resolveIsDark(value, prefersDark);
	const root = document.documentElement;

	root.classList.toggle('dark', isDark);
	root.classList.toggle('light', !isDark);

	for (const [cssVar, color] of Object.entries(OLED_GRAY_VARS)) {
		if (value === 'oled-dark') {
			root.style.setProperty(cssVar, color);
		} else {
			root.style.removeProperty(cssVar);
		}
	}

	const themeColor = value === 'oled-dark' ? '#000000' : isDark ? '#171717' : '#ffffff';
	document.querySelector('meta[name="theme-color"]')?.setAttribute('content', themeColor);
}

export function setTheme(value: unknown): SovereignTheme {
	const normalized = normalizeTheme(value);
	if (typeof localStorage !== 'undefined') {
		localStorage.setItem('theme', normalized);
	}
	theme.set(normalized);
	applyTheme(normalized);
	return normalized;
}
