<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { FolderDetail } from '$lib/apis/folders';
	import { getSharedFolderChats } from '$lib/apis/folders';
	import type { ChatListItem } from '$lib/types';
	import Folder from '$lib/components/common/Folder.svelte';
	import ChatItem from './ChatItem.svelte';

	let {
		folder,
		activeChatId = ''
	}: {
		folder: FolderDetail;
		activeChatId?: string;
	} = $props();

	let open = $state(false);
	let loaded = $state(false);
	let chats = $state<ChatListItem[]>([]);

	const handleToggle = async (next: boolean) => {
		if (!next || loaded) return;
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		try {
			chats = await getSharedFolderChats(token, folder.id);
		} catch {
			chats = [];
		} finally {
			loaded = true;
		}
	};
</script>

<Folder bind:open name={folder.name} onToggle={(next) => void handleToggle(next)}>
	{#each chats as item (item.id)}
		<ChatItem chat={item} active={item.id === activeChatId} />
	{/each}
</Folder>
