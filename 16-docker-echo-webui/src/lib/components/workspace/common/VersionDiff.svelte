<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { computeVersionDiff } from '$lib/utils/versionDiff';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		oldText = '',
		newText = '',
		oldLabel = '',
		newLabel = ''
	}: {
		oldText?: string;
		newText?: string;
		oldLabel?: string;
		newLabel?: string;
	} = $props();

	const lines = $derived(computeVersionDiff(oldText, newText));
	const addedCount = $derived(lines.filter((l) => l.kind === 'added').length);
	const removedCount = $derived(lines.filter((l) => l.kind === 'removed').length);
</script>

<div class="overflow-hidden rounded-xl border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-950">
	<div class="flex flex-wrap items-center justify-between gap-2 border-b border-gray-200 bg-gray-50 px-3 py-2 text-xs dark:border-gray-800 dark:bg-gray-900">
		<div class="flex items-center gap-2 text-gray-600 dark:text-gray-300">
			{#if oldLabel}<span class="font-mono">{oldLabel}</span>{/if}
			{#if oldLabel && newLabel}<span>→</span>{/if}
			{#if newLabel}<span class="font-mono font-medium">{newLabel}</span>{/if}
		</div>
		<div class="flex items-center gap-2 font-mono">
			<span class="text-emerald-600 dark:text-emerald-400">+{addedCount}</span>
			<span class="text-red-600 dark:text-red-400">-{removedCount}</span>
		</div>
	</div>

	{#if lines.length === 0}
		<p class="px-3 py-4 text-center text-xs text-gray-500">
			{$i18n.t('echo.prompts.diff_empty', { defaultValue: 'No content to compare.' })}
		</p>
	{:else if addedCount === 0 && removedCount === 0}
		<p class="px-3 py-4 text-center text-xs text-gray-500">
			{$i18n.t('echo.prompts.diff_identical', { defaultValue: 'Both versions are identical.' })}
		</p>
	{:else}
		<div class="max-h-96 overflow-auto font-mono text-xs leading-5">
			{#each lines as line, idx (`${idx}-${line.oldLine ?? 'n'}-${line.newLine ?? 'n'}`)}
				<div
					class="grid grid-cols-[2.5rem_2.5rem_1.25rem_1fr] gap-1 px-2 {line.kind === 'added'
						? 'bg-emerald-500/10 text-emerald-900 dark:text-emerald-200'
						: line.kind === 'removed'
							? 'bg-red-500/10 text-red-900 dark:text-red-200'
							: 'text-gray-700 dark:text-gray-300'}"
				>
					<span class="select-none text-right text-gray-400 tabular-nums">{line.oldLine ?? ''}</span>
					<span class="select-none text-right text-gray-400 tabular-nums">{line.newLine ?? ''}</span>
					<span class="select-none text-center font-semibold">
						{line.kind === 'added' ? '+' : line.kind === 'removed' ? '-' : ' '}
					</span>
					<span class="whitespace-pre-wrap break-all">{line.text}</span>
				</div>
			{/each}
		</div>
	{/if}
</div>
