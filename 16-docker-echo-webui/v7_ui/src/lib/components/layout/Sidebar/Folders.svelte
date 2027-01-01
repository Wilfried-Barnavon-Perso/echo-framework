<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import type { FolderDetail } from '$lib/apis/folders';
	import type { ChatListItem } from '$lib/types';
	import { folders, sharedFolders, refreshFolders } from '$lib/stores/folders';
	import Icon from '$lib/components/icons/Icon.svelte';
	import Section from './Section.svelte';
	import RecursiveFolder from './RecursiveFolder.svelte';
	import SharedFolderItem from './SharedFolderItem.svelte';
	import FolderModal from './FolderModal.svelte';
	import FolderShareModal from './FolderShareModal.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		chats = [],
		activeChatId = ''
	}: {
		chats?: ChatListItem[];
		activeChatId?: string;
	} = $props();

	let open = $state(true);
	let modalOpen = $state(false);
	let shareOpen = $state(false);
	let editingFolder = $state<FolderDetail | null>(null);
	let sharingFolder = $state<FolderDetail | null>(null);
	let parentForNew = $state<string | null>(null);

	const rootFolders = $derived($folders.filter((f) => !f.parent_id));

	const chatsByFolder = $derived.by(() => {
		const map: Record<string, ChatListItem[]> = {};
		for (const c of chats) {
			if (!c.folder_id) continue;
			(map[c.folder_id] ??= []).push(c);
		}
		return map;
	});

	const reload = () => {
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		void refreshFolders(token);
	};
</script>

<Section title={$i18n.t('echo.shell.sidebar.folders')} bind:open>
	{#snippet actions()}
		<button
			type="button"
			aria-label={$i18n.t('echo.shell.folders.create_title')}
			onclick={() => {
				editingFolder = null;
				parentForNew = null;
				modalOpen = true;
			}}
			class="rounded p-0.5 text-gray-500 hover:bg-gray-200/70 hover:text-gray-900 dark:hover:bg-gray-700 dark:hover:text-gray-100"
		>
			<Icon name="plus" className="size-3.5" />
		</button>
	{/snippet}

	{#each rootFolders as folder (folder.id)}
		<RecursiveFolder
			{folder}
			allFolders={$folders}
			{chatsByFolder}
			{activeChatId}
			onEdit={(f) => {
				editingFolder = f;
				parentForNew = null;
				modalOpen = true;
			}}
			onShare={(f) => {
				sharingFolder = f;
				shareOpen = true;
			}}
			onCreateSubfolder={(pid) => {
				editingFolder = null;
				parentForNew = pid;
				modalOpen = true;
			}}
			onRefresh={reload}
		/>
	{/each}

	{#if $sharedFolders.length > 0}
		<div class="mt-1 border-t border-gray-200/70 pt-1 dark:border-gray-800">
			{#each $sharedFolders as folder (folder.id)}
				<SharedFolderItem {folder} {activeChatId} />
			{/each}
		</div>
	{/if}
</Section>

<FolderModal
	bind:show={modalOpen}
	folder={editingFolder}
	parentId={parentForNew}
	onSaved={reload}
/>
<FolderShareModal bind:show={shareOpen} folder={sharingFolder} onSaved={reload} />
