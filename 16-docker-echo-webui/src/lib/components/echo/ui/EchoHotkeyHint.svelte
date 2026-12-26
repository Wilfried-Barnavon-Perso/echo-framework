<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.22.1 -->
<script lang="ts">
	export let name = '';
	export let className = '';

	const DEFAULT_SHORTCUTS: Record<string, string> = {
		newTerminal: 'Ctrl+Shift+`'
	};

	$: label = DEFAULT_SHORTCUTS[name] ?? '';
</script>

{#if label}
	<kbd
		class="inline-flex items-center rounded border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-800/80 px-1.5 py-0.5 font-mono text-[10px] text-gray-500 dark:text-gray-400 {className}"
	>
		{label}
	</kbd>
{/if}
