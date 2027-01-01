<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Writable } from 'svelte/store';
	import {
		Background,
		BackgroundVariant,
		SvelteFlow,
		useSvelteFlow,
		type Edge,
		type Node,
		type NodeTypes
	} from '@xyflow/svelte';
	import i18n from '$lib/i18n';
	import { theme } from '$lib/stores';

	let {
		nodes,
		edges,
		nodeTypes,
		direction = 'vertical',
		pinned = $bindable(false),
		onDirectionChange
	}: {
		nodes: Writable<Node[]>;
		edges: Writable<Edge[]>;
		nodeTypes: NodeTypes;
		direction?: 'vertical' | 'horizontal';
		pinned?: boolean;
		onDirectionChange: (dir: 'vertical' | 'horizontal') => void;
	} = $props();

	const { fitView } = useSvelteFlow();

	let colorMode = $derived<'light' | 'dark'>(
		$theme.includes('dark')
			? 'dark'
			: $theme === 'system' &&
				  typeof window !== 'undefined' &&
				  window.matchMedia('(prefers-color-scheme: dark)').matches
				? 'dark'
				: 'light'
	);
</script>

<div class="relative h-full w-full">
	<SvelteFlow
		{nodes}
		{edges}
		{nodeTypes}
		fitView
		minZoom={0.05}
		{colorMode}
		nodesConnectable={false}
		nodesDraggable={false}
	>
		<Background variant={BackgroundVariant.Dots} />
	</SvelteFlow>

	<div
		class="absolute bottom-3 left-3 z-10 flex items-center gap-1 rounded-lg border border-gray-200 bg-white/90 p-1 shadow-sm backdrop-blur-sm dark:border-gray-800 dark:bg-gray-900/90"
	>
		<button
			type="button"
			class="rounded px-2 py-1 text-xs {pinned
				? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900'
				: 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800'}"
			onclick={() => (pinned = !pinned)}
		>
			{pinned
				? $i18n.t('echo.overview.pinned', { defaultValue: 'Pinned' })
				: $i18n.t('echo.overview.pin', { defaultValue: 'Pin' })}
		</button>
		<button
			type="button"
			class="rounded px-2 py-1 text-xs {direction === 'vertical'
				? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900'
				: 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800'}"
			onclick={() => onDirectionChange('vertical')}
		>
			{$i18n.t('echo.overview.vertical', { defaultValue: 'Vertical' })}
		</button>
		<button
			type="button"
			class="rounded px-2 py-1 text-xs {direction === 'horizontal'
				? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900'
				: 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800'}"
			onclick={() => onDirectionChange('horizontal')}
		>
			{$i18n.t('echo.overview.horizontal', { defaultValue: 'Horizontal' })}
		</button>
		<button
			type="button"
			class="rounded px-2 py-1 text-xs text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800"
			onclick={() => void fitView()}
		>
			{$i18n.t('echo.overview.fit', { defaultValue: 'Fit' })}
		</button>
	</div>
</div>
