<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { FolderDetail } from '$lib/apis/folders';

	let {
		folder,
		chatCount = 0
	}: {
		folder: FolderDetail;
		chatCount?: number;
	} = $props();
</script>

<div class="max-w-xs rounded-xl border border-gray-200 bg-white p-2.5 text-xs shadow-lg dark:border-gray-700 dark:bg-gray-900">
	<div class="truncate font-semibold text-gray-900 dark:text-gray-100">{folder.name}</div>
	<div class="mt-0.5 text-[0.7rem] text-gray-500 tabular-nums">{chatCount}</div>
</div>
