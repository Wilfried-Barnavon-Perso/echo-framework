<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		href = '',
		title = '',
		description = ''
	}: {
		href?: string;
		title?: string;
		description?: string;
	} = $props();

	const safeHref = $derived(/^https?:\/\//i.test(href.trim()) ? href.trim() : '');
	const hostname = $derived.by(() => {
		if (!safeHref) return '';
		try {
			return new URL(safeHref).hostname;
		} catch {
			return '';
		}
	});
</script>

{#if safeHref}
	<a
		href={safeHref}
		target="_blank"
		rel="noopener noreferrer"
		class="my-1 flex items-start gap-2 rounded-lg border border-gray-200 bg-gray-50 px-3 py-2 text-xs transition hover:bg-gray-100 dark:border-gray-800 dark:bg-gray-900 dark:hover:bg-gray-850"
	>
		<Icon name="link" className="mt-0.5 size-3.5 shrink-0 text-gray-500" />
		<div class="min-w-0 flex-1">
			<div class="truncate font-medium text-gray-900 dark:text-gray-100">{title || hostname || safeHref}</div>
			{#if description}
				<div class="line-clamp-2 text-[11px] text-gray-500 dark:text-gray-400">{description}</div>
			{/if}
			{#if hostname}
				<div class="truncate text-[10px] text-gray-400">{hostname}</div>
			{/if}
		</div>
	</a>
{/if}
