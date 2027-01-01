<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import { v4 as uuidv4 } from 'uuid';
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import {
		cloneChatById,
		createNewChat,
		deleteChatMessageById,
		forkChatById,
		getChatById,
		resolveChatMessageToolCall,
		updateChatById,
		updateChatMessageById
	} from '$lib/apis/chats';
	import { getTaskIdsByChatId, stopTask } from '$lib/apis';
	import { chatCompletedRequest, chatCompletionRequest, createOpenAITextStream, stopChatTasks } from '$lib/apis/streaming';
	import { compactChatContext, getEchoChatWindow, type EchoCompactionCheckpoint } from '$lib/apis/echo/chat_actions';
	import {
		echoCloneHud,
		echoCompactionStatus,
		joinEchoChatRoom,
		leaveEchoChatRoom,
		resolveEchoWmInteraction
	} from '$lib/stores/echo';
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import {
		activeBrowserInteractions,
		chatRequestQueues,
		chatTasksMap,
		createChatTurnWsBridge,
		dequeueChatBatch,
		enqueueChatRequest,
		removeQueuedRequest
	} from '$lib/stores/chatTurn';
	import { refreshChatList } from '$lib/stores/chatList';
	import { chatId as activeChatIdStore, models, showOverview, showTabs, temporaryChatEnabled, user } from '$lib/stores';
	import { createTemporaryChatId, isSavedChatId, isTemporaryChatId } from '$lib/utils/chatId';
	import {
		appendChildToWindowedHistory,
		deleteMessageFromHistory,
		extractBranchMessages,
		findPendingAskUser,
		getDeepestTreeChildId,
		mergeWindowSlice,
		sanitizeHistory,
		type ChatHistory,
		type ChatMessageNode,
		type TreeIndex
	} from '$lib/utils/windowedHistory';
	import { applyResponseStreamEvent, type OutputItem } from '$lib/utils/responseStream';
	import Loader from '$lib/components/common/Loader.svelte';
	import Messages from './Messages.svelte';
	import Placeholder from './Placeholder.svelte';
	import MessageInput from './MessageInput/MessageInput.svelte';
	import QueuedMessageItem from './QueuedMessageItem.svelte';
	import TaskList, { type TaskListItem } from './TaskList.svelte';
	import AskUserCard from './AskUserCard.svelte';
	import ElicitationDialog from './ElicitationDialog.svelte';
	import ShareChatModal from './ShareChatModal.svelte';
	import Overview from './Overview/Overview.svelte';

	let {
		chatIdProp = '',
		onChatCreated,
		onSaveTempChat,
		iframeComponent = null,
		mcpAppComponent = null,
		fileModalComponent = null
	}: {
		chatIdProp?: string;
		onChatCreated?: (newChatId: string) => void;
		onSaveTempChat?: (tempChatId: string, history: ChatHistory) => void | Promise<void>;
		iframeComponent?: EchoHostComponent | null;
		mcpAppComponent?: EchoHostComponent | null;
		fileModalComponent?: EchoHostComponent | null;
	} = $props();

	let currentChatId = $state('');
	let chatTitle = $state('');
	let chatUserId = $state<string | null>(null);
	let history = $state<ChatHistory>({ messages: {}, currentId: null });
	let treeIndex = $state<TreeIndex | null>(null);
	let windowMeta = $state<{ has_older?: boolean; oldest_loaded_id?: string | null; checkpoints?: EchoCompactionCheckpoint[] } | null>(null);
	let loadingChat = $state(false);
	let generating = $state(false);
	let prompt = $state('');
	let autoScroll = $state(true);
	let showShareModal = $state(false);
	let resolvingCallId = $state('');
	let abortController: AbortController | null = null;
	let messagesRef = $state<{ scrollToMessage: (id: string) => Promise<void>; scrollToBottom: () => Promise<void> } | null>(null);

	const getToken = () => (typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '');
	let selectedModelId = $derived($models[0]?.id ?? '');
	let queuedRequests = $derived(currentChatId ? ($chatRequestQueues[currentChatId] ?? []) : []);
	let tasks = $derived<TaskListItem[]>(currentChatId ? (($chatTasksMap[currentChatId] as TaskListItem[]) ?? []) : []);
	let pendingAskUser = $derived(findPendingAskUser(history, $user?.id ?? null, chatUserId));
	let interactionsStore = $derived(activeBrowserInteractions(currentChatId));
	let activeElicitation = $derived($interactionsStore.find((i) => i.type === 'request:elicitation') ?? null);
	let compaction = $derived(currentChatId ? ($echoCompactionStatus[currentChatId] ?? null) : null);

	async function loadChat(id: string) {
		if (!id || isTemporaryChatId(id)) return;
		loadingChat = true;
		try {
			const data = await getChatById(getToken(), id, { windowed: true, limit: 80 });
			const chatObj = (data?.chat as Record<string, any>) ?? data ?? {};
			chatTitle = String(chatObj.title ?? data?.title ?? '');
			chatUserId = typeof data?.user_id === 'string' ? data.user_id : null;
			const rawHist = (chatObj.history as ChatHistory) ?? { messages: {}, currentId: null };
			treeIndex = (data?.tree_index as TreeIndex) ?? (chatObj.tree_index as TreeIndex) ?? null;
			windowMeta = (data?.window_meta as typeof windowMeta) ?? {
				has_older: Boolean(data?.has_older),
				oldest_loaded_id: (data?.oldest_loaded_id as string | null) ?? null,
				checkpoints: Array.isArray(data?.checkpoints) ? (data.checkpoints as EchoCompactionCheckpoint[]) : undefined
			};
			sanitizeHistory(rawHist, treeIndex);
			history = { messages: rawHist.messages ?? {}, currentId: rawHist.currentId ?? null };
			const taskIds = await getTaskIdsByChatId(getToken(), id).catch(() => []);
			generating = taskIds.length > 0;
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
		} finally {
			loadingChat = false;
		}
	}

	function patchMessage(msgId: string, updater: (prev: ChatMessageNode) => ChatMessageNode) {
		const prev = history.messages[msgId];
		if (!prev) return;
		history = { ...history, messages: { ...history.messages, [msgId]: updater(prev) } };
	}

	$effect(() => {
		const nextId = chatIdProp || '';
		currentChatId = nextId;
		activeChatIdStore.set(nextId);
		if (!nextId) {
			history = { messages: {}, currentId: null };
			treeIndex = null;
			windowMeta = null;
			return;
		}
		if (isSavedChatId(nextId)) {
			void loadChat(nextId);
			joinEchoChatRoom(nextId);
		}
		const disposeBridge = createChatTurnWsBridge(nextId, {
			onDelta: (ev) => {
				if (!ev.messageId || !history.messages[ev.messageId]) return;
				patchMessage(ev.messageId, (prev) => ({
					...prev,
					content: ev.content !== undefined ? `${prev.content ?? ''}${ev.content}` : prev.content,
					output: ev.output
						? ev.output.reduce<OutputItem[]>(
								(acc, evt) => applyResponseStreamEvent(acc, evt),
								(Array.isArray(prev.output) ? prev.output : []) as OutputItem[]
							)
						: prev.output,
					usage: ev.usage ?? prev.usage,
					done: ev.done ?? prev.done
				}));
				if (ev.done) generating = false;
			},
			onStatus: (ev) => {
				if (!ev.messageId || !history.messages[ev.messageId]) return;
				patchMessage(ev.messageId, (prev) => {
					const list = Array.isArray(prev.statusHistory) ? [...prev.statusHistory] : [];
					if (ev.kind === 'running_clear') {
						return { ...prev, statusHistory: list.filter((s) => s.kind !== 'running') };
					}
					list.push({ ...(ev.data ?? {}), kind: ev.kind, description: ev.description });
					return { ...prev, statusHistory: list };
				});
			},
			onMeta: (ev) => {
				if (ev.kind === 'title' && typeof ev.data.title === 'string') {
					chatTitle = ev.data.title;
					void refreshChatList(getToken());
					return;
				}
				if (!ev.messageId || !history.messages[ev.messageId]) return;
				patchMessage(ev.messageId, (prev) => ({ ...prev, ...ev.data }));
			},
			onActive: (active) => {
				generating = active;
			},
			onReconnect: () => {
				if (isSavedChatId(nextId)) {
					void loadChat(nextId);
					void getTaskIdsByChatId(getToken(), nextId).then((ids) => {
						if (ids.length > 0) generating = true;
					}).catch(() => {});
				}
			}
		});
		return () => {
			disposeBridge();
			if (isSavedChatId(nextId)) leaveEchoChatRoom(nextId);
		};
	});

	async function ensureChatCreated(firstText: string): Promise<string> {
		if (currentChatId) return currentChatId;
		if ($temporaryChatEnabled) {
			const tempId = createTemporaryChatId($user?.id);
			currentChatId = tempId;
			activeChatIdStore.set(tempId);
			return tempId;
		}
		const created = await createNewChat(getToken(), {
			title: firstText.slice(0, 60) || 'New Chat',
			models: selectedModelId ? [selectedModelId] : [],
			history
		});
		const id = String(created?.id ?? '');
		if (id) {
			currentChatId = id;
			activeChatIdStore.set(id);
			onChatCreated?.(id);
			void refreshChatList(getToken());
		}
		return id;
	}

	async function runSlashCommand(text: string): Promise<boolean> {
		if (text === '/side') {
			showTabs.set('echo-side-chat');
			return true;
		}
		if (text === '/compact') {
			if (!isSavedChatId(currentChatId)) {
				toast.info($i18n.t('echo.compaction.manual_unavailable'));
				return true;
			}
			if (generating) {
				toast.warning($i18n.t('echo.compaction.manual_wait_response'));
				return true;
			}
			const res = await compactChatContext(getToken(), currentChatId);
			toast.success(
				res.ok
					? $i18n.t('echo.compaction.manual_done', {
							count: res.compaction_count ?? 1,
							compacted_turns: res.compacted_turns ?? 0,
							keep_recent_turns: res.keep_recent_turns ?? 0
						})
					: $i18n.t('echo.compaction.manual_skipped', { reason: res.reason ?? '' })
			);
			if (res.ok) await loadChat(currentChatId);
			return true;
		}
		return false;
	}

	async function sendPrompt(text: string, options?: { parentId?: string | null; assistantSeedId?: string }) {
		if (await runSlashCommand(text)) return;
		if (generating && currentChatId && !options?.assistantSeedId) {
			enqueueChatRequest(currentChatId, { id: uuidv4(), content: text, createdAt: Date.now() });
			return;
		}
		const targetChatId = await ensureChatCreated(text);
		const parentId = options?.parentId !== undefined ? options.parentId : history.currentId;
		const userMsg: ChatMessageNode = {
			id: uuidv4(),
			parentId,
			childrenIds: [],
			role: 'user',
			content: text,
			timestamp: Math.floor(Date.now() / 1000)
		};
		const appendedUser = appendChildToWindowedHistory(history, treeIndex, parentId, userMsg);
		const assistantId = options?.assistantSeedId ?? uuidv4();
		const assistantMsg: ChatMessageNode = {
			id: assistantId,
			parentId: userMsg.id,
			childrenIds: [],
			role: 'assistant',
			model: selectedModelId,
			content: '',
			done: false,
			timestamp: Math.floor(Date.now() / 1000)
		};
		const appended = appendChildToWindowedHistory(appendedUser.history, appendedUser.treeIndex, userMsg.id, assistantMsg);
		history = appended.history;
		treeIndex = appended.treeIndex;
		generating = true;
		abortController = new AbortController();

		try {
			const res = await chatCompletionRequest(
				getToken(),
				{
					chat_id: targetChatId,
					id: assistantId,
					model: selectedModelId,
					stream: true,
					messages: extractBranchMessages(history, userMsg.id).map((m) => ({
						role: m.role,
						content: m.content ?? ''
					}))
				},
				abortController.signal
			);
			if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
			const stream = await createOpenAITextStream(res.body, false);
			for await (const chunk of stream) {
				if (chunk.error) throw new Error(String(chunk.error));
				if (chunk.value) {
					patchMessage(assistantId, (prev) => ({ ...prev, content: `${prev.content ?? ''}${chunk.value}` }));
				}
				if (chunk.usage) {
					patchMessage(assistantId, (prev) => ({ ...prev, usage: chunk.usage }));
				}
				if (chunk.done) break;
			}
			patchMessage(assistantId, (prev) => ({ ...prev, done: true }));
			if (isSavedChatId(targetChatId)) {
				await chatCompletedRequest(getToken(), {
					chat_id: targetChatId,
					id: assistantId,
					model: selectedModelId
				}).catch(() => {});
			}
		} catch (err) {
			const aborted = err instanceof DOMException && err.name === 'AbortError';
			patchMessage(assistantId, (prev) => ({
				...prev,
				done: true,
				...(aborted ? {} : { error: { content: err instanceof Error ? err.message : String(err) } })
			}));
		} finally {
			generating = false;
			abortController = null;
			if (currentChatId && ($chatRequestQueues[currentChatId]?.length ?? 0) > 0) {
				const [next] = dequeueChatBatch(currentChatId, 1);
				if (next) void sendPrompt(next.content);
			}
		}
	}

	async function stopGeneration() {
		abortController?.abort();
		generating = false;
		if (isSavedChatId(currentChatId)) {
			const ids = await getTaskIdsByChatId(getToken(), currentChatId).catch(() => []);
			await Promise.all([
				stopChatTasks(getToken(), currentChatId).catch(() => {}),
				...ids.map((tid) => stopTask(getToken(), tid).catch(() => {}))
			]);
		}
	}

	async function handleEdit(msgId: string, content: string) {
		patchMessage(msgId, (prev) => ({ ...prev, content }));
		if (isSavedChatId(currentChatId)) {
			await updateChatMessageById(getToken(), currentChatId, msgId, { content }).catch((e) => toast.error(String(e)));
		}
	}

	async function handleDelete(msgId: string) {
		const res = deleteMessageFromHistory(history, treeIndex, msgId);
		history = res.history;
		treeIndex = res.treeIndex;
		if (isSavedChatId(currentChatId)) {
			await deleteChatMessageById(getToken(), currentChatId, msgId).catch((e) => toast.error(String(e)));
		}
	}

	async function handleFork(msgId: string) {
		if (!isSavedChatId(currentChatId)) return;
		const forked = await forkChatById(getToken(), currentChatId, { messageId: msgId });
		if (forked?.id) {
			void refreshChatList(getToken());
			onChatCreated?.(String(forked.id));
		}
	}

	async function handleRegenerate(msgId: string) {
		const msg = history.messages[msgId];
		if (!msg) return;
		const parentUser = msg.parentId ? history.messages[msg.parentId] : null;
		if (parentUser?.content) await sendPrompt(String(parentUser.content), { parentId: parentUser.parentId ?? null });
	}

	async function handleContinue(msgId: string) {
		await sendPrompt('Continue', { parentId: msgId });
	}

	async function handleLoadOlderWindow(checkpoint?: EchoCompactionCheckpoint | null) {
		if (!isSavedChatId(currentChatId) || !windowMeta?.oldest_loaded_id) return;
		const slice = await getEchoChatWindow(
			currentChatId,
			checkpoint?.checkpoint_id ? { toCheckpointId: checkpoint.checkpoint_id } : { beforeId: windowMeta.oldest_loaded_id, limit: 80 },
			getToken()
		);
		const merged = mergeWindowSlice(history, treeIndex, slice);
		history = merged.history;
		treeIndex = merged.treeIndex;
		windowMeta = { has_older: slice.has_older, oldest_loaded_id: slice.oldest_loaded_id, checkpoints: slice.checkpoints };
	}

	async function handleEnsureBranchLoaded(targetId: string) {
		if (!isSavedChatId(currentChatId)) return;
		const slice = await getEchoChatWindow(currentChatId, { targetId, limit: 80 }, getToken());
		const merged = mergeWindowSlice(history, treeIndex, slice);
		history = merged.history;
		treeIndex = merged.treeIndex;
	}

	async function handleResolveToolCall(msgId: string, callId: string, approved: boolean) {
		if (!isSavedChatId(currentChatId)) return;
		resolvingCallId = callId;
		try {
			await resolveChatMessageToolCall(getToken(), currentChatId, msgId, {
				call_id: callId,
				action: approved ? 'approve' : 'deny'
			});
			await loadChat(currentChatId);
		} finally {
			resolvingCallId = '';
		}
	}

	async function saveTempChat() {
		if (!isTemporaryChatId(currentChatId)) return;
		if (onSaveTempChat) {
			await onSaveTempChat(currentChatId, history);
			return;
		}
		const saved = await cloneChatById(getToken(), currentChatId, chatTitle || 'Saved chat').catch(() =>
			updateChatById(getToken(), currentChatId, { title: chatTitle || 'Saved chat', history })
		);
		if (saved?.id) onChatCreated?.(String(saved.id));
	}

	let hasMessages = $derived(Object.keys(history.messages).length > 0);
</script>

<div class="relative flex h-full w-full flex-col overflow-hidden">
	{#if $echoCloneHud?.active}
		<div class="bg-sky-600 px-3 py-1 text-center text-xs text-white">
			{$echoCloneHud.step} ({$echoCloneHud.progress}%)
		</div>
	{/if}
	{#if compaction?.active}
		<div class="bg-amber-100 px-3 py-1 text-center text-xs text-amber-900 dark:bg-amber-950/50 dark:text-amber-200">
			{$i18n.t('echo.compaction.manual_running')}
		</div>
	{/if}

	<div class="flex shrink-0 items-center justify-between border-b border-gray-100 px-4 py-2 dark:border-gray-850">
		<span class="truncate text-sm font-medium text-gray-800 dark:text-gray-100">
			{chatTitle || 'ECHO'}
		</span>
		<div class="flex items-center gap-1.5">
			{#if isTemporaryChatId(currentChatId) && hasMessages}
				<button type="button" class="rounded-lg border border-gray-200 px-2.5 py-1 text-xs dark:border-gray-700" onclick={saveTempChat}>
					{$i18n.t('echo.common.save')}
				</button>
			{/if}
			{#if hasMessages}
				<button type="button" class="rounded-lg px-2.5 py-1 text-xs text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800" onclick={() => showOverview.update((v) => !v)}>
					{$i18n.t('echo.overview.toggle', { defaultValue: 'Overview' })}
				</button>
			{/if}
			{#if isSavedChatId(currentChatId)}
				<button type="button" class="rounded-lg px-2.5 py-1 text-xs text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800" onclick={() => (showShareModal = true)}>
					{$i18n.t('echo.share.title', { defaultValue: 'Share' })}
				</button>
			{/if}
		</div>
	</div>

	{#if $showOverview && hasMessages}
		<div class="min-h-0 flex-1">
			<Overview
				{history}
				chatUser={$user}
				onSelectMessage={(msgId) => {
					const deepest = getDeepestTreeChildId(history, treeIndex, msgId) ?? msgId;
					history = { ...history, currentId: deepest };
					showOverview.set(false);
					void messagesRef?.scrollToMessage(msgId);
				}}
			/>
		</div>
	{:else if loadingChat}
		<div class="flex flex-1 items-center justify-center"><Loader size="md" /></div>
	{:else if !hasMessages}
		<div class="flex min-h-0 flex-1 items-center justify-center">
			<Placeholder selectedModels={$models} temporaryChatEnabled={$temporaryChatEnabled}>
				{#snippet composer()}
					<MessageInput chatId={currentChatId} bind:prompt {generating} canTemporary={true} temporaryEnabled={$temporaryChatEnabled} canSideChat={Boolean(currentChatId)} onSubmit={(t) => void sendPrompt(t)} onStop={stopGeneration} onTemporary={() => temporaryChatEnabled.update((v) => !v)} onSideChat={() => window.dispatchEvent(new CustomEvent('echo:open-tab', { detail: { chatId: currentChatId, tab: 'echo-side-chat' } }))} onSettings={() => window.dispatchEvent(new CustomEvent('echo:open-settings', { detail: { tab: 'general' } }))} />
				{/snippet}
			</Placeholder>
		</div>
	{:else}
		<div id="messages-container" class="min-h-0 flex-1 overflow-y-auto">
			<Messages
				bind:this={messagesRef}
				chatId={currentChatId}
				user={$user}
				bind:history
				bind:autoScroll
				{treeIndex}
				{windowMeta}
				{resolvingCallId}
				{iframeComponent}
				{mcpAppComponent}
				{fileModalComponent}
				onSelectMessage={(id) => {
					history = { ...history, currentId: getDeepestTreeChildId(history, treeIndex, id) ?? id };
				}}
				onEditMessage={handleEdit}
				onDeleteMessage={handleDelete}
				onRegenerate={handleRegenerate}
				onContinue={handleContinue}
				forkHandler={handleFork}
				onLoadOlderWindow={handleLoadOlderWindow}
				onEnsureBranchLoaded={handleEnsureBranchLoaded}
				onResolveToolCall={handleResolveToolCall}
			/>
		</div>

		<div class="mx-auto w-full max-w-[58rem] shrink-0 space-y-1.5 px-3.5 pb-3 pt-1">
			{#if tasks.length > 0}
				<TaskList {tasks} chatId={currentChatId} active={generating} />
			{/if}
			{#if pendingAskUser}
				<AskUserCard
					show={true}
					questions={pendingAskUser.questions as any}
					allowOther={pendingAskUser.allowOther}
					timeoutMs={pendingAskUser.timeoutMs}
					onConfirm={(payload) =>
						void resolveChatMessageToolCall(getToken(), currentChatId, pendingAskUser!.messageId, {
							call_id: pendingAskUser!.callId,
							action: 'answer',
							answers: payload.answers
						}).then(() => loadChat(currentChatId))}
					onCancel={() =>
						void resolveChatMessageToolCall(getToken(), currentChatId, pendingAskUser!.messageId, {
							call_id: pendingAskUser!.callId,
							action: 'answer',
							timed_out: true
						}).then(() => loadChat(currentChatId))}
				/>
			{/if}
			{#if queuedRequests.length > 0}
				<div class="rounded-xl border border-gray-200 bg-gray-50/70 dark:border-gray-800 dark:bg-gray-900/60">
					{#each queuedRequests as req (req.id)}
						<QueuedMessageItem
							id={req.id}
							content={req.content}
							files={req.files}
							sending={req.sending}
							error={req.error}
							onSendNow={(id) => {
								removeQueuedRequest(currentChatId, id);
								void sendPrompt(req.content);
							}}
							onDelete={(id) => removeQueuedRequest(currentChatId, id)}
						/>
					{/each}
				</div>
			{/if}
			<MessageInput chatId={currentChatId} bind:prompt {generating} canFork={Boolean(currentChatId && isSavedChatId(currentChatId))} forkDisabled={generating} canCompact={Boolean(currentChatId && isSavedChatId(currentChatId))} compactDisabled={generating} canSideChat={Boolean(currentChatId)} onSubmit={(t) => void sendPrompt(t)} onStop={stopGeneration} onFork={() => void handleFork(history.currentId ?? '')} onCompact={() => void sendPrompt('/compact')} onSideChat={() => window.dispatchEvent(new CustomEvent('echo:open-tab', { detail: { chatId: currentChatId, tab: 'echo-side-chat' } }))} onSettings={() => window.dispatchEvent(new CustomEvent('echo:open-settings', { detail: { tab: 'general' } }))} />
		</div>
	{/if}
</div>

{#if activeElicitation}
	<ElicitationDialog
		data={activeElicitation.data as any}
		onResponse={(res) => void resolveEchoWmInteraction(activeElicitation!.id, res)}
	/>
{/if}

<ShareChatModal chatId={currentChatId} bind:show={showShareModal} />
