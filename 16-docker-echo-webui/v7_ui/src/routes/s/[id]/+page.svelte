<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { toast } from 'svelte-sonner';
	import dayjs from '$lib/dayjs';
	import { cloneSharedChatById, getChatByShareId } from '$lib/apis/chats';
	import { user } from '$lib/stores';
	import {
		registerEchoHostComponents,
		type EchoHostComponent
	} from '$lib/stores/echo/hostComponents';
	import type { ChatHistory } from '$lib/utils/windowedHistory';
	import Loader from '$lib/components/common/Loader.svelte';
	import Messages from '$lib/components/chat/Messages.svelte';
	import EchoMarkdown from '$lib/components/chat/Messages/Markdown/EchoMarkdown.svelte';
	import FullHeightIframe from '$lib/components/common/FullHeightIframe.svelte';
	import MCPApp from '$lib/components/chat/Messages/MCPApp.svelte';
	import FileItemModal from '$lib/components/chat/Files/FileItemModal.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let loading = $state(true);
	let cloning = $state(false);
	let errorMsg = $state('');
	let sharedId = $state('');
	let targetChatId = $state('');
	let title = $state('');
	let updatedAt = $state<number | null>(null);
	let history = $state<ChatHistory>({ messages: {}, currentId: null });
	let autoScroll = $state(false);

	const shareIdParam = $derived($page.params.id ?? '');
	const token = () => (typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '');

	async function loadShared(sid: string) {
		if (!sid) {
			loading = false;
			errorMsg = $i18n.t('echo.share.not_found', { defaultValue: 'Shared chat not found' });
			return;
		}
		loading = true;
		errorMsg = '';
		try {
			const res = (await getChatByShareId(token(), sid)) as Record<string, any>;
			const inner = (res?.chat ?? {}) as Record<string, any>;
			const cid = typeof res?.chat_id === 'string' && res.chat_id ? res.chat_id : String(res?.id ?? '');
			if (inner.share_mode === 'continue' && cid && cid !== sid) {
				await goto(`/c/${encodeURIComponent(cid)}`, { replaceState: true });
				return;
			}
			sharedId = String(res?.id ?? sid);
			targetChatId = cid;
			title = String(res?.title ?? inner?.title ?? 'Shared Chat');
			updatedAt = typeof res?.updated_at === 'number' ? res.updated_at : null;
			const rawHistory = (inner?.history ?? {}) as ChatHistory;
			history = {
				messages: rawHistory.messages ?? {},
				currentId: rawHistory.currentId ?? null
			};
		} catch (err: any) {
			errorMsg = err?.message ?? $i18n.t('echo.share.not_found', { defaultValue: 'Shared chat not found' });
		} finally {
			loading = false;
		}
	}

	async function handleClone() {
		const idToClone = targetChatId || sharedId;
		if (!idToClone || cloning) return;
		cloning = true;
		try {
			const cloned = (await cloneSharedChatById(token(), idToClone, title || undefined)) as Record<string, any>;
			if (cloned?.id) {
				await goto(`/c/${encodeURIComponent(String(cloned.id))}`);
			}
		} catch (err: any) {
			toast.error(err?.message ?? $i18n.t('echo.share.clone_error', { defaultValue: 'Unable to clone chat' }));
		} finally {
			cloning = false;
		}
	}

	function goBack() {
		if (typeof window !== 'undefined' && window.history.length > 1) {
			window.history.back();
		} else {
			void goto('/');
		}
	}

	onMount(() => {
		registerEchoHostComponents({
			Markdown: EchoMarkdown as unknown as EchoHostComponent,
			Messages: Messages as unknown as EchoHostComponent
		});
		void loadShared(shareIdParam);
	});
</script>

<div class="flex h-dvh w-full flex-col bg-white text-gray-900 dark:bg-gray-900 dark:text-gray-100">
	<header class="sticky top-0 z-20 flex items-center justify-between gap-3 border-b border-gray-200 bg-white/90 px-4 py-2.5 backdrop-blur dark:border-gray-800 dark:bg-gray-900/90">
		<div class="flex min-w-0 items-center gap-2.5">
			<button
				type="button"
				onclick={goBack}
				class="rounded-lg p-1.5 text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800"
				aria-label={$i18n.t('echo.share.back', { defaultValue: 'Back' })}
			>
				<Icon name="chevron-right" className="size-4 rotate-180" />
			</button>
			<div class="min-w-0">
				<h1 class="truncate text-sm font-semibold">{title || $i18n.t('echo.share.title', { defaultValue: 'Shared Chat' })}</h1>
				{#if updatedAt}
					<p class="text-[0.7rem] text-gray-500">{dayjs.unix(updatedAt).format('LLL')}</p>
				{/if}
			</div>
		</div>
		{#if !loading && !errorMsg && $user}
			<button
				type="button"
				disabled={cloning}
				onclick={() => void handleClone()}
				class="shrink-0 rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-gray-800 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-200"
			>
				{$i18n.t('echo.share.clone', { defaultValue: 'Clone Chat' })}
			</button>
		{/if}
	</header>

	<main class="min-h-0 flex-1 overflow-y-auto">
		{#if loading}
			<div class="flex h-full items-center justify-center">
				<Loader size="md" />
			</div>
		{:else if errorMsg}
			<div class="flex h-full flex-col items-center justify-center gap-2 p-6 text-center text-sm text-gray-500">
				<p>{errorMsg}</p>
			</div>
		{:else}
			<Messages
				chatId={targetChatId || sharedId}
				user={$user}
				{history}
				bind:autoScroll
				readOnly={true}
				allowDelete={false}
				forkHandler={handleClone}
				iframeComponent={FullHeightIframe as unknown as EchoHostComponent}
				mcpAppComponent={MCPApp as unknown as EchoHostComponent}
				fileModalComponent={FileItemModal as unknown as EchoHostComponent}
			/>
		{/if}
	</main>
</div>
