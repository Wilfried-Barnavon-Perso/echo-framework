<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import { getContext, onDestroy, onMount, type Snippet } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { chatId, config, mobile, showSidebar, user } from '$lib/stores';
	import {
		chatActiveStates,
		chats,
		pinnedChats,
		refreshChatList,
		setChatActive,
		setChatReadAt
	} from '$lib/stores/chatList';
	import { refreshFolders } from '$lib/stores/folders';
	import {
		echoChannelInvites,
		echoChannelsList,
		refreshEchoChannels,
		subscribeEchoWmEvents
	} from '$lib/stores/echo';
	import {
		cloneChatById,
		deleteChatById,
		markChatUnread,
		toggleChatArchiveById
	} from '$lib/apis/chats';
	import {
		clearSelection,
		createSelectionState,
		isSelected,
		selectRange,
		toggleSelection
	} from '$lib/utils/sidebarSelection';
	import Icon from '$lib/components/icons/Icon.svelte';
	import Drawer from '$lib/components/common/Drawer.svelte';
	import SearchInput from './SearchInput.svelte';
	import Section from './Section.svelte';
	import Folders from './Folders.svelte';
	import ChatItem from './ChatItem.svelte';
	import UserMenu from './UserMenu.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	const MIN_WIDTH = 220;
	const MAX_WIDTH = 440;
	const RAIL_WIDTH = 42;

	let {
		onNewChat,
		onOpenSearch,
		onOpenSettings,
		footerSlot
	}: {
		onNewChat?: () => void;
		onOpenSearch?: () => void;
		onOpenSettings?: () => void;
		footerSlot?: Snippet;
	} = $props();

	let width = $state(260);
	let resizing = $state(false);
	let filterQuery = $state('');
	let selection = $state(createSelectionState());
	let userMenuOpen = $state(false);
	let pinnedOpen = $state(true);
	let recentOpen = $state(true);
	let channelsOpen = $state(true);
	let unsubscribeWm: (() => void) | null = null;

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const filteredChats = $derived.by(() => {
		const list = ($chats ?? []).filter((c) => !c.archived && !c.folder_id && !c.pinned);
		const q = filterQuery.trim().toLowerCase();
		if (!q) return list;
		return list.filter((c) => (c.title ?? '').toLowerCase().includes(q));
	});

	const orderedIds = $derived(filteredChats.map((c) => c.id));

	const refreshAll = async () => {
		const token = getToken();
		await Promise.allSettled([
			refreshChatList(token, { refreshPinned: true }),
			refreshFolders(token),
			refreshEchoChannels(token)
		]);
	};

	const startResize = (e: PointerEvent) => {
		resizing = true;
		const startX = e.clientX;
		const startWidth = width;
		const onMove = (moveEvt: PointerEvent) => {
			width = Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, startWidth + (moveEvt.clientX - startX)));
		};
		const onUp = () => {
			resizing = false;
			window.removeEventListener('pointermove', onMove);
			window.removeEventListener('pointerup', onUp);
		};
		window.addEventListener('pointermove', onMove);
		window.addEventListener('pointerup', onUp);
	};

	const handleChatClick = (event: MouseEvent, id: string) => {
		if (event.shiftKey) {
			event.preventDefault();
			selection = selectRange(selection, orderedIds, id, event.ctrlKey || event.metaKey);
			return;
		}
		if (event.ctrlKey || event.metaKey) {
			event.preventDefault();
			selection = toggleSelection(selection, id);
			return;
		}
		selection = clearSelection();
		if ($mobile) showSidebar.set(false);
	};

	onMount(() => {
		void refreshAll();
		unsubscribeWm = subscribeEchoWmEvents((frame) => {
			if (frame.type === 'echo_chat_active' && typeof frame.chat_id === 'string') {
				setChatActive(frame.chat_id, Boolean(frame.active), Boolean(frame.pending_approval));
			} else if (frame.type === 'echo_turn_meta' && typeof frame.chat_id === 'string') {
				if (typeof frame.last_read_at === 'number') {
					setChatReadAt(frame.chat_id, frame.last_read_at);
				}
			} else if (frame.type === 'echo_channels_changed') {
				void refreshEchoChannels(getToken());
			}
		});
	});

	onDestroy(() => {
		unsubscribeWm?.();
	});
</script>

{#snippet sidebarContent()}
	<div class="flex h-full flex-col bg-gray-50/90 dark:bg-gray-900">
		<div class="flex items-center justify-between gap-2 px-2.5 py-2">
			<button
				type="button"
				onclick={() => (onNewChat ? onNewChat() : void goto('/'))}
				class="flex flex-1 items-center gap-1.5 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs font-medium text-gray-900 hover:bg-gray-100 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-100"
			>
				<Icon name="plus" className="size-3.5" />
				<span class="truncate">{$i18n.t('echo.shell.sidebar.new_chat')}</span>
			</button>
			<button
				type="button"
				aria-label={$i18n.t('echo.shell.sidebar.toggle')}
				onclick={() => showSidebar.set(false)}
				class="rounded-lg p-1.5 text-gray-500 hover:bg-gray-200/70 dark:hover:bg-gray-800"
			>
				<Icon name="menu" className="size-4" />
			</button>
		</div>

		<SearchInput bind:value={filterQuery} onOpenModal={onOpenSearch} />

		<nav class="flex flex-wrap gap-1 px-2 pb-1 text-[0.7rem]" aria-label="Workspace links">
			<a
				href="/workspace/skills"
				class="rounded-md px-2 py-1 text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.workspace.title', { defaultValue: 'Espace' })}
			</a>
			{#if $config?.features?.enable_automations && ($user?.role === 'admin' || $user?.permissions?.features?.automations)}
				<a
					href="/automations"
					class="rounded-md px-2 py-1 text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.automations.title', { defaultValue: 'Automations' })}
				</a>
			{/if}
			{#if ($config?.features?.enable_calendar ?? $config?.features?.enable_calendars) && ($user?.role === 'admin' || $user?.permissions?.features?.calendar)}
				<a
					href="/calendar"
					class="rounded-md px-2 py-1 text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.calendar.title', { defaultValue: 'Calendrier' })}
				</a>
			{/if}
		</nav>

		<div class="min-h-0 flex-1 overflow-y-auto py-1">
			{#if $echoChannelsList.length > 0 || $echoChannelInvites.length > 0}
				<Section
					title={$i18n.t('echo.shell.sidebar.channels')}
					bind:open={channelsOpen}
					count={$echoChannelInvites.length}
				>
					{#each $echoChannelInvites as invite (invite.channel_id)}
						<a
							href={`/channels/${encodeURIComponent(invite.channel_id)}`}
							class="flex items-center justify-between rounded-lg bg-amber-500/10 px-2 py-1 text-xs text-amber-800 dark:text-amber-200"
						>
							<span class="truncate">{invite.title}</span>
							<span class="text-[0.65rem] font-medium">{$i18n.t('echo.shell.sidebar.invite_badge')}</span>
						</a>
					{/each}
					{#each $echoChannelsList as channel (channel.channel_id)}
						<a
							href={`/channels/${encodeURIComponent(channel.channel_id)}`}
							class="flex items-center justify-between gap-2 rounded-lg px-2 py-1 text-xs text-gray-700 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800/70"
						>
							<span class="truncate"># {channel.title}</span>
							{#if channel.unread || channel.mention_unread}
								<span class="size-1.5 shrink-0 rounded-full {channel.mention_unread ? 'bg-amber-500' : 'bg-sky-500'}"></span>
							{/if}
						</a>
					{/each}
				</Section>
			{/if}

			{#if $pinnedChats.length > 0}
				<Section title={$i18n.t('echo.shell.sidebar.pinned')} bind:open={pinnedOpen}>
					{#each $pinnedChats as item (item.id)}
						<ChatItem
							chat={item}
							active={item.id === $chatId}
							running={Boolean($chatActiveStates[item.id])}
							onSelect={(e) => handleChatClick(e, item.id)}
							onPinChange={() => void refreshAll()}
							onDelete={() => void deleteChatById(getToken(), item.id).then(refreshAll)}
							onArchive={() => void toggleChatArchiveById(getToken(), item.id).then(refreshAll)}
							onClone={() => void cloneChatById(getToken(), item.id).then(refreshAll)}
							onMarkUnread={() => void markChatUnread(getToken(), item.id).then(refreshAll)}
							onRenamed={() => void refreshAll()}
						/>
					{/each}
				</Section>
			{/if}

			<Folders chats={$chats ?? []} activeChatId={$chatId} />

			<Section title={$i18n.t('echo.shell.sidebar.recent')} bind:open={recentOpen}>
				{#each filteredChats as item (item.id)}
					<ChatItem
						chat={item}
						active={item.id === $chatId}
						selected={isSelected(selection, item.id)}
						running={Boolean($chatActiveStates[item.id])}
						onSelect={(e) => handleChatClick(e, item.id)}
						onPinChange={() => void refreshAll()}
						onDelete={() => void deleteChatById(getToken(), item.id).then(refreshAll)}
						onArchive={() => void toggleChatArchiveById(getToken(), item.id).then(refreshAll)}
						onClone={() => void cloneChatById(getToken(), item.id).then(refreshAll)}
						onMarkUnread={() => void markChatUnread(getToken(), item.id).then(refreshAll)}
						onRenamed={() => void refreshAll()}
					/>
				{/each}
			</Section>
		</div>

		<div class="border-t border-gray-200 p-2 dark:border-gray-800">
			{#if footerSlot}{@render footerSlot()}{/if}
			<UserMenu bind:show={userMenuOpen} {onOpenSettings} />
		</div>
	</div>
{/snippet}

{#if $mobile}
	<Drawer
		show={$showSidebar}
		side="left"
		closeLabel={$i18n.t('echo.shell.common.dismiss')}
		onClose={() => showSidebar.set(false)}
	>
		{@render sidebarContent()}
	</Drawer>
{:else if $showSidebar}
	<aside
		style={`width:${width}px;`}
		class="relative flex h-dvh shrink-0 flex-col border-r border-gray-200 dark:border-gray-800 {resizing ? 'select-none' : ''}"
	>
		{@render sidebarContent()}
		<div
			id="sidebar-resizer"
			role="separator"
			aria-orientation="vertical"
			onpointerdown={startResize}
			class="absolute inset-y-0 right-0 z-10 w-1 cursor-col-resize hover:bg-sky-500/40"
		></div>
	</aside>
{:else}
	<aside
		style={`width:${RAIL_WIDTH}px;`}
		class="flex h-dvh shrink-0 flex-col items-center gap-2 border-r border-gray-200 bg-gray-50/90 py-2 dark:border-gray-800 dark:bg-gray-900"
	>
		<button
			type="button"
			aria-label={$i18n.t('echo.shell.sidebar.toggle')}
			onclick={() => showSidebar.set(true)}
			class="rounded-lg p-1.5 text-gray-600 hover:bg-gray-200/70 dark:text-gray-300 dark:hover:bg-gray-800"
		>
			<Icon name="menu" className="size-4" />
		</button>
		<button
			type="button"
			aria-label={$i18n.t('echo.shell.sidebar.new_chat')}
			onclick={() => (onNewChat ? onNewChat() : void goto('/'))}
			class="rounded-lg p-1.5 text-gray-600 hover:bg-gray-200/70 dark:text-gray-300 dark:hover:bg-gray-800"
		>
			<Icon name="plus" className="size-4" />
		</button>
		<button
			type="button"
			aria-label={$i18n.t('echo.shell.sidebar.search_placeholder')}
			onclick={() => onOpenSearch?.()}
			class="rounded-lg p-1.5 text-gray-600 hover:bg-gray-200/70 dark:text-gray-300 dark:hover:bg-gray-800"
		>
			<Icon name="search" className="size-4" />
		</button>
	</aside>
{/if}
