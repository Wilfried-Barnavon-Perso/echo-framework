<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { Handle, Position } from '@xyflow/svelte';
	import { getOutputText } from '$lib/utils/responseStream';

	interface OverviewNodeData {
		message: Record<string, any>;
		userName?: string;
		modelName?: string;
		direction?: 'vertical' | 'horizontal';
		isActive?: boolean;
		onSelect?: (messageId: string) => void;
	}

	let { data }: { data: OverviewNodeData } = $props();

	let content = $derived(
		data?.message?.error?.content ||
			getOutputText(data?.message?.output) ||
			String(data?.message?.content ?? '')
	);
	let isUser = $derived(data?.message?.role === 'user');
	let title = $derived(
		isUser
			? (data?.userName || 'User')
			: (data?.modelName || data?.message?.modelName || data?.message?.model || 'Assistant')
	);
	let isHorizontal = $derived(data?.direction === 'horizontal');

	function handleSelect() {
		const id = data?.message?.id;
		if (id && data?.onSelect) data.onSelect(String(id));
	}
</script>

<div
	role="button"
	tabindex="0"
	onclick={handleSelect}
	onkeydown={(e) => {
		if (e.key === 'Enter' || e.key === ' ') {
			e.preventDefault();
			handleSelect();
		}
	}}
	class="h-20 w-60 cursor-pointer rounded-xl border bg-white px-3.5 py-2.5 shadow-sm transition dark:bg-gray-950 {data?.isActive
		? 'border-sky-500 ring-1 ring-sky-500/40'
		: 'border-gray-200 hover:border-gray-400 dark:border-gray-800 dark:hover:border-gray-600'}"
>
	<div class="flex h-full flex-col justify-between overflow-hidden">
		<div class="truncate text-xs font-medium text-gray-900 dark:text-gray-100">
			{title}
		</div>
		<div
			class="line-clamp-2 text-xs {data?.message?.error
				? 'text-red-500'
				: 'text-gray-500 dark:text-gray-400'}"
		>
			{content || '…'}
		</div>
	</div>

	<Handle
		type="target"
		position={isHorizontal ? Position.Left : Position.Top}
		class="!size-2 rounded-full !bg-gray-400 dark:!bg-gray-600"
	/>
	<Handle
		type="source"
		position={isHorizontal ? Position.Right : Position.Bottom}
		class="!size-2 rounded-full !bg-gray-400 dark:!bg-gray-600"
	/>
</div>
