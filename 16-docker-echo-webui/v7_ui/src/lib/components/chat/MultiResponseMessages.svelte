<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import type { ChatMessageNode } from '$lib/utils/windowedHistory';
	import ResponseMessage from './ResponseMessage.svelte';

	let {
		messages = [],
		activeId = '',
		readOnly = false,
		allowDelete = true,
		resolvingCallId = '',
		iframeComponent = null,
		mcpAppComponent = null,
		fileModalComponent = null,
		onSelect = () => {},
		onEdit = () => {},
		onSaveAsCopy,
		onRegenerate,
		onContinue,
		onFork,
		onDelete,
		onResolveToolCall
	}: {
		messages: ChatMessageNode[];
		activeId?: string;
		readOnly?: boolean;
		allowDelete?: boolean;
		resolvingCallId?: string;
		iframeComponent?: EchoHostComponent | null;
		mcpAppComponent?: EchoHostComponent | null;
		fileModalComponent?: EchoHostComponent | null;
		onSelect?: (messageId: string) => void;
		onEdit?: (messageId: string, content: string) => void | Promise<void>;
		onSaveAsCopy?: (messageId: string, content: string) => void | Promise<void>;
		onRegenerate?: (messageId: string) => void | Promise<void>;
		onContinue?: (messageId: string) => void | Promise<void>;
		onFork?: (messageId: string) => void | Promise<void>;
		onDelete?: (messageId: string) => void | Promise<void>;
		onResolveToolCall?: (messageId: string, callId: string, approved: boolean) => void | Promise<void>;
	} = $props();
</script>

<div class="grid w-full gap-3 md:grid-cols-2">
	{#each messages as msg (msg.id)}
		<div
			class="rounded-2xl border p-3 transition {msg.id === activeId
				? 'border-sky-500/70 bg-sky-50/30 dark:bg-sky-950/10'
				: 'border-gray-200 dark:border-gray-800'}"
		>
			<ResponseMessage
				message={msg}
				{readOnly}
				{allowDelete}
				{resolvingCallId}
				{iframeComponent}
				{mcpAppComponent}
				{fileModalComponent}
				onSelectSibling={onSelect}
				{onEdit}
				{onSaveAsCopy}
				{onRegenerate}
				{onContinue}
				{onFork}
				{onDelete}
				{onResolveToolCall}
			/>
		</div>
	{/each}
</div>
