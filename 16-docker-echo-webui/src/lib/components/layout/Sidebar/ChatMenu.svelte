<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import {
		getChatById,
		resumeChatInNewSession,
		toggleChatPinById
	} from '$lib/apis/chats';
	import { createMessagesList, type MessageNodeLike } from '$lib/utils';
	import {
		formatMessagesAsText,
		type ExportableMessage
	} from '$lib/utils/echo/chatExportText';
	import { copyChatId, isPersistableChatId } from '$lib/utils/echo/chatId';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		chatId,
		title = '',
		pinned = false,
		archived = false,
		readonly = false,
		onRename,
		onDelete,
		onArchive,
		onClone,
		onShare,
		onMarkUnread,
		onPinChange
	}: {
		chatId: string;
		title?: string;
		pinned?: boolean;
		archived?: boolean;
		readonly?: boolean;
		onRename?: () => void;
		onDelete?: () => void;
		onArchive?: () => void;
		onClone?: () => void;
		onShare?: () => void;
		onMarkUnread?: () => void;
		onPinChange?: (nextPinned: boolean) => void;
	} = $props();

	let open = $state(false);
	let busy = $state(false);
	let rootEl = $state<HTMLDivElement | null>(null);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const triggerDownload = (filename: string, content: string, mime: string) => {
		const blob = new Blob([content], { type: mime });
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = filename;
		document.body.appendChild(a);
		a.click();
		a.remove();
		URL.revokeObjectURL(url);
	};

	const loadExportMessages = async (): Promise<{
		raw: Record<string, unknown>;
		messages: ExportableMessage[];
	}> => {
		const raw = await getChatById(getToken(), chatId);
		const chatObj = (raw.chat ?? {}) as {
			history?: { messages?: Record<string, MessageNodeLike>; currentId?: string | null };
			messages?: ExportableMessage[];
		};
		const fromHistory = chatObj.history?.messages
			? createMessagesList(chatObj.history, chatObj.history.currentId)
			: [];
		const messages = (
			fromHistory.length > 0 ? fromHistory : (chatObj.messages ?? [])
		) as ExportableMessage[];
		return { raw, messages };
	};

	const exportJson = async () => {
		open = false;
		const { raw } = await loadExportMessages();
		triggerDownload(`${title || chatId}.json`, JSON.stringify([raw], null, 2), 'application/json');
	};

	const exportTxt = async () => {
		open = false;
		const { messages } = await loadExportMessages();
		const text = formatMessagesAsText(messages);
		triggerDownload(`${title || chatId}.txt`, text, 'text/plain;charset=utf-8');
	};

	const exportPdf = async () => {
		open = false;
		const { messages } = await loadExportMessages();
		const text = formatMessagesAsText(messages);
		const { jsPDF } = await import('jspdf');
		const doc = new jsPDF({ unit: 'pt', format: 'a4' });
		const lines = doc.splitTextToSize(text || title || chatId, 520);
		doc.text(lines, 40, 48);
		doc.save(`${title || chatId}.pdf`);
	};

	const handleResume = async () => {
		open = false;
		busy = true;
		try {
			const res = await resumeChatInNewSession(getToken(), chatId);
			if (res?.new_chat_id) {
				await goto(`/c/${encodeURIComponent(res.new_chat_id)}`);
			}
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.shell.errors.generic'));
		} finally {
			busy = false;
		}
	};

	const handlePin = async () => {
		open = false;
		const updated = await toggleChatPinById(getToken(), chatId);
		onPinChange?.(Boolean(updated?.pinned));
	};
</script>

<svelte:window
	onkeydown={(e) => {
		if (e.key === 'Escape' && open) {
			open = false;
		}
	}}
	onclick={(e) => {
		if (open && rootEl && !rootEl.contains(e.target as Node)) {
			open = false;
		}
	}}
/>

<div class="relative" bind:this={rootEl}>
	<button
		type="button"
		disabled={busy}
		aria-label={$i18n.t('echo.shell.chat_menu.label')}
		aria-haspopup="menu"
		aria-expanded={open}
		onclick={(e) => {
			e.stopPropagation();
			open = !open;
		}}
		class="rounded p-1 text-gray-500 hover:bg-gray-200/70 hover:text-gray-900 dark:hover:bg-gray-700 dark:hover:text-gray-100"
	>
		<Icon name="ellipsis" className="size-3.5" />
	</button>

	{#if open}
		<div
			role="menu"
			class="absolute right-0 top-full z-50 mt-1 min-w-48 rounded-xl border border-gray-200 bg-white p-1 text-xs shadow-xl dark:border-gray-700 dark:bg-gray-900"
		>
			{#if !readonly}
				<button type="button" role="menuitem" onclick={() => void handlePin()} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="pin" className="size-3.5" />
					<span>{pinned ? $i18n.t('echo.shell.chat_menu.unpin') : $i18n.t('echo.shell.chat_menu.pin')}</span>
				</button>
				{#if onRename}
					<button type="button" role="menuitem" onclick={() => { open = false; onRename(); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
						<Icon name="edit" className="size-3.5" />
						<span>{$i18n.t('echo.shell.chat_menu.rename')}</span>
					</button>
				{/if}
			{/if}

			{#if isPersistableChatId(chatId)}
				<button type="button" role="menuitem" onclick={() => void handleResume()} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="arrow-right" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.resume')}</span>
				</button>
				<button type="button" role="menuitem" onclick={() => { open = false; void copyChatId(chatId, (k, o) => $i18n.t(k, o)); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="copy" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.copy_id')}</span>
				</button>
			{/if}

			{#if onClone}
				<button type="button" role="menuitem" onclick={() => { open = false; onClone(); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="clone" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.clone')}</span>
				</button>
			{/if}

			{#if onShare}
				<button type="button" role="menuitem" onclick={() => { open = false; onShare(); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="share" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.share')}</span>
				</button>
			{/if}

			{#if onMarkUnread}
				<button type="button" role="menuitem" onclick={() => { open = false; onMarkUnread(); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
					<Icon name="bell" className="size-3.5" />
					<span>{$i18n.t('echo.shell.chat_menu.mark_unread')}</span>
				</button>
			{/if}

			<hr class="my-1 border-gray-200 dark:border-gray-800" />
			<button type="button" role="menuitem" onclick={() => void exportJson()} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
				<Icon name="download" className="size-3.5" />
				<span>{$i18n.t('echo.shell.chat_menu.export_json')}</span>
			</button>
			<button type="button" role="menuitem" onclick={() => void exportTxt()} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
				<Icon name="download" className="size-3.5" />
				<span>{$i18n.t('echo.shell.chat_menu.export_txt')}</span>
			</button>
			<button type="button" role="menuitem" onclick={() => void exportPdf()} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
				<Icon name="download" className="size-3.5" />
				<span>{$i18n.t('echo.shell.chat_menu.export_pdf')}</span>
			</button>

			{#if !readonly}
				<hr class="my-1 border-gray-200 dark:border-gray-800" />
				{#if onArchive}
					<button type="button" role="menuitem" onclick={() => { open = false; onArchive(); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800">
						<Icon name="archive" className="size-3.5" />
						<span>{archived ? $i18n.t('echo.shell.chat_menu.unarchive') : $i18n.t('echo.shell.chat_menu.archive')}</span>
					</button>
				{/if}
				{#if onDelete}
					<button type="button" role="menuitem" onclick={() => { open = false; onDelete(); }} class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40">
						<Icon name="trash" className="size-3.5" />
						<span>{$i18n.t('echo.shell.chat_menu.delete')}</span>
					</button>
				{/if}
			{/if}
		</div>
	{/if}
</div>
