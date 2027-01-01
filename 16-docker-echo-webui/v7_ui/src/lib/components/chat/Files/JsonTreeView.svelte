<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import JsonTreeView from './JsonTreeView.svelte';

	let {
		data = null,
		keyName = '',
		depth = 0
	}: {
		data?: unknown;
		keyName?: string;
		depth?: number;
	} = $props();

	let expanded = $state(false);

	$effect(() => {
		expanded = depth < 2;
	});

	const parsedData = $derived.by(() => {
		if (depth === 0 && typeof data === 'string') {
			try {
				return JSON.parse(data);
			} catch {
				return data;
			}
		}
		return data;
	});

	const isArray = $derived(Array.isArray(parsedData));
	const isObject = $derived(parsedData !== null && typeof parsedData === 'object' && !isArray);
	const entries = $derived.by(() => {
		if (isArray) return (parsedData as unknown[]).map((v, i) => [String(i), v] as const);
		if (isObject) return Object.entries(parsedData as Record<string, unknown>);
		return [] as Array<readonly [string, unknown]>;
	});
</script>

<div class="font-mono text-xs leading-relaxed" style:padding-left={depth > 0 ? '14px' : '0px'}>
	{#if isArray || isObject}
		<button
			type="button"
			class="inline-flex items-center gap-1 rounded px-1 hover:bg-gray-100 dark:hover:bg-gray-800"
			onclick={() => (expanded = !expanded)}
		>
			<span class="text-[10px] text-gray-500">{expanded ? '▾' : '▸'}</span>
			{#if keyName}<span class="text-sky-700 dark:text-sky-300">"{keyName}"</span><span class="text-gray-500">:</span>{/if}
			<span class="text-gray-500">
				{isArray ? `[${entries.length}]` : `{${entries.length}}`}
			</span>
		</button>
		{#if expanded}
			<div>
				{#each entries as [k, v] (k)}
					<JsonTreeView data={v} keyName={k} depth={depth + 1} />
				{/each}
			</div>
		{/if}
	{:else}
		<div class="px-1">
			{#if keyName}<span class="text-sky-700 dark:text-sky-300">"{keyName}"</span><span class="text-gray-500">: </span>{/if}
			{#if typeof parsedData === 'string'}
				<span class="text-emerald-700 dark:text-emerald-300">"{parsedData}"</span>
			{:else if typeof parsedData === 'number'}
				<span class="text-amber-700 dark:text-amber-300">{parsedData}</span>
			{:else if typeof parsedData === 'boolean'}
				<span class="text-indigo-700 dark:text-indigo-300">{String(parsedData)}</span>
			{:else}
				<span class="text-gray-500">null</span>
			{/if}
		</div>
	{/if}
</div>
