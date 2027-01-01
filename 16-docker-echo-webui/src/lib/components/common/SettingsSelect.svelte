<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import Select from './Select.svelte';

	interface SelectOption {
		value: string;
		label: string;
		disabled?: boolean;
	}

	let {
		label = '',
		value = $bindable(''),
		options = [],
		disabled = false,
		onchange
	}: {
		label?: string;
		value?: string;
		options?: SelectOption[];
		disabled?: boolean;
		onchange?: (next: string) => void;
	} = $props();
</script>

<div class="flex items-center justify-between gap-4">
	{#if label}
		<span class="text-sm text-gray-800 dark:text-gray-200">{label}</span>
	{/if}
	<div class="w-48 shrink-0">
		<Select bind:value {options} {disabled} {onchange} />
	</div>
</div>
