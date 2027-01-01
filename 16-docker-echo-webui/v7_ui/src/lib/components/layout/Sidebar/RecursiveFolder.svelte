<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import {
		deleteFolderById,
		markFolderRead,
		updateFolderIsExpandedById,
		type FolderDetail
	} from '$lib/apis/folders';
	import type { ChatListItem } from '$lib/types';
	import { setFolderExpandedLocal } from '$lib/stores/folders';
	import Folder from '$lib/components/common/Folder.svelte';
	import FolderMenu from './FolderMenu.svelte';
	import ChatItem from './ChatItem.svelte';
	import Self from './RecursiveFolder.svelte';

	let {
		folder,
		allFolders = [],
		chatsByFolder = {},
		activeChatId = '',
		onEdit,
		onShare,
		onCreateSubfolder,
		onRefresh
	}: {
		folder: FolderDetail;
		allFolders?: FolderDetail[];
		chatsByFolder?: Record<string, ChatListItem[]>;
		activeChatId?: string;
		onEdit?: (folder: FolderDetail) => void;
		onShare?: (folder: FolderDetail) => void;
		onCreateSubfolder?: (parentId: string) => void;
		onRefresh?: () => void;
	} = $props();

	let open = $state(false);
	$effect(() => {
		open = Boolean(folder.is_expanded);
	});

	const childrenFolders = $derived(allFolders.filter((f) => f.parent_id === folder.id));
	const folderChats = $derived(chatsByFolder[folder.id] ?? []);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const handleToggle = async (next: boolean) => {
		setFolderExpandedLocal(folder.id, next);
		try {
			await updateFolderIsExpandedById(getToken(), folder.id, next);
		} catch {
			// Best-effort persistence.
		}
	};

	const handleMarkRead = async () => {
		await markFolderRead(getToken(), folder.id);
		onRefresh?.();
	};

	const handleDelete = async () => {
		await deleteFolderById(getToken(), folder.id, false);
		onRefresh?.();
	};
</script>

<Folder bind:open name={folder.name} onToggle={(next) => void handleToggle(next)}>
	{#snippet actions()}
		<FolderMenu
			onEdit={onEdit ? () => onEdit(folder) : undefined}
			onShare={onShare ? () => onShare(folder) : undefined}
			onCreateSubfolder={onCreateSubfolder ? () => onCreateSubfolder(folder.id) : undefined}
			onMarkRead={() => void handleMarkRead()}
			onDelete={() => void handleDelete()}
		/>
	{/snippet}

	{#each childrenFolders as child (child.id)}
		<Self
			folder={child}
			{allFolders}
			{chatsByFolder}
			{activeChatId}
			{onEdit}
			{onShare}
			{onCreateSubfolder}
			{onRefresh}
		/>
	{/each}

	{#each folderChats as item (item.id)}
		<ChatItem chat={item} active={item.id === activeChatId} />
	{/each}
</Folder>
