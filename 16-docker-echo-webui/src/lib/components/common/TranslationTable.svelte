<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { I18nEntry } from '$lib/utils/translationDictionary';
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		entries = $bindable([]),
		locales = ['fr-FR', 'en-US']
	}: {
		entries?: I18nEntry[];
		locales?: string[];
	} = $props();

	function setCell(index: number, locale: string, nextValue: string) {
		entries[index].i18n[locale] = { content: nextValue };
	}
</script>

<div class="overflow-x-auto rounded-lg border border-gray-200 dark:border-gray-800">
	<table class="min-w-full border-collapse text-left text-xs">
		<thead class="bg-gray-50 dark:bg-gray-900">
			<tr>
				<th class="px-3 py-2 font-semibold">{$i18n.t('echo.shell.common.key')}</th>
				{#each locales as locale (locale)}
					<th class="px-3 py-2 font-semibold">{locale}</th>
				{/each}
			</tr>
		</thead>
		<tbody>
			{#each entries as entry, idx (entry.content || idx)}
				<tr class="border-t border-gray-200 dark:border-gray-800">
					<td class="px-3 py-1.5 font-mono text-[11px]">{entry.content}</td>
					{#each locales as locale (locale)}
						<td class="px-2 py-1">
							<input
		id="echo-lib-components-common-translationtable-1"
		name="echo-lib-components-common-translationtable-1"
								type="text"
								value={entry.i18n[locale]?.content ?? ''}
								oninput={(e) => setCell(idx, locale, (e.currentTarget as HTMLInputElement).value)}
								class="w-full rounded border border-gray-200 bg-transparent px-2 py-1 text-xs outline-none focus:border-gray-400 dark:border-gray-700"
							/>
						</td>
					{/each}
				</tr>
			{/each}
		</tbody>
	</table>
</div>
