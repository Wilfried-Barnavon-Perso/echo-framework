<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { writable } from 'svelte/store';
	import { SvelteFlowProvider, type Edge, type Node, type NodeTypes } from '@xyflow/svelte';
	import '@xyflow/svelte/dist/style.css';
	import { models, user } from '$lib/stores';
	import type { ChatHistory } from '$lib/utils/windowedHistory';
	import CustomNode from './Node.svelte';
	import Flow from './Flow.svelte';

	let {
		history,
		chatUser = null,
		onSelectMessage = () => {}
	}: {
		history: ChatHistory;
		chatUser?: { name?: string } | null;
		onSelectMessage?: (messageId: string) => void;
	} = $props();

	let direction = $state<'vertical' | 'horizontal'>('vertical');
	let pinned = $state(false);
	const nodes = writable<Node[]>([]);
	const edges = writable<Edge[]>([]);
	const nodeTypes = { custom: CustomNode } as unknown as NodeTypes;

	function buildActiveLineage(hist: ChatHistory): Set<string> {
		const lineage = new Set<string>();
		let cursor = hist?.currentId ?? null;
		while (cursor && !lineage.has(cursor)) {
			lineage.add(cursor);
			cursor = hist.messages?.[cursor]?.parentId ?? null;
		}
		return lineage;
	}

	function rebuildGraph(hist: ChatHistory, dir: 'vertical' | 'horizontal') {
		const messages = hist?.messages ?? {};
		const nodeWidth = 240;
		const nodeHeight = 80;
		const levelOffset = dir === 'vertical' ? nodeHeight + 70 : nodeWidth + 60;
		const siblingOffset = dir === 'vertical' ? nodeWidth + 60 : nodeHeight + 70;

		const levelMap = new Map<string, number>();
		const layerWidths: Record<number, number> = {};
		const posMap = new Map<string, { level: number; index: number }>();

		const getLevel = (id: string, seen = new Set<string>()): number => {
			if (levelMap.has(id)) return levelMap.get(id)!;
			if (seen.has(id)) return 0;
			seen.add(id);
			const parentId = messages[id]?.parentId;
			const lvl = parentId && messages[parentId] ? getLevel(parentId, seen) + 1 : 0;
			levelMap.set(id, lvl);
			return lvl;
		};

		for (const id of Object.keys(messages)) {
			if (!messages[id]) continue;
			const level = getLevel(id);
			const index = layerWidths[level] ?? 0;
			layerWidths[level] = index + 1;
			posMap.set(id, { level, index });
		}

		const activeLineage = buildActiveLineage(hist);
		const nextNodes: Node[] = [];
		const nextEdges: Edge[] = [];

		for (const [id, msg] of Object.entries(messages)) {
			const pos = posMap.get(id);
			if (!msg || !pos) continue;
			const modelMeta = $models.find((m) => m.id === msg.model);
			const x = dir === 'vertical' ? pos.index * siblingOffset : pos.level * levelOffset;
			const y = dir === 'vertical' ? pos.level * levelOffset : pos.index * siblingOffset;

			nextNodes.push({
				id,
				type: 'custom',
				position: { x, y },
				data: {
					message: msg,
					userName: chatUser?.name ?? $user?.name ?? 'User',
					modelName: modelMeta?.name ?? msg.modelName ?? msg.model,
					direction: dir,
					isActive: activeLineage.has(id),
					onSelect: onSelectMessage
				}
			});

			if (msg.parentId && messages[msg.parentId]) {
				nextEdges.push({
					id: `${msg.parentId}-${id}`,
					source: msg.parentId,
					target: id,
					type: 'smoothstep',
					selectable: false,
					animated: activeLineage.has(id) && activeLineage.has(msg.parentId)
				});
			}
		}

		nodes.set(nextNodes);
		edges.set(nextEdges);
	}

	$effect(() => {
		rebuildGraph(history, direction);
	});
</script>

<div class="h-full w-full">
	<SvelteFlowProvider>
		<Flow
			{nodes}
			{edges}
			{nodeTypes}
			{direction}
			bind:pinned
			onDirectionChange={(dir) => (direction = dir)}
		/>
	</SvelteFlowProvider>
</div>
