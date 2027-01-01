<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		tags = $bindable<string[]>([]),
		suggestions = [],
		idPrefix = 'tag-selector',
		placeholder = ''
	}: {
		tags?: string[];
		suggestions?: string[];
		idPrefix?: string;
		placeholder?: string;
	} = $props();

	let inputValue = $state('');

	const filteredSuggestions = $derived(
		suggestions.filter(
			(s) =>
				!tags.includes(s) &&
				(!inputValue.trim() || s.toLowerCase().includes(inputValue.trim().toLowerCase()))
		)
	);

	const addTag = (raw: string) => {
		const cleaned = raw.trim().toLowerCase();
		if (!cleaned || tags.includes(cleaned)) return;
		tags = [...tags, cleaned];
		inputValue = '';
	};

	const removeTag = (tag: string) => {
		tags = tags.filter((t) => t !== tag);
	};
</script>

<div class="flex flex-col gap-2">
	{#if tags.length > 0}
		<div class="flex flex-wrap gap-1.5">
			{#each tags as tag (tag)}
				<span class="inline-flex items-center gap-1 rounded-full bg-gray-100 px-2.5 py-0.5 text-xs text-gray-800 dark:bg-gray-800 dark:text-gray-200">
					<span>#{tag}</span>
					<button
						type="button"
						aria-label={$i18n.t('echo.common.delete')}
						onclick={() => removeTag(tag)}
						class="rounded-full p-0.5 text-gray-400 hover:text-gray-700 dark:hover:text-gray-100"
					>
						<Icon name="x" className="size-3" />
					</button>
				</span>
			{/each}
		</div>
	{/if}

	<div class="flex items-center gap-1.5">
		<input
			id="{idPrefix}-input"
			name="{idPrefix}_input"
			type="text"
			bind:value={inputValue}
			placeholder={placeholder || $i18n.t('echo.prompts.tag_placeholder', { defaultValue: 'Add tag...' })}
			onkeydown={(e) => {
				if (e.key === 'Enter' || e.key === ',') {
					e.preventDefault();
					addTag(inputValue);
				}
			}}
			class="min-w-0 flex-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-900 outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950 dark:text-gray-100"
		/>
		<button
			type="button"
			aria-label={$i18n.t('echo.prompts.add_tag', { defaultValue: 'Add tag' })}
			onclick={() => addTag(inputValue)}
			class="rounded-lg border border-gray-200 px-2 py-1.5 text-xs text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
		>
			<Icon name="plus" className="size-3.5" />
		</button>
	</div>

	{#if filteredSuggestions.length > 0}
		<div class="flex flex-wrap gap-1">
			{#each filteredSuggestions.slice(0, 12) as sugg (sugg)}
				<button
					type="button"
					onclick={() => addTag(sugg)}
					class="rounded-md border border-dashed border-gray-300 px-2 py-0.5 text-[11px] text-gray-600 hover:border-gray-500 hover:text-gray-900 dark:border-gray-700 dark:text-gray-400 dark:hover:text-gray-100"
				>
					+ {sugg}
				</button>
			{/each}
		</div>
	{/if}
</div>
