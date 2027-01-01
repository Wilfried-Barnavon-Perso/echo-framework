<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		label = '',
		description = '',
		value = $bindable(''),
		placeholder = '',
		multiline = false,
		disabled = false
	}: {
		label?: string;
		description?: string;
		value?: string;
		placeholder?: string;
		multiline?: boolean;
		disabled?: boolean;
	} = $props();
</script>

<div class="flex flex-col gap-1">
	{#if label}
		<span class="text-xs font-medium text-gray-700 dark:text-gray-200">{label}</span>
	{/if}
	{#if multiline}
		<textarea
		id="echo-lib-components-common-localizedfield-1"
		name="echo-lib-components-common-localizedfield-1"
			bind:value
			{placeholder}
			{disabled}
			rows="3"
			class="w-full rounded-lg border border-gray-200 bg-transparent px-3 py-2 text-sm outline-none focus:border-gray-400 dark:border-gray-700 dark:focus:border-gray-500"
		></textarea>
	{:else}
		<input
		id="echo-lib-components-common-localizedfield-2"
		name="echo-lib-components-common-localizedfield-2"
			type="text"
			bind:value
			{placeholder}
			{disabled}
			class="w-full rounded-lg border border-gray-200 bg-transparent px-3 py-2 text-sm outline-none focus:border-gray-400 dark:border-gray-700 dark:focus:border-gray-500"
		/>
	{/if}
	{#if description}
		<span class="text-[11px] text-gray-500 dark:text-gray-400">{description}</span>
	{/if}
</div>
