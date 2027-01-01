<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import { filterVisibleStatusHistory, type StatusEntry } from '$lib/utils/toolCallParser';
	import StatusItem from './StatusItem.svelte';

	let {
		statusHistory = [],
		expand = false,
		messageDone = false
	}: {
		statusHistory?: StatusEntry[];
		expand?: boolean;
		messageDone?: boolean;
	} = $props();

	let showHistory = $state(false);
	$effect(() => {
		showHistory = Boolean(expand);
	});

	let filtered = $derived(filterVisibleStatusHistory(statusHistory, messageDone));
	let canExpand = $derived(filtered.timelineEntries.length > 1);
</script>

{#if filtered.timelineEntries.length > 0}
	<div class="flex w-full flex-col text-[0.90625rem]">
		<div class="relative w-full">
			{#if canExpand}
				<button
					type="button"
					class="absolute inset-0 cursor-pointer"
					aria-label={$i18n.t('echo.status.toggle_history', {
						defaultValue: 'Toggle status history'
					})}
					aria-expanded={showHistory}
					onclick={() => (showHistory = !showHistory)}
				></button>
			{/if}
			<div class="pointer-events-none relative flex items-center gap-2">
				{#if filtered.runningEntry}
					<div class="min-w-0 flex-1">
						<StatusItem status={filtered.runningEntry} done={false} clamp={!showHistory} />
					</div>
				{:else if showHistory && filtered.durableCount > 1}
					<div class="min-w-0 flex-1 py-0.5 text-[0.90625rem] text-gray-500 dark:text-gray-400">
						{$i18n.t('echo.status.activity_header', { count: filtered.durableCount })}
					</div>
				{:else if filtered.headerStatus}
					<div class="min-w-0 flex-1">
						<StatusItem
							status={filtered.headerStatus}
							done={true}
							clamp={!showHistory || filtered.durableCount > 1}
						/>
					</div>
				{/if}

				{#if filtered.errorEntries.length > 0 && (filtered.runningEntry || showHistory || filtered.headerStatus?.kind !== 'error')}
					<span
						class="inline-flex shrink-0 items-center rounded bg-amber-100 px-1.5 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-900/40 dark:text-amber-300"
					>
						⚠️ {filtered.errorEntries.length}
					</span>
				{/if}
			</div>
		</div>

		{#if showHistory && filtered.timelineEntries.length > 1}
			<div class="mt-0.5 flex flex-col">
				{#each filtered.timelineEntries as entry, idx (idx)}
					<div class="mb-1 flex items-stretch gap-2">
						<div class="flex flex-col items-center">
							<span class="mt-2.5 flex size-1.5 shrink-0 items-center justify-center rounded-full">
								<span
									class="inline-flex size-1.5 rounded-full {entry.kind === 'running'
										? 'animate-pulse bg-blue-500 dark:bg-blue-400'
										: entry.kind === 'error'
											? 'bg-amber-500 dark:bg-amber-400'
											: 'bg-gray-500 dark:bg-gray-400'}"
								></span>
							</span>
							{#if idx !== filtered.timelineEntries.length - 1}
								<span class="my-1 w-px flex-1 bg-gray-300 dark:bg-gray-700"></span>
							{/if}
						</div>
						<div class="min-w-0 flex-1">
							<StatusItem status={entry} done={entry.kind !== 'running'} clamp={false} />
						</div>
					</div>
				{/each}
			</div>
		{/if}
	</div>
{/if}
