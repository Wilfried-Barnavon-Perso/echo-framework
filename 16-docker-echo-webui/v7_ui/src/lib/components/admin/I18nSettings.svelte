<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import {
		entriesToI18n,
		i18nToEntries,
		type I18nEntry,
		type I18nOverrides
	} from '$lib/utils/translationDictionary';
	import TranslationTable from '$lib/components/common/TranslationTable.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
	const LOCALES = ['fr-FR', 'en-US', 'es-ES', 'de-DE', 'it-IT', 'pt-PT'];

	let {
		value = $bindable<I18nOverrides>({}),
		onSave
	}: {
		value?: I18nOverrides;
		onSave?: (next: I18nOverrides) => Promise<void> | void;
	} = $props();

	let entries = $state<I18nEntry[]>([]);
	let newKey = $state('');

	$effect(() => {
		entries = i18nToEntries(value ?? {});
	});

	function addRow() {
		const trimmed = newKey.trim();
		if (!trimmed) return;
		if (entries.some((e) => e.content === trimmed)) {
			toast.warning($i18n.t('echo.admin.i18n_duplicate', { defaultValue: 'Clé déjà présente.' }));
			return;
		}
		entries = [...entries, { content: trimmed, i18n: {} }];
		newKey = '';
	}

	async function saveOverrides() {
		try {
			const cleaned = entriesToI18n(entries);
			value = cleaned;
			await onSave?.(cleaned);
			toast.success($i18n.t('echo.settings.saved', { defaultValue: 'Paramètres enregistrés.' }));
		} catch (err) {
			toast.error(err instanceof Error ? err.message : 'Invalid translations');
		}
	}
</script>

<section class="space-y-3 rounded-xl border border-gray-200/80 p-4 text-xs dark:border-gray-800">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.admin.i18n_title', { defaultValue: 'Surcharges i18n' })}
		</h3>
		<button
			type="button"
			onclick={() => void saveOverrides()}
			class="rounded-lg bg-gray-900 px-3 py-1 text-xs font-medium text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
		>
			{$i18n.t('echo.settings.save', { defaultValue: 'Enregistrer' })}
		</button>
	</div>

	<div class="flex items-center gap-2">
		<input
			id="admin-i18n-new-key"
			name="newTranslationKey"
			type="text"
			bind:value={newKey}
			placeholder="echo.custom.key"
			class="flex-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none dark:border-gray-700 dark:bg-gray-800"
		/>
		<button
			type="button"
			onclick={addRow}
			class="rounded-lg border border-gray-200 px-3 py-1.5 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
		>
			{$i18n.t('echo.admin.i18n_add_row', { defaultValue: 'Ajouter' })}
		</button>
	</div>

	<TranslationTable bind:entries locales={LOCALES} />
</section>
