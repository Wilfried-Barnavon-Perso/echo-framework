<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	let {
		text = '',
		query = ''
	}: {
		text?: string;
		query?: string;
	} = $props();

	const parts = $derived.by(() => {
		const q = query.trim();
		if (!q || !text) return [{ value: text, match: false }];
		const escaped = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
		const re = new RegExp(`(${escaped})`, 'gi');
		const out: Array<{ value: string; match: boolean }> = [];
		let lastIndex = 0;
		for (const m of text.matchAll(re)) {
			const idx = m.index ?? 0;
			if (idx > lastIndex) {
				out.push({ value: text.slice(lastIndex, idx), match: false });
			}
			out.push({ value: m[0], match: true });
			lastIndex = idx + m[0].length;
		}
		if (lastIndex < text.length) {
			out.push({ value: text.slice(lastIndex), match: false });
		}
		return out;
	});
</script>

{#each parts as part, idx (idx)}
	{#if part.match}
		<mark class="rounded bg-amber-200/80 px-0.5 text-gray-900 dark:bg-amber-500/40 dark:text-amber-100">
			{part.value}
		</mark>
	{:else}
		{part.value}
	{/if}
{/each}
