<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	interface NativeSelectOption {
		value: string;
		label: string;
		disabled?: boolean;
	}

	let {
		value = $bindable(''),
		options = [],
		disabled = false,
		ariaLabel = '',
		className = '',
		onchange
	}: {
		value?: string;
		options?: NativeSelectOption[];
		disabled?: boolean;
		ariaLabel?: string;
		className?: string;
		onchange?: (next: string) => void;
	} = $props();
</script>

<select
		id="echo-lib-components-common-nativeselect-1"
		name="echo-lib-components-common-nativeselect-1"
	bind:value
	{disabled}
	aria-label={ariaLabel || undefined}
	onchange={() => onchange?.(value)}
	class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-900 outline-none focus:border-gray-400 disabled:opacity-50 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100 {className}"
>
	{#each options as opt (opt.value)}
		<option value={opt.value} disabled={opt.disabled}>{opt.label}</option>
	{/each}
</select>
