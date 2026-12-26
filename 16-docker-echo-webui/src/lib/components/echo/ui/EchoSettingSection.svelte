<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.22.1 -->
<script lang="ts">
	export let title = '';
	export let first = false;
</script>

<section class="{first ? '' : 'mt-5 border-t border-gray-100 pt-5 dark:border-gray-850'}">
	{#if title}
		<h3 class="mb-2.5 text-xs font-semibold uppercase tracking-wider text-gray-500 dark:text-gray-400">
			{title}
		</h3>
	{/if}
	<slot />
</section>
