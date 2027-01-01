<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		ids = [],
		citationIdentifiers = [],
		sourceIds = [],
		onSourceClick
	}: {
		ids?: number[];
		citationIdentifiers?: string[];
		sourceIds?: string[];
		onSourceClick?: (id: number, rawIdentifier: string) => void;
	} = $props();

	const items = $derived(
		citationIdentifiers.length > 0 ? citationIdentifiers : ids.map((n) => String(n))
	);
</script>

<span class="inline-flex items-center gap-0.5 align-baseline">
	{#each items as rawRef, idx (`${rawRef}-${idx}`)}
		{@const numericId = Number.parseInt(rawRef.split('#')[0], 10)}
		{@const sourceTitle = sourceIds[numericId - 1] ?? rawRef}
		<button
			type="button"
			class="inline-flex h-4 min-w-4 items-center justify-center rounded bg-gray-200 px-1 text-[10px] font-semibold text-gray-700 hover:bg-indigo-100 hover:text-indigo-700 dark:bg-gray-800 dark:text-gray-200 dark:hover:bg-indigo-900/50 dark:hover:text-indigo-300"
			title={sourceTitle}
			onclick={() => onSourceClick?.(numericId, rawRef)}
		>
			{rawRef}
		</button>
	{/each}
</span>
