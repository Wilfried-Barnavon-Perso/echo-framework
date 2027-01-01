<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { ColonFenceToken } from '$lib/utils/marked';
	import Badge from '$lib/components/common/Badge.svelte';

	let {
		token,
		children
	}: {
		token: ColonFenceToken;
		children?: Snippet;
	} = $props();

	const title = $derived(token.attrs?.title || token.fenceType);
	const tone = $derived.by(() => {
		const lower = token.fenceType.toLowerCase();
		if (lower === 'warning' || lower === 'warn') return 'warning' as const;
		if (lower === 'danger' || lower === 'error' || lower === 'caution') return 'danger' as const;
		if (lower === 'tip' || lower === 'success') return 'success' as const;
		return 'info' as const;
	});
</script>

<div
	class="my-2 rounded-lg border border-gray-200 bg-gray-50 px-3 py-2.5 text-sm dark:border-gray-800 dark:bg-gray-900"
	data-colon-fence={token.fenceType}
>
	<div class="mb-1.5 flex items-center gap-2">
		<Badge {tone}>{title}</Badge>
	</div>
	<div class="text-gray-800 dark:text-gray-100">
		{#if children}
			{@render children()}
		{:else}
			<p class="whitespace-pre-wrap">{token.content}</p>
		{/if}
	</div>
</div>
