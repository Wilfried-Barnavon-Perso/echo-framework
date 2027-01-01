<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy, onMount, type Snippet } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { updateChatById } from '$lib/apis/chats';
	import { chatId, showSidebar, showTabs, temporaryChatEnabled } from '$lib/stores';
	import { echoOpenSecondaryTabsCount, subscribeEchoWmEvents } from '$lib/stores/echo';
	import ChatParticipants, {
		type ParticipantItem
	} from '$lib/components/common/ChatParticipants.svelte';
	import InboxButton from '$lib/components/layout/Inbox/InboxButton.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';
	import Menu from './Menu.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		title = $bindable(''),
		onTitleSaved,
		onShare,
		onDelete,
		onArchive,
		onClone,
		indicatorsSlot
	}: {
		title?: string;
		onTitleSaved?: (next: string) => void;
		onShare?: () => void;
		onDelete?: () => void;
		onArchive?: () => void;
		onClone?: () => void;
		indicatorsSlot?: Snippet;
	} = $props();

	let editingTitle = $state(false);
	let draftTitle = $state('');
	let participants = $state<ParticipantItem[]>([]);
	let unsubWm: (() => void) | null = null;

	const startEdit = () => {
		if (!$chatId) return;
		draftTitle = title;
		editingTitle = true;
	};

	const commitTitle = async () => {
		const trimmed = draftTitle.trim();
		editingTitle = false;
		if (!trimmed || trimmed === title || !$chatId) return;
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		await updateChatById(token, $chatId, { title: trimmed });
		title = trimmed;
		onTitleSaved?.(trimmed);
	};

	onMount(() => {
		unsubWm = subscribeEchoWmEvents((frame) => {
			if (frame.type !== 'echo_chat_presence') return;
			if (typeof frame.chat_id === 'string' && $chatId && frame.chat_id !== $chatId) return;
			const raw = frame.participants;
			if (Array.isArray(raw)) {
				participants = raw
					.filter((item): item is Record<string, unknown> => Boolean(item && typeof item === 'object'))
					.map((item) => ({
						id: String(item.user_id ?? item.id ?? ''),
						name: typeof item.name === 'string' ? item.name : undefined,
						avatar: typeof item.avatar === 'string' ? item.avatar : undefined,
						typing: Boolean(item.typing)
					}))
					.filter((p) => p.id);
			}
		});
	});

	onDestroy(() => {
		unsubWm?.();
	});
</script>

<header class="flex h-12 shrink-0 items-center justify-between gap-2 border-b border-gray-200 bg-white/90 px-3 backdrop-blur dark:border-gray-800 dark:bg-gray-950/90">
	<div class="flex min-w-0 flex-1 items-center gap-2">
		<button
			id="sidebar-toggle-button"
			type="button"
			aria-label={$i18n.t('echo.shell.sidebar.toggle')}
			onclick={() => showSidebar.update((v) => !v)}
			class="rounded-lg p-1.5 text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-white"
		>
			<Icon name="menu" className="size-4" />
		</button>

		{#if editingTitle}
			<form
				class="min-w-0 flex-1"
				onsubmit={(e) => {
					e.preventDefault();
					void commitTitle();
				}}
			>
				<input
		id="echo-lib-components-layout-navbar-navbar-1"
		name="echo-lib-components-layout-navbar-navbar-1"
					type="text"
					bind:value={draftTitle}
					onblur={() => void commitTitle()}
					onkeydown={(e) => {
						if (e.key === 'Escape') editingTitle = false;
					}}
					class="w-full max-w-md rounded-md border border-gray-300 bg-white px-2 py-1 text-sm font-medium outline-none dark:border-gray-700 dark:bg-gray-900"
				/>
			</form>
		{:else}
			<button
				type="button"
				onclick={startEdit}
				class="truncate text-left text-sm font-semibold text-gray-900 hover:underline dark:text-gray-100"
			>
				{title || $i18n.t('echo.shell.navbar.new_chat')}
			</button>
		{/if}
	</div>

	<div class="flex shrink-0 items-center gap-1.5">
		{#if indicatorsSlot}{@render indicatorsSlot()}{/if}

		<ChatParticipants {participants} label={$i18n.t('echo.shell.navbar.participants')} />

		<button
			type="button"
			aria-pressed={$temporaryChatEnabled}
			title={$i18n.t('echo.shell.navbar.temporary_chat')}
			onclick={() => temporaryChatEnabled.update((v) => !v)}
			class="rounded-lg px-2 py-1 text-xs font-medium transition {$temporaryChatEnabled
				? 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
				: 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800'}"
		>
			{$i18n.t('echo.shell.navbar.temporary_short')}
		</button>

		<InboxButton />

		<button
			type="button"
			aria-label={$i18n.t('echo.shell.navbar.toggle_tabs')}
			onclick={() => showTabs.update((v) => !v)}
			class="relative rounded-lg p-1.5 text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-white"
		>
			<Icon name="panel-right" className="size-4" />
			{#if $echoOpenSecondaryTabsCount > 0}
				<span
					class="pointer-events-none absolute -right-0.5 -top-0.5 inline-flex min-w-4 items-center justify-center rounded-full bg-sky-500 px-1 text-[0.6rem] font-semibold leading-none tabular-nums text-white"
				>
					{$echoOpenSecondaryTabsCount}
				</span>
			{/if}
		</button>

		<Menu chatId={$chatId} {title} {onShare} {onDelete} {onArchive} {onClone} />
	</div>
</header>
