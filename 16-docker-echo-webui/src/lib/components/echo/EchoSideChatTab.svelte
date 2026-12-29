<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { createEventDispatcher, getContext, onDestroy, tick } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';
	import EchoModal from '$lib/components/echo/ui/EchoModal.svelte';
	import { echoHostComponents } from '$lib/stores/echo/hostComponents';
	import type { EchoHostRichTextInputHandle } from '$lib/stores/echo/hostComponents';
	import EchoIcon from '$lib/components/echo/ui/EchoIcon.svelte';
	import { mobile, settings, user } from '$lib/stores';
	import { isSavedChatId } from '$lib/utils/chatId';
	import { getEchoToken } from '$lib/apis/echo';
	import { echoActiveModel, getEchoModelBadge } from '$lib/stores/echo';
	import {
		buildSideChatHistory,
		buildVerbatimMergeContent,
		createSideChat,
		deleteSideChat,
		getSideChatDetail,
		mergeSideChat,
		streamSideChatTurn,
		summarizeSideChat,
		type SideChatSseEvent,
		type UiSideChatMessage
	} from '$lib/apis/echo/side_chat';

	export let chatId: string = '';
	export let sideChatId: string = '';
	export let tabId: string = '';
	export let parentModelId: string = '';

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
	let textareaEl: HTMLTextAreaElement | null = null;
	let richInputEl: EchoHostRichTextInputHandle | null = null;
	let abortController: AbortController | null = null;
	let feedContainer: HTMLDivElement | null = null;
	let autoScroll = true;
	let clientSeq = 0;
	let messages: UiSideChatMessage[] = [];

	const nextClientId = (sid: string) => `sc-${sid || 'tmp'}-${++clientSeq}`;

	$: effectiveModel =
		messages.length === 0 && !streaming && $echoActiveModel ? $echoActiveModel : activeModel;
	$: activeModelBadge = getEchoModelBadge(effectiveModel);
	$: activeModelLabel = activeModelBadge
		? activeModelBadge.labelKey
			? $i18n.t(activeModelBadge.labelKey)
			: activeModelBadge.label
		: '';
	$: containerId = `echo-side-chat-${tabId || activeSideId || 'feed'}`;
	$: sideHistory = buildSideChatHistory(messages, {
		sideId: activeSideId,
		parentModelId,
		modelLabel: activeModelLabel
	});

	const resizeInput = () => {
		if (!textareaEl) return;
		textareaEl.style.height = 'auto';
		textareaEl.style.height = `${Math.min(textareaEl.scrollHeight, 192)}px`;
	};

	const handleFeedScroll = () => {
		if (!feedContainer) return;
		autoScroll =
			feedContainer.scrollHeight - feedContainer.scrollTop - feedContainer.clientHeight <= 48;
	};

	const scrollToBottom = async (force = false) => {
		await tick();
		if (feedContainer && (force || autoScroll)) {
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
					messages = (detail.messages ?? []).map((m) => ({
						...m,
						client_id: nextClientId(detail.meta.side_id),
						streaming: false
					}));
					autoScroll = true;
					await scrollToBottom(true);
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
		richInputEl?.setText('');
		if (textareaEl) {
			textareaEl.style.height = 'auto';
		}
		const nextStep =
			messages.length === 0
				? 0
				: messages.reduce((acc, m) => Math.max(acc, m.step_index), -1) + 1;
		const userStep = nextStep;
		const assistantStep = nextStep + 1;
		const nowSec = Math.floor(Date.now() / 1000);

		const userMsg: UiSideChatMessage = {
			client_id: nextClientId(activeSideId),
			step_index: userStep,
			role: 'user',
			text: trimmed,
			updated_at: nowSec
		};
		const assistantMsg: UiSideChatMessage = {
			client_id: nextClientId(activeSideId),
			step_index: assistantStep,
			role: 'assistant',
			text: '',
			thinking: '',
			tools: [],
			updated_at: nowSec,
			streaming: true
		};

		messages = [...messages, userMsg, assistantMsg];
		streaming = true;
		autoScroll = true;
		const controller = new AbortController();
		abortController = controller;
		await scrollToBottom(true);

		let thinkingStartedAt: number | null = null;
		const flushThinkingDuration = (): number | undefined => {
			if (thinkingStartedAt === null) return undefined;
			const duration = Math.max(1, Math.round((Date.now() - thinkingStartedAt) / 1000));
			thinkingStartedAt = null;
			return duration;
		};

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
						if (thinkingStartedAt === null) {
							thinkingStartedAt = Date.now();
						}
						updateAssistant((m) => ({
							...m,
							thinking: `${m.thinking ?? ''}${evt.delta}`
						}));
						void scrollToBottom(false);
					} else if (evt.type === 'delta') {
						const duration = flushThinkingDuration();
						updateAssistant((m) => ({
							...m,
							text: `${m.text}${evt.delta}`,
							...(duration !== undefined && m.thinking_duration === undefined
								? { thinking_duration: duration }
								: {})
						}));
						void scrollToBottom(false);
					} else if (evt.type === 'tool_start') {
						const duration = flushThinkingDuration();
						updateAssistant((m) => ({
							...m,
							tools: [...(m.tools ?? []), { name: evt.name, args: evt.args, status: 'running' }],
							...(duration !== undefined && m.thinking_duration === undefined
								? { thinking_duration: duration }
								: {})
						}));
						void scrollToBottom(false);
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
						const duration = flushThinkingDuration();
						if (evt.active_model) activeModel = evt.active_model;
						updateAssistant((m) => ({
							...m,
							step_index: evt.step_index ?? m.step_index,
							streaming: false,
							...(duration !== undefined && m.thinking_duration === undefined
								? { thinking_duration: duration }
								: {})
						}));
					} else if (evt.type === 'error') {
						const duration = flushThinkingDuration();
						const errMsg = evt.error || $i18n.t('echo.side_chat.request_error');
						toast.error(errMsg);
						updateAssistant((m) => ({
							...m,
							...(duration !== undefined && m.thinking_duration === undefined
								? { thinking_duration: duration }
								: {}),
							error: errMsg,
							streaming: false
						}));
					}
				},
				controller.signal
			);
		} catch (err) {
			if (!(err instanceof DOMException && err.name === 'AbortError')) {
				const errMsg =
					err instanceof Error ? err.message : $i18n.t('echo.side_chat.request_error');
				toast.error(errMsg);
				updateAssistant((m) => ({
					...m,
					error: errMsg,
					streaming: false
				}));
			}
		} finally {
			const duration = flushThinkingDuration();
			updateAssistant((m) => ({
				...m,
				streaming: false,
				...(duration !== undefined && m.thinking_duration === undefined
					? { thinking_duration: duration }
					: {})
			}));
			streaming = false;
			if (abortController === controller) {
				abortController = null;
			}
		}
	};

	const isSendKeyEvent = (ev: KeyboardEvent): boolean => {
		if (ev.isComposing) return false;
		const isEnter = ev.key === 'Enter' || ev.keyCode === 13;
		if (!isEnter) return false;
		return ($settings?.ctrlEnterToSend ?? false)
			? (ev.ctrlKey || ev.metaKey) && !ev.shiftKey
			: !ev.shiftKey;
	};

	const handleKeydown = (e: KeyboardEvent) => {
		if (isSendKeyEvent(e)) {
			e.preventDefault();
			void handleSend();
		}
	};

	const handleRichKeydown = (e: CustomEvent<{ event: KeyboardEvent }>) => {
		const ev = e?.detail?.event;
		if (!ev) return;
		if (isSendKeyEvent(ev)) {
			ev.preventDefault();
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

		<!-- Message Feed -->
		<div
			id={containerId}
			bind:this={feedContainer}
			on:scroll={handleFeedScroll}
			class="flex-1 min-h-0 overflow-y-auto scrollbar-hover"
		>
			{#if loading}
				<div class="flex h-full items-center justify-center gap-2 text-xs text-gray-500 dark:text-gray-400">
					<EchoSpinner className="size-4" />
					<span>{$i18n.t('echo.side_chat.loading')}</span>
				</div>
			{:else if messages.length === 0}
				<div class="flex h-full items-center justify-center text-center text-xs text-gray-500 dark:text-gray-400 px-4">
					{$i18n.t('echo.side_chat.empty_state')}
				</div>
			{:else}
				{#if $echoHostComponents.Messages}
					<svelte:component
						this={$echoHostComponents.Messages}
						className="flex w-full pt-1 pb-0 [&_.pb-18]:!pb-4"
						chatId=""
						user={$user}
						prompt=""
						readOnly={true}
						allowDelete={false}
						selectedModels={parentModelId ? [parentModelId] : []}
						atSelectedModel={null}
						history={sideHistory}
						bind:autoScroll
						messagesContainerId={containerId}
						sendMessage={() => {}}
						continueResponse={() => {}}
						regenerateResponse={() => {}}
						mergeResponses={() => {}}
						chatActionHandler={() => {}}
					/>
				{/if}
			{/if}
		</div>

		<!-- Input Bar -->
		<div class="px-3 pb-3 pt-2 bg-white dark:bg-gray-900">
			<div class="flex items-end gap-2 rounded-3xl border border-gray-100/50 dark:border-gray-850/50 hover:border-gray-200 focus-within:border-gray-200 hover:dark:border-gray-800 focus-within:dark:border-gray-800 shadow-lg bg-white/5 dark:bg-gray-500/5 backdrop-blur-sm transition px-1.5 py-1.5">
				{#if $echoHostComponents.RichTextInput}
					<div
						class="flex-1 min-w-0 max-h-48 overflow-y-auto px-2.5 py-1.5 text-sm text-gray-900 dark:text-gray-100 scrollbar-hidden"
					>
						{#key $settings?.richTextInput ?? true}
							{#key $settings?.showFormattingToolbar ?? false}
								<svelte:component
									this={$echoHostComponents.RichTextInput}
									bind:this={richInputEl}
									id={`${containerId}-input`}
									editable={!loading && Boolean(activeSideId)}
									value={inputText}
									onChange={(content: { md?: string }) => {
										inputText = content?.md ?? '';
									}}
									richText={$settings?.richTextInput ?? true}
									messageInput={true}
									showFormattingToolbar={$settings?.showFormattingToolbar ?? false}
									floatingMenuPlacement="top-start"
									shiftEnter={!($settings?.ctrlEnterToSend ?? false) && !$mobile}
									placeholder={$i18n.t('echo.side_chat.placeholder')}
									on:keydown={handleRichKeydown}
								/>
							{/key}
						{/key}
					</div>
				{:else}
					<textarea
						bind:this={textareaEl}
						bind:value={inputText}
						on:input={resizeInput}
						on:keydown={handleKeydown}
						rows="1"
						placeholder={$i18n.t('echo.side_chat.placeholder')}
						disabled={loading || !activeSideId}
						class="flex-1 max-h-48 overflow-y-auto bg-transparent px-2.5 py-1.5 text-sm text-gray-900 dark:text-gray-100 placeholder:text-gray-400 dark:placeholder:text-gray-500 outline-hidden resize-none disabled:opacity-50 scrollbar-hidden"
					></textarea>
				{/if}
				{#if streaming}
					<button
						type="button"
						aria-label={$i18n.t('echo.side_chat.stop')}
						class="shrink-0 bg-white hover:bg-gray-100 text-gray-800 dark:bg-gray-700 dark:text-white dark:hover:bg-gray-800 transition rounded-full p-[0.3125rem]"
						on:click={() => abortController?.abort()}
					>
						<svg
							xmlns="http://www.w3.org/2000/svg"
							viewBox="0 0 24 24"
							fill="currentColor"
							class="size-5"
						>
							<path
								fill-rule="evenodd"
								d="M2.25 12c0-5.385 4.365-9.75 9.75-9.75s9.75 4.365 9.75 9.75-4.365 9.75-9.75 9.75S2.25 17.385 2.25 12zm6-2.438c0-.724.588-1.312 1.313-1.312h4.874c.725 0 1.313.588 1.313 1.313v4.874c0 .725-.588 1.313-1.313 1.313H9.564a1.312 1.312 0 01-1.313-1.313V9.564z"
								clip-rule="evenodd"
							/>
						</svg>
					</button>
				{:else}
					<button
						type="button"
						aria-label={$i18n.t('echo.side_chat.send')}
						class="shrink-0 {!loading && activeSideId && inputText.trim()
							? 'bg-black text-white hover:bg-gray-900 dark:bg-white dark:text-black dark:hover:bg-gray-100'
							: 'text-white bg-gray-200 dark:text-gray-900 dark:bg-gray-700'} transition rounded-full p-[0.3125rem] disabled:cursor-not-allowed"
						disabled={loading || !activeSideId || !inputText.trim()}
						on:click={handleSend}
					>
						<svg
							xmlns="http://www.w3.org/2000/svg"
							viewBox="0 0 16 16"
							fill="currentColor"
							class="size-5"
						>
							<path
								fill-rule="evenodd"
								d="M8 14a.75.75 0 0 1-.75-.75V4.56L4.03 7.78a.75.75 0 0 1-1.06-1.06l4.5-4.5a.75.75 0 0 1 1.06 0l4.5 4.5a.75.75 0 0 1-1.06 1.06L8.75 4.56v8.69A.75.75 0 0 1 8 14Z"
								clip-rule="evenodd"
							/>
						</svg>
					</button>
				{/if}
			</div>
		</div>

		<!-- Merge Modal -->
		<EchoModal
			bind:show={showMergePanel}
			size="md"
			ariaLabel={$i18n.t('echo.side_chat.merge_title')}
			onRequestClose={() => {
				if (!merging) showMergePanel = false;
			}}
		>
			<div class="p-4 sm:p-5 space-y-3 text-gray-900 dark:text-gray-100">
				<div class="flex items-center justify-between gap-2">
					<div class="flex min-w-0 items-center gap-2">
						<h3 class="truncate text-sm font-semibold">
							{$i18n.t('echo.side_chat.merge_title')}
						</h3>
						<span class="shrink-0 rounded-full border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-850 px-2 py-0.5 text-[11px] text-gray-600 dark:text-gray-300">
							{mergeMode === 'summary'
								? $i18n.t('echo.side_chat.merge_mode_summary')
								: $i18n.t('echo.side_chat.merge_mode_verbatim')}
						</span>
					</div>
					<button
						type="button"
						aria-label={$i18n.t('echo.side_chat.close')}
						disabled={merging}
						class="rounded-full p-1 text-gray-500 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-gray-800 dark:hover:text-gray-100 disabled:opacity-40 transition"
						on:click={() => (showMergePanel = false)}
					>
						<EchoIcon name="x-mark" className="size-4" />
					</button>
				</div>

				<p class="text-xs text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.side_chat.merge_hint')}
				</p>

				<div class="space-y-1.5">
					<div class="text-xs font-medium text-gray-600 dark:text-gray-300">
						{$i18n.t('echo.side_chat.merge_select_messages')}
					</div>
					<div class="max-h-36 overflow-y-auto rounded-xl border border-gray-200 dark:border-gray-700 bg-gray-50/60 dark:bg-gray-850/60 divide-y divide-gray-100 dark:divide-gray-800">
						{#each messages.filter((m) => m.text.trim().length > 0) as msg (msg.client_id ?? msg.step_index)}
							<label class="flex cursor-pointer items-center gap-2 px-3 py-2 text-xs hover:bg-gray-100/80 dark:hover:bg-gray-800/60">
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
					rows="5"
					placeholder={$i18n.t('echo.side_chat.merge_placeholder')}
					class="w-full resize-y rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 p-2.5 text-xs text-gray-900 dark:text-gray-100 focus:outline-none focus:ring-1 focus:ring-gray-400"
				></textarea>

				<div class="flex flex-wrap items-center justify-between gap-2 pt-1">
					<button
						type="button"
						class="rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-3 py-1.5 text-xs font-medium text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-40 transition"
						disabled={summarizing || merging}
						on:click={handleSummarizeBeforeMerge}
					>
						{summarizing
							? $i18n.t('echo.side_chat.summarizing')
							: $i18n.t('echo.side_chat.summarize_before_merge')}
					</button>
					<div class="flex items-center gap-2">
						<button
							type="button"
							class="rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-3 py-1.5 text-xs text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-40 transition"
							disabled={merging}
							on:click={() => (showMergePanel = false)}
						>
							{$i18n.t('echo.side_chat.cancel')}
						</button>
						<button
							type="button"
							class="rounded-xl bg-gray-900 dark:bg-white px-3.5 py-1.5 text-xs font-medium text-white dark:text-gray-900 hover:opacity-90 disabled:opacity-40 transition"
							disabled={merging || !mergeDraft.trim()}
							on:click={handleConfirmMerge}
						>
							{$i18n.t('echo.side_chat.confirm_merge')}
						</button>
					</div>
				</div>
			</div>
		</EchoModal>
	{/if}
</div>
