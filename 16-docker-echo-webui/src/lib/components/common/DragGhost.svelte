<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		visible = false,
		x = 0,
		y = 0,
		label = '',
		count = 1
	}: {
		visible?: boolean;
		x?: number;
		y?: number;
		label?: string;
		count?: number;
	} = $props();
</script>

{#if visible}
	<div
		class="pointer-events-none fixed z-[200] flex items-center gap-2 rounded-lg border border-gray-200 bg-white/95 px-2.5 py-1.5 text-xs font-medium text-gray-900 shadow-lg backdrop-blur dark:border-gray-700 dark:bg-gray-900/95 dark:text-gray-100"
		style={`left:${x + 12}px;top:${y + 12}px;`}
	>
		<span class="max-w-52 truncate">{label}</span>
		{#if count > 1}
			<span class="rounded-full bg-gray-900 px-1.5 py-0.5 text-[0.65rem] text-white dark:bg-gray-100 dark:text-gray-900">
				{count}
			</span>
		{/if}
	</div>
{/if}
