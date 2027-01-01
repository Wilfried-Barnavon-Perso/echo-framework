<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { chatId } from '$lib/stores';
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import Chat from '$lib/components/chat/Chat.svelte';
	import FullHeightIframe from '$lib/components/common/FullHeightIframe.svelte';
	import MCPApp from '$lib/components/chat/Messages/MCPApp.svelte';
	import FileItemModal from '$lib/components/chat/Files/FileItemModal.svelte';

	$effect(() => {
		chatId.set($page.params.id ?? '');
	});
</script>

<Chat
	chatIdProp={$page.params.id ?? ''}
	iframeComponent={FullHeightIframe as unknown as EchoHostComponent}
	mcpAppComponent={MCPApp as unknown as EchoHostComponent}
	fileModalComponent={FileItemModal as unknown as EchoHostComponent}
	onChatCreated={(newChatId) => {
		if (newChatId) void goto(`/c/${encodeURIComponent(newChatId)}`);
	}}
/>
