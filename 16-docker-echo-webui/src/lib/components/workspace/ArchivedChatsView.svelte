<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import {
		deleteChatById,
		getAllChats,
		getArchivedChatList,
		toggleChatArchiveById,
		unarchiveAllChats
	} from '$lib/apis/chats';
	import { workspaceCounts } from '$lib/stores';
	import type { ChatListItem } from '$lib/types';
	import { copyToClipboard } from '$lib/utils';
	import ConfirmDialog from '$lib/components/chat/ConfirmDialog.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let chats = $state<ChatListItem[]>([]);
	let loading = $state(true);
	let query = $state('');
	let debouncedQuery = $state('');
	let sortKey = $state<'updated_at' | 'title'>('updated_at');
	let sortDir = $state<'desc' | 'asc'>('desc');
	let timer: ReturnType<typeof setTimeout> | null = null;
	let showUnarchiveAllConfirm = $state(false);
	let deleteTarget = $state<ChatListItem | null>(null);
	let showDeleteConfirm = $state(false);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const loadArchived = async () => {
		loading = true;
		try {
			const res = await getArchivedChatList(getToken(), 1);
			chats = Array.isArray(res) ? res : [];
			workspaceCounts.update((c) => ({ ...c, archived: chats.length }));
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		} finally {
			loading = false;
		}
	};

	const scheduleFilter = () => {
		if (timer) clearTimeout(timer);
		timer = setTimeout(() => {
			debouncedQuery = query.trim().toLowerCase();
		}, 300);
	};

	const visibleChats = $derived.by(() => {
		const filtered = debouncedQuery
			? chats.filter(
					(c) =>
						(c.title ?? '').toLowerCase().includes(debouncedQuery) ||
						c.id.toLowerCase().includes(debouncedQuery)
				)
			: chats;
		const copy = [...filtered];
		copy.sort((a, b) => {
			if (sortKey === 'title') {
				const cmp = (a.title ?? '').localeCompare(b.title ?? '');
				return sortDir === 'asc' ? cmp : -cmp;
			}
			const cmp = (Number(a.updated_at ?? 0) || 0) - (Number(b.updated_at ?? 0) || 0);
			return sortDir === 'asc' ? cmp : -cmp;
		});
		return copy;
	});

	const handleCopyId = async (id: string) => {
		const ok = await copyToClipboard(id);
		if (ok) toast.success($i18n.t('echo.shell.common.copied', { defaultValue: 'Copied' }));
	};

	const handleUnarchive = async (chat: ChatListItem) => {
		try {
			await toggleChatArchiveById(getToken(), chat.id);
			chats = chats.filter((c) => c.id !== chat.id);
			workspaceCounts.update((c) => ({ ...c, archived: chats.length }));
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const handleUnarchiveAll = async () => {
		try {
			await unarchiveAllChats(getToken());
			chats = [];
			workspaceCounts.update((c) => ({ ...c, archived: 0 }));
			toast.success($i18n.t('echo.archived.unarchived_all', { defaultValue: 'All chats unarchived.' }));
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const confirmDelete = async () => {
		if (!deleteTarget) return;
		try {
			await deleteChatById(getToken(), deleteTarget.id);
			chats = chats.filter((c) => c.id !== deleteTarget?.id);
			workspaceCounts.update((c) => ({ ...c, archived: chats.length }));
			deleteTarget = null;
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const handleExportJson = async () => {
		try {
			const all = await getAllChats(getToken());
			const archivedIds = new Set(chats.map((c) => c.id));
			const subset = all.filter((c) => typeof c.id === 'string' && archivedIds.has(c.id));
			const blob = new Blob([JSON.stringify(subset, null, 2)], { type: 'application/json' });
			const url = URL.createObjectURL(blob);
			const a = document.createElement('a');
			a.href = url;
			a.download = 'archived-chats.json';
			a.click();
			URL.revokeObjectURL(url);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	onMount(() => {
		void loadArchived();
	});

	onDestroy(() => {
		if (timer) clearTimeout(timer);
	});
</script>

<div class="mx-auto flex w-full max-w-5xl flex-col gap-4">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<div class="flex flex-1 flex-wrap items-center gap-2">
			<input
				id="archived-search"
				name="archived_search"
				type="search"
				bind:value={query}
				oninput={scheduleFilter}
				placeholder={$i18n.t('echo.archived.search_placeholder', { defaultValue: 'Search archived chats...' })}
				class="w-full max-w-xs rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-900"
			/>
			<select
				id="archived-sort"
				name="archived_sort"
				bind:value={sortKey}
				class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-gray-700 dark:bg-gray-900"
			>
				<option value="updated_at">{$i18n.t('echo.archived.sort_date', { defaultValue: 'Date' })}</option>
				<option value="title">{$i18n.t('echo.archived.sort_title', { defaultValue: 'Title' })}</option>
			</select>
			<button
				type="button"
				onclick={() => (sortDir = sortDir === 'desc' ? 'asc' : 'desc')}
				class="rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{sortDir === 'desc' ? '↓' : '↑'}
			</button>
		</div>

		<div class="flex items-center gap-2">
			<button
				type="button"
				disabled={chats.length === 0}
				onclick={() => void handleExportJson()}
				class="inline-flex items-center gap-1 rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs hover:bg-gray-50 disabled:opacity-40 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				<Icon name="download" className="size-3.5" />
				<span>{$i18n.t('echo.shell.chat_menu.export_json', { defaultValue: 'Export JSON' })}</span>
			</button>
			<button
				type="button"
				disabled={chats.length === 0}
				onclick={() => (showUnarchiveAllConfirm = true)}
				class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-40 dark:bg-gray-100 dark:text-gray-900"
			>
				{$i18n.t('echo.archived.unarchive_all', { defaultValue: 'Unarchive all' })}
			</button>
		</div>
	</div>

	{#if loading}
		<p class="py-10 text-center text-xs text-gray-500">{$i18n.t('echo.common.loading')}</p>
	{:else if visibleChats.length === 0}
		<div class="rounded-2xl border border-dashed border-gray-300 py-12 text-center text-xs text-gray-500 dark:border-gray-700">
			{$i18n.t('echo.archived.empty', { defaultValue: 'No archived chats.' })}
		</div>
	{:else}
		<div class="overflow-hidden rounded-2xl border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-900">
			<ul class="divide-y divide-gray-100 dark:divide-gray-800">
				{#each visibleChats as chat (chat.id)}
					<li class="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-xs">
						<div class="min-w-0 flex-1">
							<a href="/c/{encodeURIComponent(chat.id)}" class="block truncate font-medium text-gray-900 hover:underline dark:text-gray-100">
								{chat.title || $i18n.t('echo.shell.sidebar.untitled_chat', { defaultValue: 'Untitled chat' })}
							</a>
							<div class="flex items-center gap-2 text-[11px] text-gray-500">
								<span class="font-mono">{chat.id.slice(0, 8)}</span>
								{#if chat.updated_at}
									<span>{new Date(chat.updated_at * 1000).toLocaleString()}</span>
								{/if}
							</div>
						</div>

						<div class="flex items-center gap-1">
							<button
								type="button"
								onclick={() => void handleCopyId(chat.id)}
								class="rounded-md border border-gray-200 px-2 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
							>
								{$i18n.t('echo.shell.chat_menu.copy_id', { defaultValue: 'Copy ID' })}
							</button>
							<button
								type="button"
								onclick={() => void handleUnarchive(chat)}
								class="rounded-md border border-gray-200 px-2 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
							>
								{$i18n.t('echo.shell.chat_menu.unarchive', { defaultValue: 'Unarchive' })}
							</button>
							<button
								type="button"
								aria-label={$i18n.t('echo.common.delete')}
								onclick={() => {
									deleteTarget = chat;
									showDeleteConfirm = true;
								}}
								class="rounded-md p-1.5 text-gray-500 hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/40 dark:hover:text-red-400"
							>
								<Icon name="trash" className="size-3.5" />
							</button>
						</div>
					</li>
				{/each}
			</ul>
		</div>
	{/if}
</div>

<ConfirmDialog
	bind:show={showUnarchiveAllConfirm}
	title={$i18n.t('echo.archived.unarchive_all', { defaultValue: 'Unarchive all' })}
	message={$i18n.t('echo.archived.unarchive_all_confirm', { defaultValue: 'Restore all archived chats to your history?' })}
	onConfirm={handleUnarchiveAll}
/>

<ConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('echo.shell.chat_menu.delete', { defaultValue: 'Delete' })}
	message={deleteTarget?.title || deleteTarget?.id || ''}
	confirmLabel={$i18n.t('echo.common.delete')}
	onConfirm={confirmDelete}
/>
