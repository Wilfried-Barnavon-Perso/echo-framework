// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export const setTextScale = (scale: number): void => {
	if (typeof document === 'undefined') return;
	document.documentElement.style.setProperty('--app-text-scale', `${scale}`);
};

export const normalizeAppFontFamily = (fontFamily?: string | null): string =>
	typeof fontFamily === 'string'
		? fontFamily.trim().replace(/[\u0000-\u001f\u007f]/g, '')
		: '';

export const setAppFontFamily = (fontFamily?: string | null): void => {
	if (typeof document === 'undefined') return;
	const normalized = normalizeAppFontFamily(fontFamily);
	if (!normalized) {
		document.documentElement.style.removeProperty('--app-font-family');
		return;
	}
	document.documentElement.style.setProperty(
		'--app-font-family',
		`"${normalized.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`
	);
};

export const setHighContrastMode = (enabled: boolean): void => {
	if (typeof document === 'undefined') return;
	document.documentElement.classList.toggle('high-contrast', enabled);
	const viewport = document.querySelector('meta[name="viewport"]');
	if (viewport) {
		viewport.setAttribute(
			'content',
			enabled
				? 'width=device-width, initial-scale=1, maximum-scale=5, viewport-fit=cover, interactive-widget=resizes-content'
				: 'width=device-width, initial-scale=1, maximum-scale=1, viewport-fit=cover, interactive-widget=resizes-content'
		);
	}
};
