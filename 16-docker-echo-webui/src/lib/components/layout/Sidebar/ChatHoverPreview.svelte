<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { ChatListItem } from '$lib/types';

	let {
		chat,
		snippet = ''
	}: {
		chat: ChatListItem;
		snippet?: string;
	} = $props();
</script>

<div class="max-w-xs rounded-xl border border-gray-200 bg-white p-2.5 text-xs shadow-lg dark:border-gray-700 dark:bg-gray-900">
	<div class="truncate font-semibold text-gray-900 dark:text-gray-100">{chat.title || chat.id}</div>
	{#if snippet}
		<p class="mt-1 line-clamp-3 text-[0.7rem] text-gray-600 dark:text-gray-400">{snippet}</p>
	{/if}
</div>
