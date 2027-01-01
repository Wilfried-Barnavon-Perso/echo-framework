<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { setContext } from 'svelte';
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import { getBranchSiblingIds, type ChatHistory, type ChatMessageNode, type TreeIndex } from '$lib/utils/windowedHistory';
	import UserMessage from './UserMessage.svelte';
	import ResponseMessage from './ResponseMessage.svelte';
	import MultiResponseMessages from './MultiResponseMessages.svelte';

	let {
		message,
		history,
		treeIndex = null,
		readOnly = false,
		allowDelete = true,
		userName = '',
		resolvingCallId = '',
		iframeComponent = null,
		mcpAppComponent = null,
		fileModalComponent = null,
		onSelectSibling = () => {},
		onEdit = () => {},
		onSaveAsCopy,
		onRegenerate,
		onContinue,
		onFork,
		onDelete,
		onResolveToolCall,
		onLazyExpand
	}: {
		message: ChatMessageNode;
		history: ChatHistory;
		treeIndex?: TreeIndex | null;
		readOnly?: boolean;
		allowDelete?: boolean;
		userName?: string;
		resolvingCallId?: string;
		iframeComponent?: EchoHostComponent | null;
		mcpAppComponent?: EchoHostComponent | null;
		fileModalComponent?: EchoHostComponent | null;
		onSelectSibling?: (messageId: string) => void;
		onEdit?: (messageId: string, content: string) => void | Promise<void>;
		onSaveAsCopy?: (messageId: string, content: string) => void | Promise<void>;
		onRegenerate?: (messageId: string) => void | Promise<void>;
		onContinue?: (messageId: string) => void | Promise<void>;
		onFork?: (messageId: string) => void | Promise<void>;
		onDelete?: (messageId: string) => void | Promise<void>;
		onResolveToolCall?: (messageId: string, callId: string, approved: boolean) => void | Promise<void>;
		onLazyExpand?: (messageId: string) => void | Promise<void>;
	} = $props();

	let lazyInFlight = false;
	setContext('echoLazyExpand', async () => {
		if (!message._echoLazyDetails || lazyInFlight || !onLazyExpand) return;
		lazyInFlight = true;
		try {
			await onLazyExpand(message.id);
		} finally {
			lazyInFlight = false;
		}
	});

	let siblings = $derived(getBranchSiblingIds(history, treeIndex, message.id));
	let siblingMessages = $derived(
		message.role === 'assistant' && siblings.length > 1 && siblings.every((id) => Boolean(history.messages?.[id]))
			? siblings.map((id) => history.messages[id]).filter(Boolean)
			: []
	);
	let showMulti = $derived(
		siblingMessages.length > 1 &&
			new Set(siblingMessages.map((m) => m.model || '')).size > 1
	);
</script>

<div class="message-virtualized mx-auto w-full max-w-[58rem] px-3.5 py-2">
	{#if message.role === 'user'}
		<UserMessage
			{message}
			{siblings}
			{readOnly}
			{allowDelete}
			{userName}
			{fileModalComponent}
			{onSelectSibling}
			{onEdit}
			{onSaveAsCopy}
			onDelete={onDelete ?? (() => {})}
			{onFork}
		/>
	{:else if showMulti}
		<MultiResponseMessages
			messages={siblingMessages}
			activeId={message.id}
			{readOnly}
			{allowDelete}
			{resolvingCallId}
			{iframeComponent}
			{mcpAppComponent}
			{fileModalComponent}
			onSelect={onSelectSibling}
			{onEdit}
			{onSaveAsCopy}
			{onRegenerate}
			{onContinue}
			{onFork}
			{onDelete}
			{onResolveToolCall}
		/>
	{:else}
		<ResponseMessage
			{message}
			{siblings}
			{readOnly}
			{allowDelete}
			{resolvingCallId}
			{iframeComponent}
			{mcpAppComponent}
			{fileModalComponent}
			{onSelectSibling}
			{onEdit}
			{onSaveAsCopy}
			{onRegenerate}
			{onContinue}
			{onFork}
			{onDelete}
			{onResolveToolCall}
		/>
	{/if}
</div>
