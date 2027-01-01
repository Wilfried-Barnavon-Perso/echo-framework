<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { ChatListItem } from '$lib/types';
	import dayjs from '$lib/dayjs';

	let {
		chat,
		snippet = ''
	}: {
		chat: ChatListItem;
		snippet?: string;
	} = $props();

	const updatedLabel = $derived(
		typeof chat.updated_at === 'number' && chat.updated_at > 0
			? dayjs(chat.updated_at * 1000).fromNow()
			: ''
	);
</script>

<article class="flex flex-col gap-1 rounded-lg border border-gray-200 bg-gray-50/70 p-2.5 dark:border-gray-800 dark:bg-gray-800/40">
	<div class="flex items-center justify-between gap-2">
		<h4 class="truncate text-xs font-semibold text-gray-900 dark:text-gray-100">
			{chat.title || chat.id}
		</h4>
		{#if updatedLabel}
			<span class="shrink-0 text-[0.65rem] text-gray-500">{updatedLabel}</span>
		{/if}
	</div>
	{#if snippet}
		<p class="line-clamp-2 text-[0.7rem] text-gray-600 dark:text-gray-400">{snippet}</p>
	{/if}
</article>
