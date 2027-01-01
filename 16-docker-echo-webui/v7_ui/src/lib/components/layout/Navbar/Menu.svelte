<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { getChatById } from '$lib/apis/chats';
	import { createMessagesList, type MessageNodeLike } from '$lib/utils';
	import {
		formatMessagesAsText,
		type ExportableMessage
	} from '$lib/utils/echo/chatExportText';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		chatId = '',
		title = '',
		onShare,
		onDelete,
		onArchive,
		onClone
	}: {
		chatId?: string;
		title?: string;
		onShare?: () => void;
		onDelete?: () => void;
		onArchive?: () => void;
		onClone?: () => void;
	} = $props();

	let open = $state(false);
	let rootEl = $state<HTMLDivElement | null>(null);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const exportTxt = async () => {
		open = false;
		if (!chatId) return;
		const raw = await getChatById(getToken(), chatId);
		const chatObj = (raw.chat ?? {}) as {
			history?: { messages?: Record<string, MessageNodeLike>; currentId?: string | null };
			messages?: ExportableMessage[];
		};
		const fromHistory = chatObj.history?.messages
			? createMessagesList(chatObj.history, chatObj.history.currentId)
			: [];
		const messages = (
			fromHistory.length > 0 ? fromHistory : (chatObj.messages ?? [])
		) as ExportableMessage[];
		const content = formatMessagesAsText(messages);
		const blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = `${title || chatId}.txt`;
		document.body.appendChild(a);
		a.click();
		a.remove();
		URL.revokeObjectURL(url);
	};
</script>

<svelte:window
	onkeydown={(e) => {
		if (e.key === 'Escape' && open) {
			open = false;
		}
	}}
	onclick={(e) => {
		if (open && rootEl && !rootEl.contains(e.target as Node)) {
			open = false;
		}
	}}
/>

<div class="relative" bind:this={rootEl}>
	<button
		type="button"
		aria-label={$i18n.t('echo.shell.navbar.menu')}
		aria-haspopup="menu"
		aria-expanded={open}
		onclick={() => (open = !open)}
		class="rounded-lg p-1.5 text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-white"
	>
		<Icon name="ellipsis" className="size-4" />
	</button>

	{#if open}
		<div
			role="menu"
			class="absolute right-0 top-full z-50 mt-1 min-w-44 rounded-xl border border-gray-200 bg-white p-1 text-xs shadow-xl dark:border-gray-700 dark:bg-gray-900"
		>
			{#if onShare}
				<button type="button" role="menuitem" onclick={() => { open = false; onShare(); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="share" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.share')}</span>
				</button>
			{/if}
			{#if onClone}
				<button type="button" role="menuitem" onclick={() => { open = false; onClone(); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="clone" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.clone')}</span>
				</button>
			{/if}
			{#if chatId}
				<button type="button" role="menuitem" onclick={() => void exportTxt()} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="download" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.export_txt')}</span>
				</button>
			{/if}
			{#if onArchive}
				<button type="button" role="menuitem" onclick={() => { open = false; onArchive(); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="archive" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.archive')}</span>
				</button>
			{/if}
			{#if onDelete}
				<hr class="my-1 border-gray-200 dark:border-gray-800" />
				<button type="button" role="menuitem" onclick={() => { open = false; onDelete(); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40">
					<Icon name="trash" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.delete')}</span>
				</button>
			{/if}
		</div>
	{/if}
</div>
