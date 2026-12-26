<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.22.1 -->
<script lang="ts">
	export let label = '';
	export let description = '';
</script>

<div
	class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-100/80 bg-gray-50/40 p-3 dark:border-white/[0.06] dark:bg-white/[0.02]"
>
	<div class="min-w-0 flex-1">
		{#if label}
			<div class="text-xs font-medium text-gray-800 dark:text-gray-200">{label}</div>
		{/if}
		{#if description}
			<p class="mt-0.5 text-[11px] text-gray-500 dark:text-gray-400">{description}</p>
		{/if}
	</div>
	<div class="shrink-0">
		<slot />
	</div>
</div>
