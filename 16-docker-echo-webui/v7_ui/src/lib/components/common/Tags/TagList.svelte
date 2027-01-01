<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import TagItem from './TagItem.svelte';

	let {
		tags = [],
		removable = true,
		onRemove
	}: {
		tags?: Array<{ name: string }>;
		removable?: boolean;
		onRemove?: (name: string) => void;
	} = $props();
</script>

{#if tags.length > 0}
	<div class="flex flex-wrap items-center gap-1">
		{#each tags as tag (tag.name)}
			<TagItem name={tag.name} {removable} {onRemove} />
		{/each}
	</div>
{/if}
