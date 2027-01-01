<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		count = 0
	}: {
		count?: number;
	} = $props();

	const label = $derived(count > 99 ? '99+' : String(count));
</script>

{#if count > 0}
	<span
		class="inline-flex min-w-4 items-center justify-center rounded-full bg-red-500 px-1 py-0.5 text-[0.625rem] font-semibold leading-none tabular-nums text-white"
	>
		{label}
	</span>
{/if}
