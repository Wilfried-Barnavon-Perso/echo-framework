<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import {
		CONFIGURABLE_SHORTCUTS,
		SHORTCUT_DEFINITIONS,
		eventToChord,
		formatChord,
		keybindings,
		resetKeybindings,
		saveKeybindings,
		type ConfigurableShortcut
	} from '$lib/shortcuts';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let recording = $state<ConfigurableShortcut | null>(null);
	let filter = $state('');

	const filtered = $derived(
		CONFIGURABLE_SHORTCUTS.filter((id) => {
			if (!filter.trim()) return true;
			const def = SHORTCUT_DEFINITIONS[id];
			const needle = filter.trim().toLowerCase();
			return (
				id.toLowerCase().includes(needle) ||
				def.category.toLowerCase().includes(needle) ||
				$i18n.t(def.labelKey, { defaultValue: id }).toLowerCase().includes(needle)
			);
		})
	);

	function handleCapture(event: KeyboardEvent, id: ConfigurableShortcut) {
		event.preventDefault();
		event.stopPropagation();
		if (event.key === 'Escape' && !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey) {
			recording = null;
			return;
		}
		const chord = eventToChord(event);
		if (!chord) return;
		saveKeybindings({ [id]: chord });
		recording = null;
	}

	function clearShortcut(id: ConfigurableShortcut) {
		saveKeybindings({ [id]: '' });
	}
</script>

<div class="space-y-4 text-xs text-gray-800 dark:text-gray-200">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.settings.tab_shortcuts', { defaultValue: 'Raccourcis' })}
		</h3>
		<button
			type="button"
			onclick={() => resetKeybindings()}
			class="rounded-lg border border-gray-200 px-2.5 py-1 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
		>
			{$i18n.t('echo.settings.shortcuts_reset', { defaultValue: 'Réinitialiser' })}
		</button>
	</div>

	<input
		id="settings-shortcuts-filter"
		name="shortcutFilter"
		type="search"
		bind:value={filter}
		placeholder={$i18n.t('echo.settings.shortcuts_search', { defaultValue: 'Filtrer les raccourcis…' })}
		class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-800"
	/>

	<div class="divide-y divide-gray-200/70 rounded-xl border border-gray-200/80 dark:divide-gray-800 dark:border-gray-800">
		{#each filtered as id (id)}
			{@const def = SHORTCUT_DEFINITIONS[id]}
			{@const chord = $keybindings[id] ?? ''}
			<div class="flex items-center justify-between gap-3 px-3 py-2">
				<div class="min-w-0">
					<div class="truncate font-medium">
						{$i18n.t(def.labelKey, { defaultValue: id })}
					</div>
					<div class="text-[10px] uppercase tracking-wide text-gray-400">{def.category}</div>
				</div>
				<div class="flex shrink-0 items-center gap-1.5">
					<button
						type="button"
						onclick={() => (recording = recording === id ? null : id)}
						onkeydown={(e) => {
							if (recording === id) handleCapture(e, id);
						}}
						class="min-w-[88px] rounded-md border px-2 py-1 font-mono text-[11px] {recording === id
							? 'border-sky-500 bg-sky-50 text-sky-700 dark:bg-sky-950/40 dark:text-sky-300'
							: 'border-gray-200 bg-gray-50 text-gray-700 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-200'}"
					>
						{#if recording === id}
							{$i18n.t('echo.settings.shortcuts_press', { defaultValue: 'Appuyez…' })}
						{:else if chord}
							{formatChord(chord)}
						{:else}
							—
						{/if}
					</button>
					{#if chord}
						<button
							type="button"
							aria-label={$i18n.t('echo.settings.shortcuts_clear', { defaultValue: 'Effacer' })}
							onclick={() => clearShortcut(id)}
							class="rounded px-1.5 py-1 text-gray-400 hover:bg-gray-100 hover:text-gray-700 dark:hover:bg-gray-800"
						>
							×
						</button>
					{/if}
				</div>
			</div>
		{/each}
	</div>
</div>
