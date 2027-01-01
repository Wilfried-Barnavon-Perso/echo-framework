// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

const embedWindows = new WeakSet<Window>();

const ALLOWED_EXTERNAL_MAP_URL_RE =
	/^https:\/\/(?:(?:www\.|maps\.)?google\.[a-z.]{2,6}\/maps|maps\.app\.goo\.gl\/)/i;

export function registerEmbedWindow(win: Window | null | undefined): void {
	if (win && typeof win === 'object') {
		embedWindows.add(win);
	}
}

export function unregisterEmbedWindow(win: Window | null | undefined): void {
	if (win && typeof win === 'object') {
		embedWindows.delete(win);
	}
}

export function isEmbedWindow(win: unknown): win is Window {
	return !!win && typeof win === 'object' && embedWindows.has(win as Window);
}

export function isAllowedExternalMapUrl(url: string | null | undefined): boolean {
	if (!url || typeof url !== 'string') return false;
	return ALLOWED_EXTERNAL_MAP_URL_RE.test(url.trim());
}
