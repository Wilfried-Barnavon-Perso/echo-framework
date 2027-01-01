<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import {
		getFolderById,
		updateFolderAccessById,
		type FolderAccessGrant,
		type FolderDetail
	} from '$lib/apis/folders';
	import { searchUsers } from '$lib/apis/users';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false),
		folder,
		onSaved
	}: {
		show?: boolean;
		folder: FolderDetail | null;
		onSaved?: () => void;
	} = $props();

	let grants = $state<FolderAccessGrant[]>([]);
	let publicRead = $state(false);
	let query = $state('');
	let userResults = $state<Array<{ id: string; name?: string; email?: string }>>([]);
	let saving = $state(false);
	let errorMsg = $state('');

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	$effect(() => {
		if (show && folder) {
			errorMsg = '';
			query = '';
			userResults = [];
			void getFolderById(getToken(), folder.id)
				.then((detail) => {
					const list = (detail.access_grants ?? []).filter((g) => g.principal_type === 'user');
					publicRead = list.some((g) => g.principal_id === '*');
					grants = list.filter((g) => g.principal_id !== '*');
				})
				.catch((err) => {
					errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.errors.generic');
				});
		}
	});

	const handleSearch = async () => {
		const q = query.trim();
		if (!q) {
			userResults = [];
			return;
		}
		try {
			userResults = await searchUsers(getToken(), q);
		} catch {
			userResults = [];
		}
	};

	const addGrant = (userId: string) => {
		if (grants.some((g) => g.principal_id === userId)) return;
		grants = [...grants, { principal_type: 'user', principal_id: userId, permission: 'read' }];
		query = '';
		userResults = [];
	};

	const removeGrant = (userId: string) => {
		grants = grants.filter((g) => g.principal_id !== userId);
	};

	const save = async () => {
		if (!folder) return;
		saving = true;
		errorMsg = '';
		try {
			const payload: FolderAccessGrant[] = publicRead
				? [
						...grants,
						{ principal_type: 'user', principal_id: '*', permission: 'read' }
					]
				: grants;
			await updateFolderAccessById(getToken(), folder.id, payload);
			show = false;
			onSaved?.();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.errors.generic');
		} finally {
			saving = false;
		}
	};
</script>

{#if show && folder}
	<div class="fixed inset-0 z-[150] flex items-center justify-center bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			class="w-full max-w-md rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.shell.folders.share_title')}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.shell.common.dismiss')}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			<label class="mb-3 flex items-center gap-2 text-xs text-gray-800 dark:text-gray-200">
				<input
		id="echo-lib-components-layout-sidebar-foldersharemodal-1"
		name="echo-lib-components-layout-sidebar-foldersharemodal-1" type="checkbox" bind:checked={publicRead} class="size-4 accent-gray-900 dark:accent-white" />
				<span>{$i18n.t('echo.shell.folders.share_everyone')}</span>
			</label>

			<div class="mb-3 flex gap-1">
				<input
		id="echo-lib-components-layout-sidebar-foldersharemodal-2"
		name="echo-lib-components-layout-sidebar-foldersharemodal-2"
					type="search"
					bind:value={query}
					oninput={() => void handleSearch()}
					placeholder={$i18n.t('echo.shell.folders.share_search_users')}
					class="min-w-0 flex-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
				/>
			</div>

			{#if userResults.length > 0}
				<div class="mb-3 max-h-36 overflow-y-auto rounded-lg border border-gray-200 p-1 dark:border-gray-700">
					{#each userResults as u (u.id)}
						<button
							type="button"
							onclick={() => addGrant(u.id)}
							class="flex w-full items-center justify-between rounded-md px-2 py-1 text-left text-xs hover:bg-gray-100 dark:hover:bg-gray-800"
						>
							<span class="truncate">{u.name || u.email || u.id}</span>
							<Icon name="plus" className="size-3.5 text-gray-400" />
						</button>
					{/each}
				</div>
			{/if}

			{#if grants.length > 0}
				<ul class="mb-3 flex flex-col gap-1">
					{#each grants as grant (grant.principal_id)}
						<li class="flex items-center justify-between rounded-lg bg-gray-50 px-2.5 py-1.5 text-xs dark:bg-gray-800">
							<span class="truncate font-mono">{grant.principal_id}</span>
							<button
								type="button"
								aria-label={$i18n.t('echo.shell.folders.share_remove')}
								onclick={() => removeGrant(grant.principal_id)}
								class="rounded p-0.5 text-gray-500 hover:text-red-600"
							>
								<Icon name="x" className="size-3.5" />
							</button>
						</li>
					{/each}
				</ul>
			{/if}

			{#if errorMsg}
				<p class="mb-2 text-xs text-red-600 dark:text-red-400">{errorMsg}</p>
			{/if}

			<div class="flex justify-end gap-2">
				<button
					type="button"
					onclick={() => (show = false)}
					class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-medium hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.shell.common.cancel')}
				</button>
				<button
					type="button"
					disabled={saving}
					onclick={() => void save()}
					class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-gray-800 disabled:opacity-50 dark:bg-white dark:text-gray-900"
				>
					{$i18n.t('echo.shell.folders.save')}
				</button>
			</div>
		</div>
	</div>
{/if}
