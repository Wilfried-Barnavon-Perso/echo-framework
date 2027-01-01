<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, setContext, tick } from 'svelte';
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import { fetchEchoMessageDetails, type EchoCompactionCheckpoint } from '$lib/apis/echo/chat_actions';
	import { echoChatCheckpoints } from '$lib/stores/echo';
	import type { EchoHostUser, ModelItem } from '$lib/types';
	import {
		extractBranchMessages,
		mergeFullMessageDetails,
		type ChatHistory,
		type TreeIndex
	} from '$lib/utils/windowedHistory';
	import Loader from '$lib/components/common/Loader.svelte';
	import EchoCompactionBoundary from '../../../../../src/lib/components/chat/Messages/EchoCompactionBoundary.svelte';
	import ChatPlaceholder from './ChatPlaceholder.svelte';
	import Message from './Message.svelte';

	const LOCAL_PAGE_SIZE = 8;

	if (!getContext('i18n')) {
		setContext('i18n', i18n);
	}

	let {
		className = 'h-full flex pt-8',
		chatId = '',
		user = null,
		prompt = '',
		readOnly = false,
		allowDelete = true,
		selectedModels = [],
		atSelectedModel = null,
		history = $bindable({ messages: {}, currentId: null }),
		autoScroll = $bindable(true),
		messagesContainerId = 'messages-container',
		treeIndex = null,
		windowMeta = null,
		resolvingCallId = '',
		forkHandler,
		onSelectMessage,
		onEditMessage,
		onSaveAsCopy,
		onDeleteMessage,
		onRegenerate,
		onContinue,
		onLoadOlderWindow,
		onEnsureBranchLoaded,
		onResolveToolCall,
		iframeComponent = null,
		mcpAppComponent = null,
		fileModalComponent = null,
		sendMessage = () => {},
		continueResponse = () => {},
		regenerateResponse = () => {},
		mergeResponses = () => {},
		chatActionHandler = () => {}
	}: {
		className?: string;
		chatId?: string;
		user?: EchoHostUser | null;
		prompt?: string;
		readOnly?: boolean;
		allowDelete?: boolean;
		selectedModels?: Array<string | ModelItem>;
		atSelectedModel?: ModelItem | null;
		history?: ChatHistory;
		autoScroll?: boolean;
		messagesContainerId?: string;
		treeIndex?: TreeIndex | null;
		windowMeta?: { has_older?: boolean; oldest_loaded_id?: string | null; checkpoints?: EchoCompactionCheckpoint[] } | null;
		resolvingCallId?: string;
		forkHandler?: (messageId: string) => void | Promise<void>;
		onSelectMessage?: (messageId: string) => void | Promise<void>;
		onEditMessage?: (messageId: string, content: string) => void | Promise<void>;
		onSaveAsCopy?: (messageId: string, content: string) => void | Promise<void>;
		onDeleteMessage?: (messageId: string) => void | Promise<void>;
		onRegenerate?: (messageId: string) => void | Promise<void>;
		onContinue?: (messageId: string) => void | Promise<void>;
		onLoadOlderWindow?: (checkpoint?: EchoCompactionCheckpoint | null) => void | Promise<void>;
		onEnsureBranchLoaded?: (messageId: string) => void | Promise<void>;
		onResolveToolCall?: (messageId: string, callId: string, approved: boolean) => void | Promise<void>;
		iframeComponent?: EchoHostComponent | null;
		mcpAppComponent?: EchoHostComponent | null;
		fileModalComponent?: EchoHostComponent | null;
		sendMessage?: (...args: any[]) => unknown;
		continueResponse?: (...args: any[]) => unknown;
		regenerateResponse?: (...args: any[]) => unknown;
		mergeResponses?: (...args: any[]) => unknown;
		chatActionHandler?: (...args: any[]) => unknown;
	} = $props();

	let rootEl = $state<HTMLDivElement | null>(null);
	let visibleLimit = $state(LOCAL_PAGE_SIZE);
	let loadingOlderWindow = $state(false);

	let branchMessages = $derived(extractBranchMessages(history, history?.currentId));
	let hiddenLocalCount = $derived(Math.max(0, branchMessages.length - visibleLimit));
	let visibleMessages = $derived(
		hiddenLocalCount > 0 ? branchMessages.slice(hiddenLocalCount) : branchMessages
	);
	let checkpoints = $derived(
		windowMeta?.checkpoints ?? (chatId ? ($echoChatCheckpoints[chatId] ?? []) : [])
	);
	let checkpointByPivotId = $derived.by(() => {
		const map = new Map<string, EchoCompactionCheckpoint>();
		for (const cp of checkpoints) {
			if (cp?.pivot_msg_id) map.set(String(cp.pivot_msg_id), cp);
		}
		return map;
	});
	let placeholderModels = $derived<ModelItem[]>(
		atSelectedModel
			? [atSelectedModel]
			: selectedModels.map((m) => (typeof m === 'string' ? { id: m, name: m } : m))
	);

	// Keep unused legacy callbacks accepted for EchoSideChatTab compatibility.
	$effect(() => {
		void prompt;
		void sendMessage;
		void mergeResponses;
		void chatActionHandler;
	});

	export async function scrollToBottom(): Promise<void> {
		await tick();
		const container = document.getElementById(messagesContainerId) ?? rootEl?.closest('.overflow-y-auto');
		if (container) {
			container.scrollTop = container.scrollHeight;
		}
	}

	export async function scrollToMessage(id: string): Promise<void> {
		if (!id) return;
		const idx = branchMessages.findIndex((m) => m.id === id);
		if (idx >= 0) {
			const needed = branchMessages.length - idx;
			if (needed > visibleLimit) visibleLimit = needed;
		}
		await tick();
		const target = document.getElementById(`message-${id}`);
		target?.scrollIntoView({ behavior: 'smooth', block: 'center' });
	}

	$effect(() => {
		if (autoScroll && branchMessages.length > 0) {
			void scrollToBottom();
		}
	});

	async function handleLoadOlderWindow(checkpoint?: EchoCompactionCheckpoint | null) {
		if (loadingOlderWindow || !onLoadOlderWindow) return;
		loadingOlderWindow = true;
		try {
			await onLoadOlderWindow(checkpoint);
		} finally {
			loadingOlderWindow = false;
		}
	}

	async function handleSelectSibling(targetId: string) {
		if (onEnsureBranchLoaded && !history.messages?.[targetId]) {
			await onEnsureBranchLoaded(targetId);
		}
		if (onSelectMessage) {
			await onSelectMessage(targetId);
		} else {
			history = { ...history, currentId: targetId };
		}
	}

	async function handleLazyExpand(messageId: string) {
		if (!chatId || !messageId) return;
		try {
			const res = await fetchEchoMessageDetails(chatId, [messageId]);
			if (res?.messages) {
				history = mergeFullMessageDetails(history, res.messages);
			}
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
		}
	}
</script>

<div bind:this={rootEl} class="{className} w-full flex-col pb-18">
	{#if branchMessages.length === 0}
		<ChatPlaceholder selectedModels={placeholderModels} />
	{:else}
		{#if hiddenLocalCount > 0}
			<div class="mx-auto my-2 flex w-full max-w-[58rem] justify-center px-3.5">
				<button
					type="button"
					class="inline-flex items-center gap-2 rounded-full border border-gray-200 bg-white px-3 py-1 text-xs text-gray-600 hover:bg-gray-50 dark:border-gray-800 dark:bg-gray-900 dark:text-gray-300"
					onclick={() => (visibleLimit += LOCAL_PAGE_SIZE)}
				>
					<Loader size="sm" />
					<span>
						{$i18n.t('echo.compaction.load_previous')} ({hiddenLocalCount})
					</span>
				</button>
			</div>
		{:else if windowMeta?.has_older}
			<EchoCompactionBoundary
				checkpoint={checkpointByPivotId.get(String(visibleMessages[0]?.id ?? '')) ?? null}
				hasOlder={true}
				loading={loadingOlderWindow}
				onLoadOlder={handleLoadOlderWindow}
			/>
		{/if}

		{#each visibleMessages as message (message.id)}
			{@const boundaryCp = checkpointByPivotId.get(message.id) ?? null}
			{#if boundaryCp && !(hiddenLocalCount === 0 && windowMeta?.has_older && visibleMessages[0]?.id === message.id)}
				<EchoCompactionBoundary checkpoint={boundaryCp} hasOlder={false} />
			{/if}
			<Message
				{message}
				{history}
				{treeIndex}
				{readOnly}
				{allowDelete}
				userName={user?.name ?? ''}
				{resolvingCallId}
				{iframeComponent}
				{mcpAppComponent}
				{fileModalComponent}
				onSelectSibling={handleSelectSibling}
				onEdit={onEditMessage}
				{onSaveAsCopy}
				onDelete={onDeleteMessage}
				onRegenerate={onRegenerate ?? (() => void regenerateResponse(message))}
				onContinue={onContinue ?? (() => void continueResponse(message))}
				onFork={forkHandler}
				{onResolveToolCall}
				onLazyExpand={handleLazyExpand}
			/>
		{/each}
	{/if}
</div>
