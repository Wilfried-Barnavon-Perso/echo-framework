<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import Icon from '$lib/components/icons/Icon.svelte';
	import TagList from './Tags/TagList.svelte';

	let {
		tags = [],
		placeholder = '',
		addLabel = '',
		readonly = false,
		onAdd,
		onRemove
	}: {
		tags?: Array<{ name: string }>;
		placeholder?: string;
		addLabel?: string;
		readonly?: boolean;
		onAdd?: (name: string) => void;
		onRemove?: (name: string) => void;
	} = $props();

	let inputValue = $state('');

	const submit = () => {
		const cleaned = inputValue.trim();
		if (!cleaned) return;
		onAdd?.(cleaned);
		inputValue = '';
	};
</script>

<div class="flex flex-col gap-1.5">
	<TagList {tags} removable={!readonly} {onRemove} />
	{#if !readonly}
		<form
			class="flex items-center gap-1"
			onsubmit={(e) => {
				e.preventDefault();
				submit();
			}}
		>
			<input
		id="echo-lib-components-common-tags-1"
		name="echo-lib-components-common-tags-1"
				type="text"
				bind:value={inputValue}
				{placeholder}
				class="min-w-0 flex-1 rounded-md border border-gray-200 bg-transparent px-2 py-1 text-xs outline-none focus:border-gray-400 dark:border-gray-700"
			/>
			<button
				type="submit"
				aria-label={addLabel || undefined}
				class="rounded-md border border-gray-200 p-1 text-gray-600 hover:bg-gray-100 dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800"
			>
				<Icon name="plus" className="size-3.5" />
			</button>
		</form>
	{/if}
</div>
