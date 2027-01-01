<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		label = '',
		keys = [],
		className = ''
	}: {
		label?: string;
		keys?: string[];
		className?: string;
	} = $props();

	const parts = $derived(keys.length > 0 ? keys : label ? [label] : []);
</script>

{#if parts.length > 0}
	<span class="inline-flex items-center gap-0.5 {className}">
		{#each parts as part, idx (idx)}
			<kbd
				class="inline-flex min-w-5 items-center justify-center rounded border border-gray-300 bg-gray-100 px-1 py-0.5 font-mono text-[0.65rem] leading-none text-gray-700 dark:border-gray-600 dark:bg-gray-800 dark:text-gray-200"
			>
				{part}
			</kbd>
		{/each}
	</span>
{/if}
