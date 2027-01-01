<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	interface SelectOption {
		value: string;
		label: string;
		disabled?: boolean;
	}

	let {
		value = $bindable(''),
		options = [],
		disabled = false,
		placeholder = '',
		onchange
	}: {
		value?: string;
		options?: SelectOption[];
		disabled?: boolean;
		placeholder?: string;
		onchange?: (next: string) => void;
	} = $props();
</script>

<select
		id="echo-lib-components-common-select-1"
		name="echo-lib-components-common-select-1"
	bind:value
	{disabled}
	onchange={() => onchange?.(value)}
	class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-sm text-gray-900 outline-none focus:border-gray-400 disabled:opacity-50 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100"
>
	{#if placeholder}
		<option value="" disabled>{placeholder}</option>
	{/if}
	{#each options as opt (opt.value)}
		<option value={opt.value} disabled={opt.disabled}>{opt.label}</option>
	{/each}
</select>
