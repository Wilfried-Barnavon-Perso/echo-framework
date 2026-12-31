<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';

	let {
		title = '',
		open = $bindable(false),
		header,
		children
	}: {
		title?: string;
		open?: boolean;
		header?: Snippet;
		children?: Snippet;
	} = $props();
</script>

<div class="w-full rounded-lg border border-gray-200 dark:border-gray-800">
	<button
		type="button"
		class="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm font-medium text-gray-800 hover:bg-gray-50 dark:text-gray-100 dark:hover:bg-gray-850"
		aria-expanded={open}
		onclick={() => (open = !open)}
	>
		<span class="min-w-0 flex-1">{#if header}{@render header()}{:else}{title}{/if}</span>
		<span class="text-xs text-gray-500 transition-transform {open ? 'rotate-180' : ''}">▾</span>
	</button>
	{#if open && children}
		<div class="border-t border-gray-200 px-3 py-2.5 text-sm dark:border-gray-800">
			{@render children()}
		</div>
	{/if}
</div>
