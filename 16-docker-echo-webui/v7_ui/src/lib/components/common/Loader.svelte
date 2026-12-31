<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		label = '',
		size = 'md'
	}: {
		label?: string;
		size?: 'sm' | 'md' | 'lg';
	} = $props();

	const SIZE_CLASSES = {
		sm: 'size-4 border-2',
		md: 'size-5 border-2',
		lg: 'size-7 border-[3px]'
	} as const;
</script>

<div class="inline-flex items-center gap-2 text-sm text-gray-500 dark:text-gray-400" role="status">
	<span
		class="animate-spin rounded-full border-gray-300 border-t-gray-800 dark:border-gray-700 dark:border-t-gray-200 {SIZE_CLASSES[size]}"
	></span>
	{#if label}<span>{label}</span>{/if}
</div>
