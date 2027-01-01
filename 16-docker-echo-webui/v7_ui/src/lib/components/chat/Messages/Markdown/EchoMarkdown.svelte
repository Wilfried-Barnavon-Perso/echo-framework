<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { createEchoMarked, type DetailsToken, type EchoMarkdownToken } from '$lib/utils/marked';
	import MarkdownTokens from './MarkdownTokens.svelte';

	const markedInstance = createEchoMarked();

	let {
		id = '',
		content = '',
		done = true,
		readOnlyTasks = false,
		allowHtml = true,
		allowRemoteContent = true,
		save = false,
		chatId = '',
		sourceIds = [],
		onUpdate,
		onSave,
		onSourceClick,
		onDetailsExpand
	}: {
		id?: string;
		content?: string;
		done?: boolean;
		readOnlyTasks?: boolean;
		allowHtml?: boolean;
		allowRemoteContent?: boolean;
		save?: boolean;
		chatId?: string;
		sourceIds?: string[];
		onUpdate?: (nextContent: string) => void;
		onSave?: (path: string) => void;
		onSourceClick?: (id: number, rawIdentifier: string) => void;
		onDetailsExpand?: (token: DetailsToken) => void;
	} = $props();

	let tokens: EchoMarkdownToken[] = $state([]);
	let rafHandle: number | null = null;

	function parseNow(text: string): EchoMarkdownToken[] {
		if (!text) return [];
		const lexed = markedInstance.lexer(text) as EchoMarkdownToken[];
		return lexed;
	}

	function cancelPendingRaf(): void {
		if (rafHandle !== null && typeof cancelAnimationFrame === 'function') {
			cancelAnimationFrame(rafHandle);
			rafHandle = null;
		}
	}

	// Throttle via requestAnimationFrame tant que le flux streame (!done) ; parse immédiat si done === true.
	$effect(() => {
		const currentContent = content;
		const isDone = done;

		if (isDone || typeof requestAnimationFrame !== 'function') {
			cancelPendingRaf();
			tokens = parseNow(currentContent);
			return;
		}

		if (rafHandle === null) {
			rafHandle = requestAnimationFrame(() => {
				rafHandle = null;
				tokens = parseNow(content);
			});
		}
	});

	function handleTaskToggle(taskText: string, checked: boolean): void {
		if (readOnlyTasks || !onUpdate || !taskText) return;
		const escaped = taskText.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
		const pattern = new RegExp(`^([ \\t]*(?:[-*+]|\\d+\\.)\\s+)\\[[ xX]\\](\\s+${escaped})`, 'm');
		const replacement = `$1[${checked ? 'x' : ' '}]$2`;
		if (pattern.test(content)) {
			onUpdate(content.replace(pattern, replacement));
		}
	}

	onDestroy(() => {
		cancelPendingRaf();
	});
</script>

<div class="echo-markdown w-full min-w-0 break-words" data-markdown-id={id || undefined}>
	<MarkdownTokens
		{id}
		{tokens}
		{done}
		{readOnlyTasks}
		{allowHtml}
		{allowRemoteContent}
		{save}
		{chatId}
		{sourceIds}
		{onSourceClick}
		{onDetailsExpand}
		{onSave}
		onTaskToggle={handleTaskToggle}
	/>
</div>
