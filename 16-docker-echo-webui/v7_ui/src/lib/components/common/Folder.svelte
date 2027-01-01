<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		open = $bindable(true),
		name = '',
		collapsible = true,
		className = '',
		onToggle,
		actions,
		children
	}: {
		open?: boolean;
		name?: string;
		collapsible?: boolean;
		className?: string;
		onToggle?: (next: boolean) => void;
		actions?: Snippet;
		children?: Snippet;
	} = $props();

	const toggle = () => {
		if (!collapsible) return;
		open = !open;
		onToggle?.(open);
	};
</script>

<div class="w-full {className}">
	<div class="flex items-center justify-between gap-1 rounded-lg px-1.5 py-1 hover:bg-gray-100/80 dark:hover:bg-gray-800/60">
		<button
			type="button"
			onclick={toggle}
			class="flex min-w-0 flex-1 items-center gap-1.5 text-left text-xs font-medium text-gray-700 dark:text-gray-200"
		>
			{#if collapsible}
				<Icon name={open ? 'chevron-down' : 'chevron-right'} className="size-3.5 shrink-0 text-gray-400" />
			{/if}
			<Icon name={open ? 'folder-open' : 'folder'} className="size-3.5 shrink-0 text-gray-500" />
			<span class="truncate">{name}</span>
		</button>
		{#if actions}
			<div class="flex shrink-0 items-center gap-0.5">{@render actions()}</div>
		{/if}
	</div>
	{#if open && children}
		<div class="pl-3 pt-0.5">{@render children()}</div>
	{/if}
</div>
