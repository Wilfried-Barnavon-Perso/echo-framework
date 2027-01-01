<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		name,
		removable = true,
		removeLabel = '',
		onRemove
	}: {
		name: string;
		removable?: boolean;
		removeLabel?: string;
		onRemove?: (name: string) => void;
	} = $props();
</script>

<span
	class="inline-flex items-center gap-1 rounded-full border border-gray-200 bg-gray-100 px-2 py-0.5 text-[0.7rem] font-medium text-gray-700 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-200"
>
	<span class="max-w-32 truncate">{name}</span>
	{#if removable}
		<button
			type="button"
			aria-label={removeLabel || undefined}
			onclick={() => onRemove?.(name)}
			class="rounded-full p-0.5 text-gray-500 hover:bg-gray-200 hover:text-gray-900 dark:hover:bg-gray-700 dark:hover:text-gray-100"
		>
			<Icon name="x" className="size-2.5" />
		</button>
	{/if}
</span>
