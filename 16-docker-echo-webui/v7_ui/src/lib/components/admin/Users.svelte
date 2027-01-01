<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { getAdminUsers, type AdminUsersPage } from '$lib/apis/admin';
	import UserList from './UserList.svelte';
	import UserChatsModal from './UserChatsModal.svelte';
	import UserPreviewModal from './UserPreviewModal.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let query = $state('');
	let page = $state(1);
	let orderBy = $state('name');
	let direction = $state('asc');
	let users = $state<AdminUsersPage['users']>([]);
	let total = $state(0);
	let loading = $state(false);
	let debounceTimer: ReturnType<typeof setTimeout> | null = null;

	let selectedChatsUser = $state<AdminUsersPage['users'][number] | null>(null);
	let selectedPreviewUser = $state<AdminUsersPage['users'][number] | null>(null);
	let showChats = $state(false);
	let showPreview = $state(false);

	async function loadUsers(targetPage = page, search = query) {
		loading = true;
		try {
			const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
			const res = await getAdminUsers(token, {
				query: search.trim() || undefined,
				orderBy,
				direction,
				page: targetPage
			});
			users = Array.isArray(res?.users) ? res.users : [];
			total = Number(res?.total ?? users.length);
		} catch {
			users = [];
			total = 0;
		} finally {
			loading = false;
		}
	}

	function handleSearchInput(nextValue: string) {
		query = nextValue;
		page = 1;
		if (debounceTimer) clearTimeout(debounceTimer);
		debounceTimer = setTimeout(() => {
			void loadUsers(1, nextValue);
		}, 250);
	}

	function handleSort(column: string) {
		if (orderBy === column) {
			direction = direction === 'asc' ? 'desc' : 'asc';
		} else {
			orderBy = column;
			direction = 'asc';
		}
		page = 1;
		void loadUsers(1, query);
	}

	$effect(() => {
		void loadUsers(1, '');
	});

	onDestroy(() => {
		if (debounceTimer) clearTimeout(debounceTimer);
	});
</script>

<div class="space-y-4">
	<div class="rounded-xl border border-sky-200 bg-sky-50/70 px-3.5 py-2.5 text-xs text-sky-900 dark:border-sky-900/60 dark:bg-sky-950/30 dark:text-sky-200">
		{$i18n.t('echo.admin.sso_enrollment_notice', {
			defaultValue: 'Comptes gérés en lecture seule via SSO souverain.'
		})}
	</div>

	<div class="flex flex-wrap items-center justify-between gap-2">
		<input
			id="admin-users-search"
			name="usersSearch"
			type="search"
			value={query}
			oninput={(e) => handleSearchInput((e.currentTarget as HTMLInputElement).value)}
			placeholder={$i18n.t('echo.admin.users_search_placeholder', { defaultValue: 'Rechercher un utilisateur…' })}
			class="w-full max-w-sm rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-800"
		/>
		<span class="text-xs text-gray-500 dark:text-gray-400">
			{total} {$i18n.t('echo.admin.users_count_label', { defaultValue: 'utilisateur(s)' })}
		</span>
	</div>

	{#if loading && users.length === 0}
		<p class="py-8 text-center text-xs text-gray-500">{$i18n.t('echo.shell.common.loading', { defaultValue: 'Chargement…' })}</p>
	{:else if users.length === 0}
		<p class="py-8 text-center text-xs text-gray-500">{$i18n.t('echo.admin.users_empty', { defaultValue: 'Aucun utilisateur trouvé.' })}</p>
	{:else}
		<UserList
			{users}
			{total}
			bind:page
			{orderBy}
			{direction}
			onSort={handleSort}
			onPageChange={(next) => void loadUsers(next, query)}
			onOpenChats={(u) => {
				selectedChatsUser = u;
				showChats = true;
			}}
			onOpenPreview={(u) => {
				selectedPreviewUser = u;
				showPreview = true;
			}}
		/>
	{/if}
</div>

<UserChatsModal
	bind:show={showChats}
	userId={selectedChatsUser?.id ?? ''}
	userName={selectedChatsUser?.name ?? ''}
/>

<UserPreviewModal
	bind:show={showPreview}
	userId={selectedPreviewUser?.id ?? ''}
	userName={selectedPreviewUser?.name ?? ''}
/>
