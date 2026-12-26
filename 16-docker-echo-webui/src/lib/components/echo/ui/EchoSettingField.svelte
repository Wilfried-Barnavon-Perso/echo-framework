<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.22.1 -->
<script lang="ts">
	export let label = '';
	export let description = '';
	export let forId = '';
</script>

<div class="flex flex-col gap-1">
	{#if label}
		<label for={forId || undefined} class="text-xs font-medium text-gray-700 dark:text-gray-300">
			{label}
		</label>
	{/if}
	{#if description}
		<p class="text-[11px] text-gray-500 dark:text-gray-400">{description}</p>
	{/if}
	<slot />
</div>
