<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		checked = $bindable(false),
		disabled = false,
		label = '',
		id = '',
		onchange
	}: {
		checked?: boolean;
		disabled?: boolean;
		label?: string;
		id?: string;
		onchange?: (next: boolean) => void;
	} = $props();
</script>

<label class="inline-flex cursor-pointer items-center gap-2 text-sm text-gray-800 dark:text-gray-200 {disabled ? 'opacity-50' : ''}">
	<input
		name="echo-lib-components-common-checkbox-1"
		type="checkbox"
		{id}
		{disabled}
		bind:checked
		onchange={() => onchange?.(checked)}
		class="size-4 rounded border border-gray-300 accent-gray-900 dark:border-gray-600 dark:accent-white"
	/>
	{#if label}<span>{label}</span>{/if}
</label>
