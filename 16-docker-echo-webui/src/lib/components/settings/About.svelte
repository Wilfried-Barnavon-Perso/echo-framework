<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import BuildVersion from '$lib/components/common/BuildVersion.svelte';
	import EchoChangelogModal from '$lib/components/common/EchoChangelogModal.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let showChangelog = $state(false);
</script>

<div class="space-y-4 text-xs text-gray-800 dark:text-gray-200">
	<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
		{$i18n.t('echo.settings.tab_about', { defaultValue: 'À propos' })}
	</h3>

	<div class="space-y-3 rounded-xl border border-gray-200/80 p-4 dark:border-gray-800">
		<div class="flex flex-wrap items-center justify-between gap-2">
			<div>
				<div class="text-sm font-semibold text-gray-900 dark:text-gray-100">ECHO Framework v7.0.0</div>
				<div class="mt-0.5"><BuildVersion /></div>
			</div>
			<button
				type="button"
				onclick={() => (showChangelog = true)}
				class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.changelog.open', { defaultValue: 'Notes de version' })}
			</button>
		</div>

		<div class="border-t border-gray-200/70 pt-3 dark:border-gray-800">
			<div class="font-medium text-gray-900 dark:text-gray-100">
				{$i18n.t('echo.admin.file_import_label', { defaultValue: 'Limite d’import de fichier' })}
			</div>
			<p class="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.admin.file_import_limit', { defaultValue: 'Taille maximale par fichier : 4 Go.' })}
			</p>
		</div>

		<div class="border-t border-gray-200/70 pt-3 dark:border-gray-800">
			<div class="font-medium text-gray-900 dark:text-gray-100">
				{$i18n.t('echo.settings.licenses_title', { defaultValue: 'Licences' })}
			</div>
			<p class="mt-1 text-[11px] leading-relaxed text-gray-600 dark:text-gray-300">
				ECHO Framework v7.0.0 — <strong>Apache License 2.0</strong>. Copyright (c) 2025-2026 Wilfried BARNAVON.
			</p>
			<p class="mt-1 text-[11px] leading-relaxed text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.settings.twemoji_notice', {
					defaultValue: 'Émojis graphiques Twemoji sous licence CC-BY 4.0.'
				})}
			</p>
		</div>
	</div>
</div>

<EchoChangelogModal bind:show={showChangelog} />
