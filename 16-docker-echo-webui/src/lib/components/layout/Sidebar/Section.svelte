<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		title = '',
		open = $bindable(true),
		count = null,
		actions,
		children
	}: {
		title?: string;
		open?: boolean;
		count?: number | null;
		actions?: Snippet;
		children?: Snippet;
	} = $props();
</script>

<section class="flex flex-col gap-0.5 px-1.5 py-1">
	<div class="flex items-center justify-between gap-1 px-1.5 py-1">
		<button
			type="button"
			onclick={() => (open = !open)}
			class="flex min-w-0 flex-1 items-center gap-1 text-left text-[0.7rem] font-semibold uppercase tracking-wide text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200"
		>
			<Icon name={open ? 'chevron-down' : 'chevron-right'} className="size-3 shrink-0" />
			<span class="truncate">{title}</span>
			{#if typeof count === 'number' && count > 0}
				<span class="ml-1 rounded-full bg-gray-200/80 px-1.5 text-[0.625rem] font-medium tabular-nums text-gray-700 dark:bg-gray-800 dark:text-gray-300">
					{count}
				</span>
			{/if}
		</button>
		{#if actions}
			<div class="flex shrink-0 items-center gap-0.5">{@render actions()}</div>
		{/if}
	</div>
	{#if open && children}
		<div class="flex flex-col gap-0.5">{@render children()}</div>
	{/if}
</section>
