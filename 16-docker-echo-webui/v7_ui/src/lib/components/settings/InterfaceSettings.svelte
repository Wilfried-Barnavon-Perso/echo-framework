<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import type { EchoHostSettings } from '$lib/types';
	import { setAppFontFamily, setHighContrastMode, setTextScale } from '$lib/utils/text-scale';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		values = $bindable<EchoHostSettings>({}),
		prefix = 'ui-settings',
		onChange
	}: {
		values?: EchoHostSettings;
		prefix?: string;
		onChange?: (patch: EchoHostSettings) => void;
	} = $props();

	function setBool(key: string, next: boolean) {
		values = { ...values, [key]: next };
		if (key === 'highContrastMode') setHighContrastMode(next);
		onChange?.({ [key]: next });
	}

	function setNum(key: string, next: number) {
		values = { ...values, [key]: next };
		if (key === 'textScale') setTextScale(next);
		onChange?.({ [key]: next });
	}

	function setStr(key: string, next: string) {
		values = { ...values, [key]: next };
		if (key === 'fontFamily') setAppFontFamily(next);
		onChange?.({ [key]: next });
	}

	const sections = [
		{
			id: 'UI',
			titleKey: 'echo.settings.section_ui',
			fallback: 'UI',
			toggles: [
				{ key: 'highContrastMode', label: 'Contraste élevé', fallback: 'Contraste élevé' },
				{ key: 'widescreenMode', label: 'Mode écran large', fallback: 'Mode écran large' },
				{ key: 'landingPageMode', label: 'Écran d’accueil compact', fallback: 'Écran d’accueil compact' }
			]
		},
		{
			id: 'Chat',
			titleKey: 'echo.settings.section_chat',
			fallback: 'Chat',
			toggles: [
				{ key: 'chatBubble', label: 'Bulles de conversation', fallback: 'Bulles de conversation' },
				{ key: 'renderMarkdownInAssistantMessages', label: 'Rendu Markdown (assistant)', fallback: 'Rendu Markdown (assistant)' },
				{ key: 'renderMarkdownInUserMessages', label: 'Rendu Markdown (utilisateur)', fallback: 'Rendu Markdown (utilisateur)' },
				{ key: 'showFloatingActionButtons', label: 'Boutons d’action flottants', fallback: 'Boutons d’action flottants' },
				{ key: 'autoFollowUps', label: 'Suggestions de relance', fallback: 'Suggestions de relance' }
			]
		},
		{
			id: 'Input',
			titleKey: 'echo.settings.section_input',
			fallback: 'Input',
			toggles: [
				{ key: 'richTextInput', label: 'Éditeur de texte enrichi', fallback: 'Éditeur de texte enrichi' },
				{ key: 'showFormattingToolbar', label: 'Barre de mise en forme', fallback: 'Barre de mise en forme' },
				{ key: 'ctrlEnterToSend', label: 'Ctrl+Entrée pour envoyer', fallback: 'Ctrl+Entrée pour envoyer' },
				{ key: 'largeTextAsFile', label: 'Convertir les longs textes en fichier', fallback: 'Convertir les longs textes en fichier' }
			]
		},
		{
			id: 'Voice',
			titleKey: 'echo.settings.section_voice',
			fallback: 'Voice',
			toggles: [
				{ key: 'showVoiceButton', label: 'Afficher le bouton vocal', fallback: 'Afficher le bouton vocal' },
				{ key: 'voiceAutoStartListening', label: 'Écoute automatique', fallback: 'Écoute automatique' }
			]
		},
		{
			id: 'File',
			titleKey: 'echo.settings.section_file',
			fallback: 'File',
			toggles: [
				{ key: 'showFilePreview', label: 'Aperçu intégré des fichiers', fallback: 'Aperçu intégré des fichiers' },
				{ key: 'extractTextOnUpload', label: 'Extraction texte au téléversement', fallback: 'Extraction texte au téléversement' }
			]
		}
	] as const;
</script>

<div class="space-y-4 text-xs text-gray-800 dark:text-gray-200">
	{#each sections as section (section.id)}
		<section
			data-section={section.id}
			class="rounded-xl border border-gray-200/80 p-3.5 dark:border-gray-800"
		>
			<h4 class="mb-2.5 text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400">
				{$i18n.t(section.titleKey, { defaultValue: section.fallback })}
			</h4>

			<div class="space-y-2">
				{#each section.toggles as item (item.key)}
					{@const inputId = `${prefix}-${section.id.toLowerCase()}-${item.key}`}
					<label
						for={inputId}
						class="flex cursor-pointer items-center justify-between gap-3 py-0.5"
					>
						<span>{$i18n.t(`echo.settings.iface_${item.key}`, { defaultValue: item.fallback })}</span>
						<input
							id={inputId}
							name={item.key}
							type="checkbox"
							checked={Boolean(values[item.key])}
							onchange={(e) => setBool(item.key, (e.currentTarget as HTMLInputElement).checked)}
							class="size-4 accent-gray-900 dark:accent-white"
						/>
					</label>
				{/each}

				{#if section.id === 'UI'}
					<div class="flex items-center justify-between gap-3 pt-1">
						<label for={`${prefix}-ui-text-scale`}>
							{$i18n.t('echo.settings.text_scale', { defaultValue: 'Échelle de texte' })}
							({Math.round((Number(values.textScale ?? 1)) * 100)} %)
						</label>
						<input
							id={`${prefix}-ui-text-scale`}
							name="textScale"
							type="range"
							min="0.8"
							max="1.5"
							step="0.05"
							value={Number(values.textScale ?? 1)}
							oninput={(e) => setNum('textScale', Number((e.currentTarget as HTMLInputElement).value))}
							class="w-36 accent-gray-900 dark:accent-white"
						/>
					</div>

					<div class="flex flex-col gap-1 pt-1 sm:flex-row sm:items-center sm:justify-between">
						<label for={`${prefix}-ui-font-family`}>
							{$i18n.t('echo.settings.font_family', { defaultValue: 'Police personnalisée' })}
						</label>
						<input
							id={`${prefix}-ui-font-family`}
							name="fontFamily"
							type="text"
							placeholder="Inter, system-ui"
							value={String(values.fontFamily ?? '')}
							onchange={(e) => setStr('fontFamily', (e.currentTarget as HTMLInputElement).value)}
							class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1 text-xs outline-none focus:border-gray-400 sm:w-52 dark:border-gray-700 dark:bg-gray-800"
						/>
					</div>
				{/if}
			</div>
		</section>
	{/each}
</div>
