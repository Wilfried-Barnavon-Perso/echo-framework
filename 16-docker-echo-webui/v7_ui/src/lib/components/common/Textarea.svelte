<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		value = $bindable(''),
		placeholder = '',
		rows = 3,
		disabled = false,
		id = ''
	}: {
		value?: string;
		placeholder?: string;
		rows?: number;
		disabled?: boolean;
		id?: string;
	} = $props();
</script>

<textarea
	name="echo-lib-components-common-textarea-1"
	{id}
	bind:value
	{placeholder}
	{rows}
	{disabled}
	class="w-full resize-y rounded-lg border border-gray-200 bg-transparent px-3 py-2 text-sm outline-none focus:border-gray-400 disabled:opacity-50 dark:border-gray-700 dark:focus:border-gray-500"
></textarea>
