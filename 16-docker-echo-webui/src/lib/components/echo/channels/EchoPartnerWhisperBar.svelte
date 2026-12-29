<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { onMount, tick, getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';
	import { echoHostComponents, type EchoHostRichTextInputHandle } from '$lib/stores/echo/hostComponents';
	import { mobile, settings } from '$lib/stores';
	import { getEchoToken } from '$lib/apis/echo';
	import {
		getEchoPartnerState,
		interactEchoPartner,
		type EchoChannelPartnerMessage
	} from '$lib/apis/echo/channels';
	import { echoActiveChannelStates, echoPartnerWhispers } from '$lib/stores/echo';

	export let chatId: string = '';

	const i18n: Writable<i18nType> = getContext('i18n');

	let mounted = false;
	let loadedChatId = '';
	let partnerMessages: EchoChannelPartnerMessage[] = [];
	let partnerEchoNumber = 1;
	let loadingPartner = false;
	let actionBusy = false;
	let replyBusy = false;
	let draftBusy = false;

	let editingProposal = false;
	let proposalDraft = '';
	let activeWhisperIdSeen = '';
	let lastSyncedWhisperId = '';

	let drawerOpen = false;
	let replyInput = '';
	let drawerInputEl: EchoHostRichTextInputHandle | null = null;
	let drawerFeedEl: HTMLDivElement | null = null;

	const REASONING_DETAILS_RE = /<details[^>]*type=["']reasoning["'][^>]*>[\s\S]*?<\/details>/gi;
	const THINK_TAG_RE = /<(?:think|thought)>[\s\S]*?<\/(?:think|thought)>/gi;

	const extractVisibleAssistantText = (msg: EchoChannelPartnerMessage): string => {
		let raw = typeof msg?.content === 'string' ? msg.content : '';
		if (!raw.trim() && Array.isArray(msg?.output)) {
			const chunks: string[] = [];
			for (const item of msg.output) {
				if (!item || item.type !== 'message') continue;
				if (typeof item.text === 'string' && item.text) {
					chunks.push(item.text);
				} else if (typeof item.content === 'string' && item.content) {
					chunks.push(item.content);
				} else if (Array.isArray(item.content)) {
					for (const part of item.content) {
						if (!part) continue;
						if (typeof part === 'string') {
							chunks.push(part);
						} else if (typeof part.text === 'string' && part.text) {
							chunks.push(part.text);
						} else if (typeof part.output_text === 'string' && part.output_text) {
							chunks.push(part.output_text);
						}
					}
				}
			}
			raw = chunks.join('\n');
		}
		return raw.replace(REASONING_DETAILS_RE, '').replace(THINK_TAG_RE, '').trim();
	};

	const scrollDrawerToBottom = async () => {
		await tick();
		if (drawerFeedEl) {
			drawerFeedEl.scrollTop = drawerFeedEl.scrollHeight;
		}
	};

	const loadPartnerState = async (
		cid: string,
		options: { preserveIfEmpty?: boolean } = {}
	): Promise<EchoChannelPartnerMessage[] | null> => {
		const token = getEchoToken();
		if (!cid || !token) return null;
		loadingPartner = true;
		try {
			const res = await getEchoPartnerState(token, cid);
			if (cid !== normalizedChatId) return null;
			partnerEchoNumber = res.echo_number || 1;
			const loadedMessages = Array.isArray(res.messages) ? res.messages : [];
			if (loadedMessages.length > 0 || !options.preserveIfEmpty) {
				partnerMessages = loadedMessages;
			}
			lastSyncedWhisperId = res.active_whisper?.id || '';
			echoPartnerWhispers.update((all) => ({
				...all,
				[cid]: res.active_whisper ?? null
			}));
			if (drawerOpen) {
				void scrollDrawerToBottom();
			}
			return loadedMessages;
		} catch {
			// Silencieux si le membre n'a pas encore de partenaire ou n'est pas joined
			return null;
		} finally {
			if (cid === normalizedChatId) {
				loadingPartner = false;
			}
		}
	};

	$: normalizedChatId = (chatId || '').trim();
	$: channelState = normalizedChatId ? ($echoActiveChannelStates[normalizedChatId] ?? null) : null;
	$: myMember = channelState?.my_member ?? null;
	$: isJoined = myMember?.status === 'joined';
	$: echoNumber = myMember?.echo_number ?? partnerEchoNumber ?? 1;
	$: activeWhisper = normalizedChatId ? ($echoPartnerWhispers[normalizedChatId] ?? null) : null;
	$: visiblePartnerMessages = partnerMessages.filter(
		(msg) => !(msg.role === 'assistant' && msg.done === false && !extractVisibleAssistantText(msg))
	);

	$: if (mounted && normalizedChatId && normalizedChatId !== loadedChatId) {
		loadedChatId = normalizedChatId;
		partnerMessages = [];
		drawerOpen = false;
		editingProposal = false;
		proposalDraft = '';
		replyInput = '';
		activeWhisperIdSeen = '';
		lastSyncedWhisperId = '';
		void loadPartnerState(normalizedChatId);
	}

	$: if (activeWhisper && activeWhisper.id !== activeWhisperIdSeen) {
		activeWhisperIdSeen = activeWhisper.id;
		editingProposal = false;
		proposalDraft = activeWhisper.proposed_message || '';
		if (
			mounted &&
			normalizedChatId &&
			normalizedChatId === loadedChatId &&
			!replyBusy &&
			!draftBusy &&
			activeWhisper.id !== lastSyncedWhisperId
		) {
			lastSyncedWhisperId = activeWhisper.id;
			void loadPartnerState(normalizedChatId);
		}
	} else if (!activeWhisper && activeWhisperIdSeen) {
		activeWhisperIdSeen = '';
		editingProposal = false;
		proposalDraft = '';
	}

	const clearWhisperLocal = (cid: string) => {
		echoPartnerWhispers.update((all) => ({
			...all,
			[cid]: null
		}));
	};

	const handlePublish = async (customContent?: string) => {
		if (!normalizedChatId || actionBusy) return;
		const token = getEchoToken();
		if (!token) return;
		const textToPublish = (
			customContent ??
			(editingProposal ? proposalDraft : activeWhisper?.proposed_message) ??
			''
		).trim();
		if (!textToPublish) {
			toast.error($i18n.t('echo.channels.partner_empty_message'));
			return;
		}
		actionBusy = true;
		try {
			await interactEchoPartner(token, normalizedChatId, {
				action: 'publish',
				whisper_id: activeWhisper?.id,
				content: textToPublish
			});
			clearWhisperLocal(normalizedChatId);
			editingProposal = false;
			proposalDraft = '';
		} catch (err: any) {
			toast.error(err?.message || $i18n.t('echo.channels.partner_publish_error'));
		} finally {
			actionBusy = false;
		}
	};

	const handleDismiss = async () => {
		if (!normalizedChatId || !activeWhisper || actionBusy) return;
		const token = getEchoToken();
		if (!token) return;
		actionBusy = true;
		try {
			await interactEchoPartner(token, normalizedChatId, {
				action: 'dismiss',
				whisper_id: activeWhisper.id
			});
			clearWhisperLocal(normalizedChatId);
			editingProposal = false;
		} catch (err: any) {
			toast.error(err?.message || $i18n.t('echo.channels.partner_dismiss_error'));
		} finally {
			actionBusy = false;
		}
	};

	const toggleEditProposal = () => {
		if (!activeWhisper) return;
		if (!editingProposal) {
			proposalDraft = activeWhisper.proposed_message || '';
		}
		editingProposal = !editingProposal;
	};

	const openPrivateDrawer = () => {
		drawerOpen = !drawerOpen;
		if (drawerOpen) {
			void scrollDrawerToBottom();
		}
	};

	const handleSendPrivateReply = async () => {
		const text = replyInput.trim();
		if (!text || !normalizedChatId || replyBusy) return;
		const token = getEchoToken();
		if (!token) return;

		const optimisticUserMsg: EchoChannelPartnerMessage = {
			id: `local-u-${Date.now()}`,
			role: 'user',
			content: text,
			timestamp: Math.floor(Date.now() / 1000)
		};
		partnerMessages = [...partnerMessages, optimisticUserMsg];
		replyInput = '';
		drawerInputEl?.setText('');
		replyBusy = true;
		await scrollDrawerToBottom();

		try {
			const res = await interactEchoPartner(token, normalizedChatId, {
				action: 'reply',
				content: text
			});
			const reloaded = await loadPartnerState(normalizedChatId, { preserveIfEmpty: true });
			if ((!reloaded || reloaded.length === 0) && res?.reply) {
				partnerMessages = [
					...partnerMessages,
					{
						id: res.message_id || `local-a-${Date.now()}`,
						role: 'assistant',
						content: res.reply,
						timestamp: Math.floor(Date.now() / 1000)
					}
				];
				await scrollDrawerToBottom();
			}
		} catch (err: any) {
			toast.error(err?.message || $i18n.t('echo.channels.partner_unreachable', { num: echoNumber }));
		} finally {
			replyBusy = false;
		}
	};

	// « Réponds pour moi » : Écho rédige un brouillon (la saisie sert de consigne facultative).
	const handleDraft = async () => {
		if (!normalizedChatId || draftBusy || actionBusy || replyBusy) return;
		const token = getEchoToken();
		if (!token) return;
		const hintText = replyInput.trim();
		replyInput = '';
		drawerInputEl?.setText('');
		draftBusy = true;
		try {
			const res = await interactEchoPartner(token, normalizedChatId, {
				action: 'draft',
				content: hintText || undefined
			});
			// Le push WS echo_channel_whisper alimente déjà le store ; écriture idempotente en repli.
			if (res?.whisper) {
				const cid = normalizedChatId;
				lastSyncedWhisperId = res.whisper.id;
				echoPartnerWhispers.update((all) => ({ ...all, [cid]: res.whisper ?? null }));
			}
			await loadPartnerState(normalizedChatId);
		} catch (err: any) {
			if (!replyInput) {
				replyInput = hintText;
				drawerInputEl?.setText(hintText);
			}
			toast.error(err?.message || $i18n.t('echo.channels.partner_draft_error'));
		} finally {
			draftBusy = false;
		}
	};

	const handleDrawerRichKeydown = (e: CustomEvent<{ event: KeyboardEvent }>) => {
		const ev = e?.detail?.event;
		if (!ev || ev.isComposing) return;
		const isEnter = ev.key === 'Enter' || ev.keyCode === 13;
		if (!isEnter) return;
		const shouldSend = ($settings?.ctrlEnterToSend ?? false)
			? (ev.ctrlKey || ev.metaKey) && !ev.shiftKey
			: !ev.shiftKey;
		if (shouldSend) {
			ev.preventDefault();
			void handleSendPrivateReply();
		}
	};

	onMount(() => {
		mounted = true;
		if (normalizedChatId) {
			loadedChatId = normalizedChatId;
			void loadPartnerState(normalizedChatId);
		}
	});
</script>

{#if normalizedChatId && (isJoined || activeWhisper)}
	<div class="w-full max-w-full px-2.5 pb-1.5">
		<div class="mx-auto max-w-3xl space-y-1.5">
			<!-- Carte Chuchotement Privé Actif -->
			{#if activeWhisper && activeWhisper.status === 'pending'}
				<div
					class="relative z-[31] rounded-2xl border border-amber-500/35 bg-amber-50/90 dark:bg-amber-950/30 dark:border-amber-500/30 px-3.5 py-2.5 shadow-sm text-xs"
				>
					<div class="flex items-center justify-between gap-2 mb-1">
						<div class="flex items-center gap-1.5 font-semibold text-amber-900 dark:text-amber-200">
							<span>✨ Écho #{echoNumber}</span>
							<span class="font-normal text-amber-700/90 dark:text-amber-300/90">
								— {$i18n.t('echo.channels.whisper_want_to_say')}
							</span>
						</div>
						<span
							class="px-1.5 py-0.5 rounded-md text-[10px] font-medium bg-amber-500/15 text-amber-800 dark:text-amber-300"
						>
							{$i18n.t('echo.channels.whisper_private_badge')}
						</span>
					</div>

					{#if activeWhisper.rationale}
						<p class="text-[11px] text-amber-800/80 dark:text-amber-300/80 mb-1.5 italic">
							{activeWhisper.rationale}
						</p>
					{/if}

					{#if editingProposal}
						<textarea
							bind:value={proposalDraft}
							rows="3"
							class="w-full p-2 rounded-xl border border-amber-500/40 bg-white dark:bg-gray-900 text-xs max-md:text-base text-gray-900 dark:text-gray-100 focus:outline-none focus:ring-2 focus:ring-amber-500/40 mb-2"
							disabled={actionBusy}
						></textarea>
					{:else}
						<div
							class="rounded-xl bg-white/80 dark:bg-gray-900/70 border border-amber-500/20 px-3 py-2 text-xs text-gray-800 dark:text-gray-100 mb-2"
						>
							{#if ($settings?.renderMarkdownInAssistantMessages ?? true) && $echoHostComponents.Markdown}
								<div class="markdown-prose">
									<svelte:component
										this={$echoHostComponents.Markdown}
										id={activeWhisper.id}
										content={activeWhisper.proposed_message}
										done={true}
										allowHtml={false}
										allowRemoteContent={false}
									/>
								</div>
							{:else}
								<div class="whitespace-pre-wrap">{activeWhisper.proposed_message}</div>
							{/if}
						</div>
					{/if}

					<div class="flex flex-wrap items-center gap-1.5">
						<button
							type="button"
							class="inline-flex items-center gap-1 px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold transition disabled:opacity-50"
							disabled={actionBusy}
							on:click={() => handlePublish()}
						>
							{#if actionBusy}
								<EchoSpinner className="size-3" />
							{:else}
								<span>✅</span>
							{/if}
							<span>{$i18n.t('echo.channels.whisper_publish_btn')}</span>
						</button>

						<button
							type="button"
							class="inline-flex items-center gap-1 px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg bg-gray-200/80 dark:bg-gray-800 hover:bg-gray-300/80 dark:hover:bg-gray-700 text-gray-800 dark:text-gray-200 font-medium transition disabled:opacity-50"
							disabled={actionBusy}
							on:click={handleDismiss}
						>
							<span>❌</span>
							<span>{$i18n.t('echo.common.no')}</span>
						</button>

						<button
							type="button"
							class="inline-flex items-center gap-1 px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg border border-amber-500/35 bg-white/70 dark:bg-gray-900/60 hover:bg-amber-100/60 dark:hover:bg-amber-900/40 text-amber-900 dark:text-amber-200 font-medium transition disabled:opacity-50"
							disabled={actionBusy}
							on:click={toggleEditProposal}
						>
							<span>✏️</span>
							<span>{editingProposal ? $i18n.t('echo.channels.whisper_preview') : $i18n.t('echo.channels.whisper_adjust')}</span>
						</button>

						<button
							type="button"
							class="inline-flex items-center gap-1 px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-lg border border-gray-200 dark:border-gray-700 bg-white/70 dark:bg-gray-900/60 hover:bg-gray-100 dark:hover:bg-gray-800 text-gray-700 dark:text-gray-200 font-medium transition ml-auto"
							on:click={openPrivateDrawer}
						>
							<span>💬</span>
							<span>{$i18n.t('echo.channels.whisper_reply_to', { num: echoNumber })}</span>
						</button>
					</div>
				</div>
			{:else if isJoined}
				<!-- Accès discret au tiroir privé lorsque aucun chuchotement n'est actif -->
				<div class="flex items-center justify-end">
					<button
						type="button"
						class="inline-flex items-center gap-1.5 px-2.5 py-1 max-md:py-2 max-md:min-h-9 rounded-xl border border-gray-200/80 dark:border-gray-800 bg-gray-50/80 dark:bg-gray-900/70 hover:bg-gray-100 dark:hover:bg-gray-800 text-[11px] font-medium text-gray-600 dark:text-gray-300 transition"
						on:click={openPrivateDrawer}
					>
						<span>✨</span>
						<span>
							{drawerOpen
								? $i18n.t('echo.channels.drawer_hide', { num: echoNumber })
								: $i18n.t('echo.channels.drawer_show', { num: echoNumber })}
						</span>
						{#if visiblePartnerMessages.length > 0}
							<span
								class="px-1.5 py-0.2 rounded-full bg-gray-200 dark:bg-gray-700 text-[10px] font-mono"
							>
								{visiblePartnerMessages.length}
							</span>
						{/if}
					</button>
				</div>
			{/if}

			<!-- Tiroir Privé (Uk <-> Écho #k) -->
			{#if drawerOpen}
				<div
					class="relative z-[31] rounded-2xl border border-gray-200 dark:border-gray-800 bg-white/95 dark:bg-gray-900/95 shadow-md overflow-hidden text-xs"
				>
					<div
						class="flex items-center justify-between gap-2 px-3 py-2 border-b border-gray-100 dark:border-gray-800 bg-gray-50/80 dark:bg-gray-850/80"
					>
						<div
							class="min-w-0 flex-1 flex items-center gap-1.5 font-semibold text-gray-800 dark:text-gray-200"
							title={$i18n.t('echo.channels.drawer_title_attr', { num: echoNumber })}
						>
							<span class="truncate">{$i18n.t('echo.channels.drawer_header', { num: echoNumber })}</span>
							<span class="hidden sm:inline shrink-0 text-[10px] font-normal text-gray-500 dark:text-gray-400">
								{$i18n.t('echo.channels.drawer_invisible_hint')}
							</span>
						</div>
						<button
							type="button"
							class="shrink-0 inline-flex items-center justify-center size-7 max-md:size-9 rounded-lg text-gray-400 hover:text-gray-700 dark:hover:text-gray-200 hover:bg-gray-200/60 dark:hover:bg-gray-800/60 transition"
							on:click={() => (drawerOpen = false)}
							aria-label={$i18n.t('echo.channels.drawer_close_aria')}
						>
							×
						</button>
					</div>

					<div
						bind:this={drawerFeedEl}
						class="max-h-[min(12rem,30dvh)] overflow-y-auto p-3 space-y-2 bg-gray-50/30 dark:bg-gray-950/30"
					>
						{#if loadingPartner && visiblePartnerMessages.length === 0}
							<div class="flex items-center justify-center gap-2 py-4 text-gray-400">
								<EchoSpinner className="size-4" />
								<span>{$i18n.t('echo.channels.drawer_loading_history')}</span>
							</div>
						{:else if visiblePartnerMessages.length === 0}
							<div class="py-3 text-center text-gray-400 text-[11px]">
								{$i18n.t('echo.channels.drawer_empty_hint', { num: echoNumber })}
							</div>
						{:else}
							{#each visiblePartnerMessages as msg (msg.id)}
								{@const isUserMsg = msg.role === 'user'}
								{#if isUserMsg && msg.meta?.hidden_prompt}
									<div class="flex justify-center py-0.5">
										<span
											class="px-2 py-0.5 rounded-full bg-gray-100/80 dark:bg-gray-800/70 text-[10px] text-gray-500 dark:text-gray-400 italic"
										>
											{msg.meta?.display_label || $i18n.t('echo.channels.partner_action_fallback')}
										</span>
									</div>
								{:else}
									<div class="flex {isUserMsg ? 'justify-end' : 'justify-start'}">
										<div
											class="max-w-[85%] rounded-xl px-3 py-2 {isUserMsg
												? 'bg-indigo-600 text-white'
												: 'bg-white dark:bg-gray-850 border border-gray-200 dark:border-gray-800 text-gray-800 dark:text-gray-100'}"
										>
											<div class="text-[10px] font-semibold opacity-75 mb-0.5">
												{isUserMsg ? $i18n.t('echo.channels.sender_you') : `Écho #${echoNumber}`}
											</div>
											{#if isUserMsg}
												{#if ($settings?.renderMarkdownInUserMessages ?? true) && $echoHostComponents.Markdown}
													<div class="markdown-prose prose-invert">
														<svelte:component
															this={$echoHostComponents.Markdown}
															id={`${msg.id}-user`}
															content={msg.content}
															done={true}
															allowHtml={false}
															allowRemoteContent={false}
														/>
													</div>
												{:else}
													<div class="whitespace-pre-wrap">{msg.content}</div>
												{/if}
											{:else}
												{@const assistantText =
													extractVisibleAssistantText(msg) ||
													(msg.error
														? $i18n.t('echo.channels.partner_gen_error')
														: $i18n.t('echo.channels.partner_no_response'))}
												{#if ($settings?.renderMarkdownInAssistantMessages ?? true) && $echoHostComponents.Markdown}
													<div class="markdown-prose">
														<svelte:component
															this={$echoHostComponents.Markdown}
															id={msg.id}
															content={assistantText}
															done={true}
															allowHtml={false}
															allowRemoteContent={false}
														/>
													</div>
												{:else}
													<div class="whitespace-pre-wrap">{assistantText}</div>
												{/if}
											{/if}
										</div>
									</div>
								{/if}
							{/each}
						{/if}
						{#if replyBusy}
							<div class="flex items-center gap-1.5 text-[11px] text-gray-400">
								<EchoSpinner className="size-3.5" />
								<span>{$i18n.t('echo.channels.partner_thinking', { num: echoNumber })}</span>
							</div>
						{/if}
					</div>

					<form
						class="flex flex-wrap sm:flex-nowrap items-end gap-1.5 p-2 border-t border-gray-100 dark:border-gray-800 bg-white dark:bg-gray-900"
						on:submit|preventDefault={handleSendPrivateReply}
					>
						{#if $echoHostComponents.RichTextInput}
							<div
								class="min-w-0 flex-1 basis-full sm:basis-auto max-h-28 overflow-y-auto px-3 py-1.5 max-md:text-base max-md:py-2 rounded-xl border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-850 text-xs text-gray-900 dark:text-gray-100 focus-within:ring-1 focus-within:ring-indigo-500/50 scrollbar-hidden"
							>
								{#key $settings?.richTextInput ?? true}
									{#key $settings?.showFormattingToolbar ?? false}
										<svelte:component
											this={$echoHostComponents.RichTextInput}
											bind:this={drawerInputEl}
											id={`echo-partner-drawer-input-${normalizedChatId}`}
											editable={!replyBusy && !draftBusy}
											value={replyInput}
											onChange={(content: { md?: string }) => {
												replyInput = content?.md ?? '';
											}}
											richText={$settings?.richTextInput ?? true}
											messageInput={true}
											showFormattingToolbar={$settings?.showFormattingToolbar ?? false}
											floatingMenuPlacement="top-start"
											shiftEnter={!($settings?.ctrlEnterToSend ?? false) && !$mobile}
											placeholder={$i18n.t('echo.channels.drawer_input_placeholder', { num: echoNumber })}
											on:keydown={handleDrawerRichKeydown}
										/>
									{/key}
								{/key}
							</div>
						{:else}
							<input
								type="text"
								bind:value={replyInput}
								placeholder={$i18n.t('echo.channels.drawer_input_placeholder', { num: echoNumber })}
								class="min-w-0 flex-1 basis-full sm:basis-auto px-3 py-1.5 max-md:text-base max-md:py-2 rounded-xl border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-850 text-xs text-gray-900 dark:text-gray-100 placeholder-gray-400 focus:outline-none focus:ring-1 focus:ring-indigo-500/50"
								disabled={replyBusy || draftBusy}
							/>
						{/if}
						<button
							type="submit"
							class="inline-flex items-center justify-center shrink-0 whitespace-nowrap flex-1 sm:flex-none px-3 py-1.5 max-md:py-2 max-md:min-h-9 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-semibold disabled:opacity-50 transition"
							disabled={replyBusy || draftBusy || !replyInput.trim()}
						>
							{$i18n.t('echo.channels.send_btn')}
						</button>
						<button
							type="button"
							class="inline-flex items-center justify-center shrink-0 whitespace-nowrap flex-1 sm:flex-none gap-1 px-3 py-1.5 max-md:py-2 max-md:min-h-9 rounded-xl border border-amber-500/40 bg-amber-50/80 dark:bg-amber-950/30 hover:bg-amber-100/70 dark:hover:bg-amber-900/40 text-amber-900 dark:text-amber-200 font-semibold disabled:opacity-50 transition"
							disabled={replyBusy || actionBusy || draftBusy}
							title={$i18n.t('echo.channels.draft_btn_title')}
							on:click={handleDraft}
						>
							{#if draftBusy}
								<EchoSpinner className="size-3" />
							{:else}
								<span>✍️</span>
							{/if}
							<span>{$i18n.t('echo.channels.draft_btn')}</span>
						</button>
					</form>
				</div>
			{/if}
		</div>
	</div>
{/if}
