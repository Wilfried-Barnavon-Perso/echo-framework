import i18next from 'i18next';
import resourcesToBackend from 'i18next-resources-to-backend';
import LanguageDetector from 'i18next-browser-languagedetector';
import type { i18n as i18nType } from 'i18next';
import { writable } from 'svelte/store';
import dayjs, { getDayjsLocale } from '$lib/dayjs';
import type { I18nOverrides } from '$lib/utils/translationDictionary';

import { assembleSettingsTranslations } from './settings-translations';
import languages from './locales/languages.json';

let overrides: I18nOverrides = {};

// [ECHO-V6-HOOK]
const echoCatalogCache = new Map<string, Record<string, string>>();
const loadEchoCatalog = async (language: string): Promise<Record<string, string>> => {
	if (typeof window === 'undefined' || typeof fetch === 'undefined') {
		return {};
	}
	const cached = echoCatalogCache.get(language);
	if (cached) {
		return cached;
	}
	try {
		const res = await fetch(`/echo/v1/i18n/${encodeURIComponent(language)}`, {
			credentials: 'same-origin',
			cache: 'no-store'
		});
		if (!res.ok) return {};
		const data = await res.json();
		if (data && typeof data === 'object' && !Array.isArray(data)) {
			const catalog = data as Record<string, string>;
			if (Object.keys(catalog).length > 0) {
				echoCatalogCache.set(language, catalog);
			}
			return catalog;
		}
		return {};
	} catch {
		return {};
	}
};

export const loadBundledResource = async (language: string): Promise<Record<string, string>> => {
	const [upstreamModule, echoCatalog] = await Promise.all([
		import(`./locales/${language}/translation.json`),
		loadEchoCatalog(language)
	]);
	return {
		...(upstreamModule.default ?? {}),
		...echoCatalog
	};
};

const loadResource = async (language: string) =>
	assembleSettingsTranslations(
		await loadBundledResource(language),
		await loadBundledResource('en-US'),
		overrides[language],
		overrides['en-US']
	);

export const updateI18n = async (value: I18nOverrides = {}) => {
	overrides = value;
	const resources = await Promise.all(
		Object.keys(i18next.store?.data ?? {}).map(async (language) => ({
			language,
			resource: await loadResource(language)
		}))
	);
	for (const { language, resource } of resources) {
		i18next.removeResourceBundle(language, 'translation');
		i18next.addResourceBundle(language, 'translation', resource);
	}
	i18n.set(i18next);
};

const createI18nStore = (i18n: i18nType) => {
	const i18nWritable = writable(i18n);

	i18n.on('initialized', () => {
		i18nWritable.set(i18n);
	});
	i18n.on('loaded', () => {
		i18nWritable.set(i18n);
	});
	i18n.on('added', () => i18nWritable.set(i18n));
	i18n.on('languageChanged', (lang) => {
		dayjs.locale(getDayjsLocale(lang));
		i18nWritable.set(i18n);
		if (typeof document !== 'undefined') {
			document.documentElement.setAttribute('lang', lang);
		}
	});
	return i18nWritable;
};

const createIsLoadingStore = (i18n: i18nType) => {
	const isLoading = writable(false);

	// if loaded resources are empty || {}, set loading to true
	i18n.on('loaded', (resources) => {
		// console.log('loaded:', resources);
		isLoading.set(Object.keys(resources).length === 0);
	});

	// if resources failed loading, set loading to true
	i18n.on('failedLoading', () => {
		isLoading.set(true);
	});

	return isLoading;
};

const languageCodes = languages.map(({ code }) => code);

const toBundleCode = (code: string) => {
	const ownBundle = languageCodes.find((bundle) => bundle.toLowerCase() === code.toLowerCase());
	if (ownBundle) return ownBundle;
	const baseLanguage = code.split('-')[0].toLowerCase();
	const primaryBundle = `${baseLanguage}-${baseLanguage.toUpperCase()}`;
	if (languageCodes.includes(primaryBundle)) return primaryBundle;
	// the first sibling of a regional code can be another script (zh-HK would get zh-CN)
	if (code.includes('-')) return code;
	return languageCodes.find((bundle) => bundle.startsWith(`${baseLanguage}-`)) ?? code;
};

const syncEchoLocaleCookie = (lang: string | undefined | null) => {
	if (typeof document === 'undefined' || !lang) return;
	const shortLang = lang.trim().split('-')[0].toLowerCase();
	if (!shortLang) return;
	const encoded = encodeURIComponent(shortLang);
	document.cookie = `echo_locale=${encoded}; Path=/; Max-Age=31536000; SameSite=Lax`;
	const host = typeof location !== 'undefined' ? location.hostname : '';
	if (host && host.startsWith('ui.') && host.split('.').length >= 3) {
		const rootDomain = host.slice(3);
		document.cookie = `echo_locale=${encoded}; Path=/; Domain=.${rootDomain}; Max-Age=31536000; SameSite=Lax`;
	}
};

export const initI18n = (defaultLocale?: string, value: I18nOverrides = {}) => {
	overrides = value;
	const detector = new LanguageDetector();
	detector.addDetector({ name: 'defaultLocale', lookup: () => defaultLocale });

	i18next.off('languageChanged', syncEchoLocaleCookie);
	i18next.on('languageChanged', syncEchoLocaleCookie);

	return i18next
		.use(resourcesToBackend(loadResource))
		.use(detector)
		.init({
			debug: false,
			detection: {
				order: ['querystring', 'localStorage', 'defaultLocale', 'navigator'],
				caches: ['localStorage'],
				lookupQuerystring: 'lang',
				lookupLocalStorage: 'locale',
				convertDetectedLanguage: toBundleCode
			},
			fallbackLng: {
				fr: ['fr-FR'],
				pt: ['pt-PT'],
				default: ['en-US']
			},
			ns: 'translation',
			keySeparator: false,
			nsSeparator: false,
			returnEmptyString: false,
			interpolation: {
				escapeValue: false // not needed for svelte as it escapes by default
			}
		})
		.then((t) => {
			syncEchoLocaleCookie(i18next.resolvedLanguage || i18next.language);
			return t;
		});
};

const i18n = createI18nStore(i18next);
const isLoadingStore = createIsLoadingStore(i18next);

export const getLanguages = async () => languages;
// Serialize switches so a slower download cannot overwrite a newer selection.
let languageChange = Promise.resolve();
export const changeLanguage = (lang: string) => {
	const bundleLang = toBundleCode(lang);
	const change = languageChange.then(async () => {
		const res = await i18next.changeLanguage(bundleLang);
		syncEchoLocaleCookie(bundleLang);
		return res;
	});
	languageChange = change.then(
		() => {},
		() => {}
	);
	return change;
};

export default i18n;
export const isLoading = isLoadingStore;
