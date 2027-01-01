<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		label = '',
		shared = false,
		disabled = false,
		className = '',
		onclick
	}: {
		label?: string;
		shared?: boolean;
		disabled?: boolean;
		className?: string;
		onclick?: (event: MouseEvent) => void;
	} = $props();
</script>

<button
	type="button"
	{disabled}
	onclick={(e) => onclick?.(e)}
	class="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition disabled:opacity-50 {shared
		? 'border-sky-500/40 bg-sky-500/10 text-sky-700 hover:bg-sky-500/20 dark:text-sky-300'
		: 'border-gray-200 bg-white text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-200 dark:hover:bg-gray-800'} {className}"
>
	<Icon name="share" className="size-3.5" />
	<span>{label}</span>
</button>
