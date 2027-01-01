<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';

	export type AlertType = 'NOTE' | 'TIP' | 'IMPORTANT' | 'WARNING' | 'CAUTION';

	const ALERT_STYLES: Record<AlertType, { label: string; box: string; title: string }> = {
		NOTE: {
			label: 'Note',
			box: 'border-sky-400 bg-sky-50/70 dark:border-sky-600 dark:bg-sky-950/30',
			title: 'text-sky-700 dark:text-sky-300'
		},
		TIP: {
			label: 'Tip',
			box: 'border-emerald-400 bg-emerald-50/70 dark:border-emerald-600 dark:bg-emerald-950/30',
			title: 'text-emerald-700 dark:text-emerald-300'
		},
		IMPORTANT: {
			label: 'Important',
			box: 'border-indigo-400 bg-indigo-50/70 dark:border-indigo-600 dark:bg-indigo-950/30',
			title: 'text-indigo-700 dark:text-indigo-300'
		},
		WARNING: {
			label: 'Warning',
			box: 'border-amber-400 bg-amber-50/70 dark:border-amber-600 dark:bg-amber-950/30',
			title: 'text-amber-800 dark:text-amber-300'
		},
		CAUTION: {
			label: 'Caution',
			box: 'border-red-400 bg-red-50/70 dark:border-red-600 dark:bg-red-950/30',
			title: 'text-red-700 dark:text-red-300'
		}
	};

	let {
		type = 'NOTE',
		children
	}: {
		type?: AlertType;
		children?: Snippet;
	} = $props();

	const style = $derived(ALERT_STYLES[type] ?? ALERT_STYLES.NOTE);
</script>

<div class="my-2 rounded-r-lg border-l-4 px-3 py-2 text-sm {style.box}" role="note">
	<div class="mb-1 text-xs font-semibold uppercase tracking-wide {style.title}">{style.label}</div>
	<div class="text-gray-800 dark:text-gray-100">
		{@render children?.()}
	</div>
</div>
