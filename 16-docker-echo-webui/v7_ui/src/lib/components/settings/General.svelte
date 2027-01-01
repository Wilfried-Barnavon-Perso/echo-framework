<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { SOVEREIGN_THEMES } from '$lib/constants';
	import { settings, theme } from '$lib/stores';
	import { changeLanguage, normalizeBundleCode } from '$lib/i18n';
	import { setTheme } from '$lib/utils/theme';
	import { SUPPORTED_CURRENCIES, CURRENCY_SYMBOLS, normalizeEchoCurrency } from '$lib/utils/echo/currency';
	import type { SovereignTheme } from '$lib/types';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		saveSettings
	}: {
		saveSettings?: (patch: Record<string, unknown>) => Promise<void> | void;
	} = $props();

	const LOCALE_OPTIONS = [
		{ code: 'fr', bundle: 'fr-FR', label: 'Français (fr)' },
		{ code: 'en', bundle: 'en-US', label: 'English (en)' },
		{ code: 'es', bundle: 'es-ES', label: 'Español (es)' },
		{ code: 'de', bundle: 'de-DE', label: 'Deutsch (de)' },
		{ code: 'it', bundle: 'it-IT', label: 'Italiano (it)' },
		{ code: 'pt', bundle: 'pt-PT', label: 'Português (pt)' }
	] as const;

	const themeLabels: Record<SovereignTheme, string> = {
		system: 'Système',
		light: 'Clair',
		dark: 'Sombre',
		'oled-dark': 'Sombre OLED'
	};

	let selectedTheme = $state<SovereignTheme>('system');
	let selectedLocale = $state('fr-FR');
	let selectedCurrency = $state('');

	$effect(() => {
		selectedTheme = $theme;
		const active = normalizeBundleCode($i18n.resolvedLanguage || $i18n.language || 'fr-FR');
		selectedLocale = LOCALE_OPTIONS.some((o) => o.bundle === active) ? active : 'fr-FR';
		selectedCurrency = normalizeEchoCurrency($settings?.echoCurrency ?? null) ?? '';
	});

	async function onThemeChange(next: string) {
		const applied = setTheme(next);
		selectedTheme = applied;
		await saveSettings?.({ theme: applied });
	}

	async function onLocaleChange(nextBundle: string) {
		selectedLocale = nextBundle;
		await changeLanguage(nextBundle);
		await saveSettings?.({ locale: nextBundle });
		toast.success($i18n.t('echo.settings.saved', { defaultValue: 'Paramètres enregistrés.' }));
	}

	async function onCurrencyChange(nextCurrency: string) {
		const normalized = nextCurrency ? normalizeEchoCurrency(nextCurrency) ?? '' : '';
		selectedCurrency = normalized;
		await saveSettings?.({ echoCurrency: normalized || undefined });
	}
</script>

<div class="space-y-5 text-xs text-gray-800 dark:text-gray-200">
	<section class="space-y-3">
		<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.settings.tab_general', { defaultValue: 'Général' })}
		</h3>

		<div class="flex flex-col gap-1.5 sm:flex-row sm:items-center sm:justify-between">
			<label for="settings-general-theme" class="font-medium">
				{$i18n.t('echo.settings.theme_label', { defaultValue: 'Thème' })}
			</label>
			<select
				id="settings-general-theme"
				name="theme"
				value={selectedTheme}
				onchange={(e) => void onThemeChange((e.currentTarget as HTMLSelectElement).value)}
				class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 sm:w-56 dark:border-gray-700 dark:bg-gray-800"
			>
				{#each SOVEREIGN_THEMES as value (value)}
					<option {value}>
						{$i18n.t(`echo.settings.theme_${value.replace('-', '_')}`, {
							defaultValue: themeLabels[value]
						})}
					</option>
				{/each}
			</select>
		</div>

		<div class="flex flex-col gap-1.5 sm:flex-row sm:items-center sm:justify-between">
			<label for="settings-general-locale" class="font-medium">
				{$i18n.t('echo.settings.language_label', { defaultValue: 'Langue' })}
			</label>
			<select
				id="settings-general-locale"
				name="locale"
				value={selectedLocale}
				onchange={(e) => void onLocaleChange((e.currentTarget as HTMLSelectElement).value)}
				class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 sm:w-56 dark:border-gray-700 dark:bg-gray-800"
			>
				{#each LOCALE_OPTIONS as option (option.bundle)}
					<option value={option.bundle}>{option.label}</option>
				{/each}
			</select>
		</div>

		<div class="flex flex-col gap-1.5 sm:flex-row sm:items-start sm:justify-between">
			<div class="space-y-0.5">
				<label for="settings-general-currency" class="font-medium">
					{$i18n.t('echo.settings.currency_label', { defaultValue: 'Devise' })}
				</label>
				<p class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.settings.currency_description', {
						defaultValue: 'Devise utilisée pour l’affichage des coûts estimés.'
					})}
				</p>
			</div>
			<select
				id="settings-general-currency"
				name="echoCurrency"
				value={selectedCurrency}
				onchange={(e) => void onCurrencyChange((e.currentTarget as HTMLSelectElement).value)}
				class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 sm:w-56 dark:border-gray-700 dark:bg-gray-800"
			>
				<option value="">
					{$i18n.t('echo.settings.currency_server_default', { currency: 'USD', defaultValue: 'Défaut serveur' })}
				</option>
				{#each SUPPORTED_CURRENCIES as cur (cur)}
					<option value={cur}>{cur} ({CURRENCY_SYMBOLS[cur]})</option>
				{/each}
			</select>
		</div>
	</section>
</div>
