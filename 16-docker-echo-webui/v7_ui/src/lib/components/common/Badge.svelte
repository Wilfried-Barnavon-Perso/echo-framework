<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';

	type BadgeTone = 'neutral' | 'info' | 'success' | 'warning' | 'danger';

	const TONE_CLASSES: Record<BadgeTone, string> = {
		neutral: 'bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-200',
		info: 'bg-sky-100 text-sky-700 dark:bg-sky-900/40 dark:text-sky-300',
		success: 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300',
		warning: 'bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300',
		danger: 'bg-red-100 text-red-700 dark:bg-red-900/40 dark:text-red-300'
	};

	let {
		tone = 'neutral',
		content = '',
		children
	}: {
		tone?: BadgeTone;
		content?: string;
		children?: Snippet;
	} = $props();
</script>

<span
	class="inline-flex items-center rounded-md px-2 py-0.5 text-xs font-medium {TONE_CLASSES[tone]}"
>
	{#if children}{@render children()}{:else}{content}{/if}
</span>
