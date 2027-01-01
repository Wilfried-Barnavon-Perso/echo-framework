<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import Icon from '$lib/components/icons/Icon.svelte';

	interface MultiSelectOption {
		value: string;
		label: string;
	}

	let {
		options = [],
		selected = $bindable<string[]>([]),
		placeholder = '',
		onchange
	}: {
		options?: MultiSelectOption[];
		selected?: string[];
		placeholder?: string;
		onchange?: (next: string[]) => void;
	} = $props();

	let open = $state(false);

	const toggle = (val: string) => {
		const next = selected.includes(val)
			? selected.filter((item) => item !== val)
			: [...selected, val];
		selected = next;
		onchange?.(next);
	};

	const summary = $derived(
		selected.length === 0
			? placeholder
			: options
					.filter((opt) => selected.includes(opt.value))
					.map((opt) => opt.label)
					.join(', ')
	);
</script>

<div class="relative">
	<button
		type="button"
		onclick={() => (open = !open)}
		class="flex w-full items-center justify-between gap-2 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-left text-xs text-gray-900 hover:bg-gray-50 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100 dark:hover:bg-gray-800"
	>
		<span class="truncate {selected.length === 0 ? 'text-gray-400' : ''}">{summary}</span>
		<Icon name="chevron-down" className="size-3.5 shrink-0 text-gray-400" />
	</button>
	{#if open}
		<div class="absolute z-40 mt-1 max-h-56 w-full overflow-y-auto rounded-lg border border-gray-200 bg-white p-1 shadow-lg dark:border-gray-700 dark:bg-gray-900">
			{#each options as opt (opt.value)}
				{@const active = selected.includes(opt.value)}
				<button
					type="button"
					onclick={() => toggle(opt.value)}
					class="flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-xs hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<span class="truncate">{opt.label}</span>
					{#if active}
						<Icon name="check" className="size-3.5 text-emerald-500" />
					{/if}
				</button>
			{/each}
		</div>
	{/if}
</div>
