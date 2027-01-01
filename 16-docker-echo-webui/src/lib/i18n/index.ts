// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import i18next from 'i18next';
import resourcesToBackend from 'i18next-resources-to-backend';
import LanguageDetector from 'i18next-browser-languagedetector';
import type { i18n as i18nType } from 'i18next';
import { writable } from 'svelte/store';
import dayjs, { getDayjsLocale } from '$lib/dayjs';
import type { I18nOverrides } from '$lib/utils/translationDictionary';
import languages from './locales/languages.json';

const LOCALE_COOKIE_NAME = 'echo_locale';
const catalogCache = new Map<string, Record<string, string>>();
let overrides: I18nOverrides = {};

const languageCodes = languages.map(({ code }) => code);

function normalizeBundleCode(code?: string | null): string {
	if (!code || typeof code !== 'string') return 'en-US';
	const cleaned = code.trim();
	const exact = languageCodes.find((bundle) => bundle.toLowerCase() === cleaned.toLowerCase());
	if (exact) return exact;
	const base = cleaned.split(/[-_]/)[0].toLowerCase();
	const byBase = languageCodes.find((bundle) => bundle.split('-')[0].toLowerCase() === base);
	return byBase ?? 'en-US';
}

function syncLocaleCookie(lang: string): void {
	if (typeof document === 'undefined' || typeof location === 'undefined') return;
	const base = `Path=/; Max-Age=31536000; SameSite=Lax`;
	const host = location.hostname;
	if (host.startsWith('ui.')) {
		const rootDomain = host.slice(3);
		document.cookie = `${LOCALE_COOKIE_NAME}=${encodeURIComponent(lang)}; Domain=.${rootDomain}; ${base}`;
	} else {
		document.cookie = `${LOCALE_COOKIE_NAME}=${encodeURIComponent(lang)}; ${base}`;
	}
}

export const loadEchoCatalog = async (language: string): Promise<Record<string, string>> => {
	if (typeof fetch === 'undefined') {
		return {};
	}
	const bundle = normalizeBundleCode(language);
	const cached = catalogCache.get(bundle);
	if (cached) {
		return cached;
	}
	try {
		const res = await fetch(`/echo/v1/i18n/${encodeURIComponent(bundle)}`, {
			credentials: 'same-origin',
			cache: 'no-store'
		});
		if (!res.ok) return {};
		const data = await res.json();
		if (data && typeof data === 'object' && !Array.isArray(data)) {
			const catalog = data as Record<string, string>;
			if (Object.keys(catalog).length > 0) {
				catalogCache.set(bundle, catalog);
			}
			return catalog;
		}
		return {};
	} catch {
		return {};
	}
};

export const clearI18nCatalogCache = (): void => {
	catalogCache.clear();
};

const loadResource = async (language: string): Promise<Record<string, string>> => {
	const bundle = normalizeBundleCode(language);
	const [fallbackCatalog, activeCatalog] =
		bundle === 'en-US'
			? [await loadEchoCatalog('en-US'), {}]
			: await Promise.all([loadEchoCatalog('en-US'), loadEchoCatalog(bundle)]);
	return {
		...fallbackCatalog,
		...activeCatalog,
		...(overrides['en-US'] ?? {}),
		...(overrides[bundle] ?? {})
	};
};

export const updateI18n = async (value: I18nOverrides = {}): Promise<void> => {
	overrides = value;
	const langs = Object.keys(i18next.store?.data ?? {});
	const targets = langs.length > 0 ? langs : ['en-US'];
	const resources = await Promise.all(
		targets.map(async (language) => ({
			language,
			resource: await loadResource(language)
		}))
	);
	for (const { language, resource } of resources) {
		i18next.removeResourceBundle(language, 'translation');
		i18next.addResourceBundle(language, 'translation', resource, true, true);
	}
	i18n.set(i18next);
};

const createI18nStore = (instance: i18nType) => {
	const store = writable(instance);
	instance.on('initialized', () => store.set(instance));
	instance.on('loaded', () => store.set(instance));
	instance.on('added', () => store.set(instance));
	instance.on('languageChanged', (lang) => {
		dayjs.locale(getDayjsLocale(lang));
		if (typeof document !== 'undefined') {
			document.documentElement.setAttribute('lang', lang);
		}
		store.set(instance);
	});
	return store;
};

const createIsLoadingStore = (instance: i18nType) => {
	const store = writable(false);
	instance.on('loaded', (resources) => {
		store.set(Object.keys(resources).length === 0);
	});
	instance.on('failedLoading', () => {
		store.set(true);
	});
	return store;
};

const i18n = createI18nStore(i18next);
export const isLoading = createIsLoadingStore(i18next);

export const initI18n = (
	defaultLocale?: string,
	initialOverrides: I18nOverrides = {}
): void => {
	overrides = initialOverrides;
	const detected =
		defaultLocale ||
		(typeof localStorage !== 'undefined' ? localStorage.getItem('locale') : null) ||
		undefined;

	i18next
		.use(
			resourcesToBackend(async (language: string) => {
				return loadResource(language);
			})
		)
		.use(LanguageDetector)
		.init({
			debug: false,
			detection: {
				order: ['querystring', 'localStorage', 'navigator'],
				caches: ['localStorage'],
				lookupLocalStorage: 'locale'
			},
			lng: detected ? normalizeBundleCode(detected) : undefined,
			fallbackLng: {
				fr: ['fr-FR', 'en-US'],
				pt: ['pt-PT', 'en-US'],
				es: ['es-ES', 'en-US'],
				de: ['de-DE', 'en-US'],
				it: ['it-IT', 'en-US'],
				default: ['en-US']
			},
			supportedLngs: languageCodes,
			nsSeparator: false,
			keySeparator: false,
			interpolation: {
				escapeValue: false
			}
		});

	const activeLang = normalizeBundleCode(i18next.resolvedLanguage || i18next.language || detected);
	dayjs.locale(getDayjsLocale(activeLang));
	if (typeof document !== 'undefined') {
		document.documentElement.setAttribute('lang', activeLang);
	}
	syncLocaleCookie(activeLang);
};

export const getLanguages = async (): Promise<Array<{ code: string; title: string }>> => {
	return [...languages];
};

export const changeLanguage = async (lang: string): Promise<void> => {
	const bundle = normalizeBundleCode(lang);
	if (typeof localStorage !== 'undefined') {
		localStorage.setItem('locale', bundle);
	}
	syncLocaleCookie(bundle);
	await i18next.changeLanguage(bundle);
};

export { normalizeBundleCode };
export default i18n;
