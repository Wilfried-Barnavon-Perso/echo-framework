<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { safeImageUrl } from '$lib/utils/safeImageUrl';

	export interface ParticipantItem {
		id: string;
		name?: string;
		avatar?: string;
		typing?: boolean;
	}

	let {
		participants = [],
		maxVisible = 4,
		label = ''
	}: {
		participants?: ParticipantItem[];
		maxVisible?: number;
		label?: string;
	} = $props();

	const visible = $derived(participants.slice(0, maxVisible));
	const overflow = $derived(Math.max(0, participants.length - maxVisible));
</script>

{#if participants.length > 0}
	<div class="flex items-center -space-x-1.5" aria-label={label || undefined}>
		{#each visible as p (p.id)}
			<div
				title={p.name ?? p.id}
				class="relative flex size-6 items-center justify-center overflow-hidden rounded-full border-2 border-white bg-gray-200 text-[0.65rem] font-semibold text-gray-700 dark:border-gray-900 dark:bg-gray-700 dark:text-gray-200"
			>
				{#if p.avatar}
					<img src={safeImageUrl(p.avatar)} alt={p.name ?? ''} class="size-full object-cover" />
				{:else}
					<span>{(p.name ?? p.id).slice(0, 1).toUpperCase()}</span>
				{/if}
				{#if p.typing}
					<span
						class="absolute -right-0.5 -bottom-0.5 size-2 rounded-full border border-white bg-emerald-500 dark:border-gray-900"
					></span>
				{/if}
			</div>
		{/each}
		{#if overflow > 0}
			<span
				class="flex size-6 items-center justify-center rounded-full border-2 border-white bg-gray-100 text-[0.65rem] font-medium text-gray-600 dark:border-gray-900 dark:bg-gray-800 dark:text-gray-300"
			>
				+{overflow}
			</span>
		{/if}
	</div>
{/if}
