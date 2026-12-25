<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { createEventDispatcher, getContext, onDestroy, tick } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Markdown from '$lib/components/chat/Messages/Markdown.svelte';
	import { isSavedChatId } from '$lib/utils/chatId';
	import { getEchoToken } from '$lib/apis/echo';
	import { echoActiveModel, getEchoModelBadge } from '$lib/stores/echo';
	import {
		buildVerbatimMergeContent,
		createSideChat,
		deleteSideChat,
		getSideChatDetail,
		mergeSideChat,
		streamSideChatTurn,
		summarizeSideChat,
		type SideChatMessage,
		type SideChatSseEvent
	} from '$lib/apis/echo/side_chat';

	export let chatId: string = '';
	export let sideChatId: string = '';
	export let tabId: string = '';

	type UiSideChatMessage = SideChatMessage & { streaming?: boolean };

	const i18n: Writable<i18nType> = getContext('i18n');

	const dispatch = createEventDispatcher<{
		created: { tabId: string; sideChatId: string; title: string };
		titleChange: { tabId: string; title: string };
		closed: { tabId: string; sideChatId: string; merged: boolean };
	}>();

	let initializedKey = '';
	let activeSideId = '';
	let activeModel = '';
	let title = '';
	let loading = false;
	let streaming = false;
	let merging = false;
	let summarizing = false;

	let showMergePanel = false;
	let mergeMode: 'verbatim' | 'summary' = 'verbatim';
	let mergeEdited = false;
	let mergeDraft = '';
	let selectedIndices: number[] = [];

	let inputText = '';
	let abortController: AbortController | null = null;
	let feedContainer: HTMLDivElement | null = null;
	let messages: UiSideChatMessage[] = [];

	$: effectiveModel =
		messages.length === 0 && !streaming && $echoActiveModel ? $echoActiveModel : activeModel;
	$: activeModelBadge = getEchoModelBadge(effectiveModel);

	const scrollToBottom = async () => {
		await tick();
		if (feedContainer) {
			feedContainer.scrollTop = feedContainer.scrollHeight;
		}
	};

	const initSideChat = async (cid: string, sid: string) => {
		const token = getEchoToken();
		if (!token || !cid) return;

		loading = true;
		try {
			if (!sid) {
				initializedKey = `${cid}:__creating__`;
				const meta = await createSideChat(token, cid);
				if (chatId !== cid) return;
				activeSideId = meta.side_id;
				activeModel = meta.active_model ?? '';
				title = meta.title ?? '';
				messages = [];
				initializedKey = `${cid}:${meta.side_id}`;
				dispatch('created', {
					tabId,
					sideChatId: meta.side_id,
					title: meta.title ?? ''
				});
			} else {
				initializedKey = `${cid}:${sid}`;
				try {
					const detail = await getSideChatDetail(token, cid, sid);
					if (chatId !== cid) return;
					activeSideId = detail.meta.side_id;
					activeModel = detail.meta.active_model ?? '';
					title = detail.meta.title ?? '';
					messages = (detail.messages ?? []).map((m) => ({ ...m, streaming: false }));
					await scrollToBottom();
				} catch (err) {
					const msg = err instanceof Error ? err.message : String(err);
					if (/404|not found|introuvable/i.test(msg)) {
						const meta = await createSideChat(token, cid);
						if (chatId !== cid) return;
						activeSideId = meta.side_id;
						activeModel = meta.active_model ?? '';
						title = meta.title ?? '';
						messages = [];
						initializedKey = `${cid}:${meta.side_id}`;
						dispatch('created', {
							tabId,
							sideChatId: meta.side_id,
							title: meta.title ?? ''
						});
					} else {
						toast.error(msg || $i18n.t('echo.side_chat.request_error'));
					}
				}
			}
		} catch (err) {
			const msg = err instanceof Error ? err.message : $i18n.t('echo.side_chat.request_error');
			toast.error(msg);
		} finally {
			loading = false;
		}
	};

	$: {
		const normalizedChat = chatId && isSavedChatId(chatId) ? chatId : '';
		if (!normalizedChat) {
			initializedKey = '';
			activeSideId = '';
			activeModel = '';
			title = '';
			messages = [];
			loading = false;
		} else {
			const effectiveSid = sideChatId || activeSideId;
			const targetKey = effectiveSid
				? `${normalizedChat}:${effectiveSid}`
				: `${normalizedChat}:__creating__`;
			if (targetKey !== initializedKey) {
				void initSideChat(normalizedChat, sideChatId);
			}
		}
	}

	onDestroy(() => {
		abortController?.abort();
		abortController = null;
	});

	const handleCloseClick = async () => {
		if (merging) return;
		abortController?.abort();
		abortController = null;

		const sid = activeSideId;
		if (sid && chatId) {
			const token = getEchoToken();
			if (token) {
				void deleteSideChat(token, chatId, sid).catch(() => {});
			}
		}
		dispatch('closed', { tabId, sideChatId: sid, merged: false });
	};

	const openMergePanel = () => {
		if (streaming || loading || messages.length === 0 || !activeSideId) return;
		const withText = messages.filter((m) => m.text.trim().length > 0);
		const lastAssistant = [...withText].reverse().find((m) => m.role !== 'user');
		const fallbackMsg = withText.at(-1);
		const chosen = lastAssistant ?? fallbackMsg;

		selectedIndices = chosen ? [chosen.step_index] : [];
		mergeMode = 'verbatim';
		mergeEdited = false;
		mergeDraft = buildVerbatimMergeContent(messages, selectedIndices);
		showMergePanel = true;
	};

	const toggleMessageSelection = (stepIndex: number) => {
		if (selectedIndices.includes(stepIndex)) {
			selectedIndices = selectedIndices.filter((idx) => idx !== stepIndex);
		} else {
			selectedIndices = [...selectedIndices, stepIndex];
		}
		if (!mergeEdited && mergeMode === 'verbatim') {
			mergeDraft = buildVerbatimMergeContent(messages, selectedIndices);
		}
	};

	const handleSummarizeBeforeMerge = async () => {
		if (summarizing || !activeSideId || !chatId) return;
		const token = getEchoToken();
		if (!token) return;

		summarizing = true;
		try {
			const res = await summarizeSideChat(
				token,
				chatId,
				activeSideId,
				selectedIndices.length > 0 ? selectedIndices : undefined
			);
			mergeDraft = res.summary ?? '';
			mergeMode = 'summary';
			mergeEdited = false;
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.side_chat.request_error'));
		} finally {
			summarizing = false;
		}
	};

	const handleConfirmMerge = async () => {
		if (merging || !activeSideId || !chatId) return;
		const content = mergeDraft.trim();
		if (!content) return;
		const token = getEchoToken();
		if (!token) return;

		merging = true;
		try {
			await mergeSideChat(token, chatId, activeSideId, content, mergeMode, title || undefined);
			toast.success($i18n.t('echo.side_chat.merged_toast'));
			showMergePanel = false;
			dispatch('closed', { tabId, sideChatId: activeSideId, merged: true });
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.side_chat.request_error'));
		} finally {
			merging = false;
		}
	};

	const handleSend = async () => {
		const trimmed = inputText.trim();
		if (!trimmed || streaming || loading || !activeSideId || !chatId) return;
		const token = getEchoToken();
		if (!token) return;

		inputText = '';
		const maxStep = messages.reduce((acc, m) => Math.max(acc, m.step_index), 0);
		const userStep = maxStep + 1;
		const assistantStep = maxStep + 2;

		const userMsg: UiSideChatMessage = {
			step_index: userStep,
			role: 'user',
			text: trimmed
		};
		const assistantMsg: UiSideChatMessage = {
			step_index: assistantStep,
			role: 'assistant',
			text: '',
			thinking: '',
			tools: [],
			streaming: true
		};

		messages = [...messages, userMsg, assistantMsg];
		streaming = true;
		const controller = new AbortController();
		abortController = controller;
		await scrollToBottom();

		const updateAssistant = (updater: (msg: UiSideChatMessage) => UiSideChatMessage) => {
			messages = messages.map((m, idx) => (idx === messages.length - 1 ? updater(m) : m));
		};

		try {
			await streamSideChatTurn(
				token,
				chatId,
				activeSideId,
				trimmed,
				(evt: SideChatSseEvent) => {
					if (evt.type === 'meta') {
						if (evt.active_model) activeModel = evt.active_model;
						if (evt.title && evt.title !== title) {
							title = evt.title;
							dispatch('titleChange', { tabId, title: evt.title });
						}
					} else if (evt.type === 'thinking') {
						updateAssistant((m) => ({
							...m,
							thinking: `${m.thinking ?? ''}${evt.delta}`
						}));
						void scrollToBottom();
					} else if (evt.type === 'delta') {
						updateAssistant((m) => ({
							...m,
							text: `${m.text}${evt.delta}`
						}));
						void scrollToBottom();
					} else if (evt.type === 'tool_start') {
						updateAssistant((m) => ({
							...m,
							tools: [...(m.tools ?? []), { name: evt.name, args: evt.args, status: 'running' }]
						}));
						void scrollToBottom();
					} else if (evt.type === 'tool_done') {
						updateAssistant((m) => {
							const tools = [...(m.tools ?? [])];
							const idx = [...tools].reverse().findIndex((t) => t.name === evt.name);
							if (idx >= 0) {
								const realIdx = tools.length - 1 - idx;
								tools[realIdx] = { ...tools[realIdx], status: evt.status ?? 'done' };
							} else {
								tools.push({ name: evt.name, status: evt.status ?? 'done' });
							}
							return { ...m, tools };
						});
					} else if (evt.type === 'model_switch') {
						if (evt.model) activeModel = evt.model;
					} else if (evt.type === 'done') {
						if (evt.active_model) activeModel = evt.active_model;
						updateAssistant((m) => ({
							...m,
							step_index: evt.step_index ?? m.step_index,
							streaming: false
						}));
					} else if (evt.type === 'error') {
						toast.error(evt.error || $i18n.t('echo.side_chat.request_error'));
						updateAssistant((m) => ({ ...m, streaming: false }));
					}
				},
				controller.signal
			);
		} catch (err) {
			if (!(err instanceof DOMException && err.name === 'AbortError')) {
				toast.error(
					err instanceof Error ? err.message : $i18n.t('echo.side_chat.request_error')
				);
			}
		} finally {
			updateAssistant((m) => ({ ...m, streaming: false }));
			streaming = false;
			if (abortController === controller) {
				abortController = null;
			}
		}
	};

	const handleKeydown = (e: KeyboardEvent) => {
		if (e.key === 'Enter' && !e.shiftKey) {
			e.preventDefault();
			void handleSend();
		}
	};
</script>

<div class="flex h-full w-full flex-col bg-white dark:bg-gray-900 text-gray-900 dark:text-gray-100">
	{#if !chatId || !isSavedChatId(chatId)}
		<div class="flex flex-1 items-center justify-center p-6 text-center text-sm text-gray-500 dark:text-gray-400">
			{$i18n.t('echo.side_chat.needs_chat')}
		</div>
	{:else}
		<!-- Header -->
		<div class="flex items-center justify-between gap-2 border-b border-gray-200 dark:border-gray-800 px-3 py-2 bg-gray-50 dark:bg-gray-850">
			<div class="flex min-w-0 items-center gap-2">
				<span class="truncate text-sm font-medium">
					{title || $i18n.t('echo.tabs.side_chat')}
				</span>
				{#if activeModelBadge}
					<span
						class="shrink-0 inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium {activeModelBadge.badgeClass}"
					>
						{activeModelBadge.labelKey ? $i18n.t(activeModelBadge.labelKey) : activeModelBadge.label}
					</span>
				{/if}
			</div>
			<div class="flex shrink-0 items-center gap-1.5">
				<button
					type="button"
					class="rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2.5 py-1 text-xs font-medium text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-40 disabled:cursor-not-allowed transition"
					disabled={streaming || loading || messages.length === 0 || !activeSideId}
					on:click={openMergePanel}
				>
					{$i18n.t('echo.side_chat.merge')}
				</button>
				<button
					type="button"
					class="rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2.5 py-1 text-xs font-medium text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-40 disabled:cursor-not-allowed transition"
					disabled={merging}
					on:click={handleCloseClick}
				>
					{$i18n.t('echo.side_chat.close')}
				</button>
			</div>
		</div>

		<!-- Merge Drawer -->
		{#if showMergePanel}
			<div class="border-b border-gray-200 dark:border-gray-800 bg-gray-50 dark:bg-gray-850 p-3 space-y-2.5">
				<div class="flex items-center justify-between gap-2">
					<div class="text-xs font-semibold text-gray-800 dark:text-gray-200">
						{$i18n.t('echo.side_chat.merge_title')}
					</div>
					<span class="rounded-full border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2 py-0.5 text-[11px] text-gray-600 dark:text-gray-300">
						{mergeMode === 'summary'
							? $i18n.t('echo.side_chat.merge_mode_summary')
							: $i18n.t('echo.side_chat.merge_mode_verbatim')}
					</span>
				</div>
				<p class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.side_chat.merge_hint')}
				</p>

				<div class="space-y-1">
					<div class="text-[11px] font-medium text-gray-600 dark:text-gray-300">
						{$i18n.t('echo.side_chat.merge_select_messages')}
					</div>
					<div class="max-h-28 overflow-y-auto rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 divide-y divide-gray-100 dark:divide-gray-800">
						{#each messages.filter((m) => m.text.trim().length > 0) as msg (msg.step_index)}
							<label class="flex cursor-pointer items-center gap-2 px-2.5 py-1.5 text-xs hover:bg-gray-50 dark:hover:bg-gray-800/60">
								<input
									type="checkbox"
									checked={selectedIndices.includes(msg.step_index)}
									on:change={() => toggleMessageSelection(msg.step_index)}
									class="rounded border-gray-300 dark:border-gray-600"
								/>
								<span class="shrink-0 font-medium text-gray-700 dark:text-gray-300">
									{msg.role === 'user'
										? $i18n.t('echo.side_chat.role_user')
										: $i18n.t('echo.side_chat.role_assistant')}
								</span>
								<span class="truncate text-gray-500 dark:text-gray-400">
									{msg.text.trim().slice(0, 90)}
								</span>
							</label>
						{/each}
					</div>
				</div>

				<textarea
					bind:value={mergeDraft}
					on:input={() => (mergeEdited = true)}
					rows="4"
					placeholder={$i18n.t('echo.side_chat.merge_placeholder')}
					class="w-full resize-y rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 p-2 text-xs text-gray-900 dark:text-gray-100 focus:outline-none focus:ring-1 focus:ring-gray-400"
				/>

				<div class="flex flex-wrap items-center justify-between gap-2">
					<button
						type="button"
						class="rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2.5 py-1 text-xs font-medium text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-40 transition"
						disabled={summarizing || merging}
						on:click={handleSummarizeBeforeMerge}
					>
						{summarizing
							? $i18n.t('echo.side_chat.summarizing')
							: $i18n.t('echo.side_chat.summarize_before_merge')}
					</button>
					<div class="flex items-center gap-1.5">
						<button
							type="button"
							class="rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2.5 py-1 text-xs text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800 transition"
							disabled={merging}
							on:click={() => (showMergePanel = false)}
						>
							{$i18n.t('echo.side_chat.cancel')}
						</button>
						<button
							type="button"
							class="rounded-lg bg-gray-900 dark:bg-white px-3 py-1 text-xs font-medium text-white dark:text-gray-900 hover:opacity-90 disabled:opacity-40 transition"
							disabled={merging || !mergeDraft.trim()}
							on:click={handleConfirmMerge}
						>
							{$i18n.t('echo.side_chat.confirm_merge')}
						</button>
					</div>
				</div>
			</div>
		{/if}

		<!-- Message Feed -->
		<div bind:this={feedContainer} class="flex-1 overflow-y-auto px-3 py-3 space-y-3">
			{#if loading}
				<div class="flex h-full items-center justify-center gap-2 text-xs text-gray-500 dark:text-gray-400">
					<Spinner className="size-4" />
					<span>{$i18n.t('echo.side_chat.loading')}</span>
				</div>
			{:else if messages.length === 0}
				<div class="flex h-full items-center justify-center text-center text-xs text-gray-500 dark:text-gray-400 px-4">
					{$i18n.t('echo.side_chat.empty_state')}
				</div>
			{:else}
				{#each messages as msg (msg.step_index)}
					{#if msg.role === 'user'}
						<div class="flex justify-end">
							<div class="max-w-[85%] rounded-2xl bg-gray-100 dark:bg-gray-800 px-3.5 py-2 text-sm whitespace-pre-wrap break-words text-gray-900 dark:text-gray-100">
								{msg.text}
							</div>
						</div>
					{:else}
						<div class="flex flex-col gap-1.5 max-w-full">
							{#if msg.thinking}
								<details class="rounded-lg border border-gray-200 dark:border-gray-800 bg-gray-50 dark:bg-gray-850 px-2.5 py-1.5 text-xs text-gray-600 dark:text-gray-400">
									<summary class="cursor-pointer select-none font-medium">
										{$i18n.t('echo.side_chat.thinking')}
									</summary>
									<div class="mt-1.5 whitespace-pre-wrap break-words font-mono text-[11px]">
										{msg.thinking}
									</div>
								</details>
							{/if}

							{#if msg.tools && msg.tools.length > 0}
								<div class="flex flex-wrap items-center gap-1.5 text-[11px] text-gray-500 dark:text-gray-400">
									<span>{$i18n.t('echo.side_chat.tools_used')}</span>
									{#each msg.tools as tool, tIdx (`${msg.step_index}-${tIdx}`)}
										<span class="rounded border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-850 px-1.5 py-0.5 font-mono">
											{tool.name}{tool.status ? ` (${tool.status})` : ''}
										</span>
									{/each}
								</div>
							{/if}

							<div class="prose dark:prose-invert max-w-none text-sm">
								{#if msg.text}
									<Markdown
										id={`side-${activeSideId}-${msg.step_index}`}
										content={msg.text}
										done={!msg.streaming}
									/>
								{:else if msg.streaming}
									<div class="flex items-center gap-1.5 py-1 text-xs text-gray-400">
										<Spinner className="size-3.5" />
									</div>
								{/if}
							</div>
						</div>
					{/if}
				{/each}
			{/if}
		</div>

		<!-- Input Bar -->
		<div class="border-t border-gray-200 dark:border-gray-800 bg-gray-50 dark:bg-gray-850 p-2.5">
			<div class="flex items-end gap-2">
				<textarea
					bind:value={inputText}
					on:keydown={handleKeydown}
					rows="2"
					placeholder={$i18n.t('echo.side_chat.placeholder')}
					disabled={loading || !activeSideId}
					class="flex-1 resize-none rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-3 py-2 text-sm text-gray-900 dark:text-gray-100 focus:outline-none focus:ring-1 focus:ring-gray-400 disabled:opacity-50"
				/>
				{#if streaming}
					<button
						type="button"
						class="shrink-0 rounded-xl bg-red-600 px-3 py-2 text-xs font-medium text-white hover:bg-red-700 transition"
						on:click={() => abortController?.abort()}
					>
						{$i18n.t('echo.side_chat.stop')}
					</button>
				{:else}
					<button
						type="button"
						class="shrink-0 rounded-xl bg-gray-900 dark:bg-white px-3 py-2 text-xs font-medium text-white dark:text-gray-900 hover:opacity-90 disabled:opacity-40 transition"
						disabled={loading || !activeSideId || !inputText.trim()}
						on:click={handleSend}
					>
						{$i18n.t('echo.side_chat.send')}
					</button>
				{/if}
			</div>
		</div>
	{/if}
</div>
