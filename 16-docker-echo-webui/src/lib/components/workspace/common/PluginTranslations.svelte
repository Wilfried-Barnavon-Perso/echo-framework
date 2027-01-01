<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		translations = $bindable<Record<string, Record<string, string>>>({}),
		fields = ['name', 'description'],
		idPrefix = 'plugin-i18n'
	}: {
		translations?: Record<string, Record<string, string>>;
		fields?: string[];
		idPrefix?: string;
	} = $props();

	let newLocale = $state('');
	const locales = $derived(Object.keys(translations).sort());

	const addLocale = () => {
		const code = newLocale.trim();
		if (!code || translations[code]) return;
		const empty: Record<string, string> = {};
		for (const field of fields) empty[field] = '';
		translations = { ...translations, [code]: empty };
		newLocale = '';
	};

	const removeLocale = (code: string) => {
		const next = { ...translations };
		delete next[code];
		translations = next;
	};

	const updateField = (code: string, field: string, value: string) => {
		translations = {
			...translations,
			[code]: { ...(translations[code] ?? {}), [field]: value }
		};
	};
</script>

<div class="flex flex-col gap-3">
	<div class="flex items-center gap-2">
		<input
			id="{idPrefix}-new-locale"
			name="{idPrefix}_new_locale"
			type="text"
			bind:value={newLocale}
			placeholder="fr-FR, en-US..."
			class="min-w-0 flex-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
		/>
		<button
			type="button"
			onclick={addLocale}
			class="inline-flex items-center gap-1 rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs font-medium hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
		>
			<Icon name="plus" className="size-3.5" />
			<span>{$i18n.t('echo.prompts.add_locale', { defaultValue: 'Add locale' })}</span>
		</button>
	</div>

	{#each locales as locale (locale)}
		<div class="rounded-lg border border-gray-200 p-3 dark:border-gray-800">
			<div class="mb-2 flex items-center justify-between">
				<span class="font-mono text-xs font-semibold text-gray-800 dark:text-gray-200">{locale}</span>
				<button
					type="button"
					aria-label={$i18n.t('echo.common.delete')}
					onclick={() => removeLocale(locale)}
					class="rounded p-1 text-gray-400 hover:text-red-600"
				>
					<Icon name="trash" className="size-3.5" />
				</button>
			</div>
			<div class="flex flex-col gap-2">
				{#each fields as field (field)}
					<label for="{idPrefix}-{locale}-{field}" class="flex flex-col gap-1 text-xs">
						<span class="text-gray-500">{field}</span>
						<input
							id="{idPrefix}-{locale}-{field}"
							name="{idPrefix}_{locale}_{field}"
							type="text"
							value={translations[locale]?.[field] ?? ''}
							oninput={(e) => updateField(locale, field, (e.currentTarget as HTMLInputElement).value)}
							class="rounded-md border border-gray-200 bg-white px-2 py-1 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
						/>
					</label>
				{/each}
			</div>
		</div>
	{/each}
</div>
