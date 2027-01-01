<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		page = $bindable(1),
		count = 0,
		perPage = 20,
		prevLabel = '<',
		nextLabel = '>',
		onchange
	}: {
		page?: number;
		count?: number;
		perPage?: number;
		prevLabel?: string;
		nextLabel?: string;
		onchange?: (nextPage: number) => void;
	} = $props();

	const totalPages = $derived(Math.max(1, Math.ceil(count / Math.max(1, perPage))));

	const go = (next: number) => {
		const clamped = Math.min(totalPages, Math.max(1, next));
		if (clamped === page) return;
		page = clamped;
		onchange?.(clamped);
	};
</script>

{#if totalPages > 1}
	<nav class="flex items-center justify-center gap-2 text-xs text-gray-600 dark:text-gray-300">
		<button
			type="button"
			disabled={page <= 1}
			onclick={() => go(page - 1)}
			class="rounded-md border border-gray-200 px-2 py-1 hover:bg-gray-100 disabled:opacity-40 dark:border-gray-700 dark:hover:bg-gray-800"
		>
			{prevLabel}
		</button>
		<span class="tabular-nums">{page} / {totalPages}</span>
		<button
			type="button"
			disabled={page >= totalPages}
			onclick={() => go(page + 1)}
			class="rounded-md border border-gray-200 px-2 py-1 hover:bg-gray-100 disabled:opacity-40 dark:border-gray-700 dark:hover:bg-gray-800"
		>
			{nextLabel}
		</button>
	</nav>
{/if}
