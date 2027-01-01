<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import type { ChatListItem } from '$lib/types';
	import { updateChatById } from '$lib/apis/chats';
	import ChatMenu from './ChatMenu.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		chat,
		active = false,
		selected = false,
		running = false,
		unread = false,
		onSelect,
		onDelete,
		onArchive,
		onClone,
		onShare,
		onMarkUnread,
		onPinChange,
		onRenamed
	}: {
		chat: ChatListItem;
		active?: boolean;
		selected?: boolean;
		running?: boolean;
		unread?: boolean;
		onSelect?: (event: MouseEvent) => void;
		onDelete?: () => void;
		onArchive?: () => void;
		onClone?: () => void;
		onShare?: () => void;
		onMarkUnread?: () => void;
		onPinChange?: (nextPinned: boolean) => void;
		onRenamed?: (nextTitle: string) => void;
	} = $props();

	let editing = $state(false);
	let draftTitle = $state('');

	const startRename = () => {
		draftTitle = chat.title ?? '';
		editing = true;
	};

	const commitRename = async () => {
		const trimmed = draftTitle.trim();
		editing = false;
		if (!trimmed || trimmed === chat.title) return;
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		await updateChatById(token, chat.id, { title: trimmed });
		onRenamed?.(trimmed);
	};
</script>

<div
	class="group relative flex items-center gap-1 rounded-lg px-2 py-1.5 text-xs transition {active
		? 'bg-gray-200/80 font-medium text-gray-900 dark:bg-gray-800 dark:text-white'
		: selected
			? 'bg-sky-500/15 text-gray-900 dark:text-gray-100'
			: 'text-gray-700 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800/70'}"
>
	{#if editing}
		<form
			class="min-w-0 flex-1"
			onsubmit={(e) => {
				e.preventDefault();
				void commitRename();
			}}
		>
			<input
		id="echo-lib-components-layout-sidebar-chatitem-1"
		name="echo-lib-components-layout-sidebar-chatitem-1"
				type="text"
				bind:value={draftTitle}
				onblur={() => void commitRename()}
				onkeydown={(e) => {
					if (e.key === 'Escape') editing = false;
				}}
				class="w-full rounded border border-gray-300 bg-white px-1.5 py-0.5 text-xs outline-none dark:border-gray-600 dark:bg-gray-900"
			/>
		</form>
	{:else}
		<a
			href={`/c/${encodeURIComponent(chat.id)}`}
			onclick={(e) => onSelect?.(e)}
			class="flex min-w-0 flex-1 items-center gap-1.5 truncate"
		>
			{#if running}
				<span class="size-1.5 shrink-0 animate-pulse rounded-full bg-emerald-500"></span>
			{:else if unread}
				<span class="size-1.5 shrink-0 rounded-full bg-sky-500"></span>
			{/if}
			<span class="truncate">{chat.title || $i18n.t('echo.shell.sidebar.untitled_chat')}</span>
		</a>
		<div class="shrink-0 opacity-0 transition group-hover:opacity-100 focus-within:opacity-100">
			<ChatMenu
				chatId={chat.id}
				title={chat.title ?? ''}
				pinned={Boolean(chat.pinned)}
				archived={Boolean(chat.archived)}
				onRename={startRename}
				{onDelete}
				{onArchive}
				{onClone}
				{onShare}
				{onMarkUnread}
				{onPinChange}
			/>
		</div>
	{/if}
</div>
