// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { afterEach, describe, expect, it, vi } from 'vitest';
import {
	clearI18nCatalogCache,
	getLanguages,
	loadEchoCatalog,
	normalizeBundleCode
} from '$lib/i18n';

describe('v7_ui i18n sovereign catalog', () => {
	afterEach(() => {
		clearI18nCatalogCache();
		vi.unstubAllGlobals();
	});

	it('exposes exactly the 6 sovereign locales without dg-DG', async () => {
		const langs = await getLanguages();
		const codes = langs.map((l) => l.code);
		expect(codes).toEqual(['en-US', 'fr-FR', 'es-ES', 'de-DE', 'it-IT', 'pt-PT']);
		expect(codes).not.toContain('dg-DG');
	});

	it('normalizes language codes with fallbacks to fr-FR, pt-PT and en-US', () => {
		expect(normalizeBundleCode('fr')).toBe('fr-FR');
		expect(normalizeBundleCode('fr-CA')).toBe('fr-FR');
		expect(normalizeBundleCode('pt')).toBe('pt-PT');
		expect(normalizeBundleCode('pt-BR')).toBe('pt-PT');
		expect(normalizeBundleCode('de_DE')).toBe('de-DE');
		expect(normalizeBundleCode('ja-JP')).toBe('en-US');
		expect(normalizeBundleCode(undefined)).toBe('en-US');
	});

	it('loads and caches catalog from /echo/v1/i18n/{lang}', async () => {
		const mockFetch = vi.fn(async () => ({
			ok: true,
			json: async () => ({ 'echo.shell.common.copy': 'Copier' })
		}));
		vi.stubGlobal('fetch', mockFetch);

		const first = await loadEchoCatalog('fr');
		const second = await loadEchoCatalog('fr-FR');
		expect(first['echo.shell.common.copy']).toBe('Copier');
		expect(second['echo.shell.common.copy']).toBe('Copier');
		expect(mockFetch).toHaveBeenCalledTimes(1);
		expect(mockFetch).toHaveBeenCalledWith(
			'/echo/v1/i18n/fr-FR',
			expect.objectContaining({ credentials: 'same-origin', cache: 'no-store' })
		);
	});
});
