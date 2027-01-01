<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import { echoHostComponents } from '$lib/stores/echo/hostComponents';
	import { copyToClipboard } from '$lib/utils';
	import type { ChatMessageNode } from '$lib/utils/windowedHistory';
	import Icon from '$lib/components/icons/Icon.svelte';
	import OutputEditView from './OutputEditView.svelte';

	let {
		message,
		siblings = [],
		readOnly = false,
		allowDelete = true,
		userName = '',
		fileModalComponent = null,
		onSelectSibling = () => {},
		onEdit = () => {},
		onSaveAsCopy,
		onDelete = () => {},
		onFork
	}: {
		message: ChatMessageNode;
		siblings?: string[];
		readOnly?: boolean;
		allowDelete?: boolean;
		userName?: string;
		fileModalComponent?: EchoHostComponent | null;
		onSelectSibling?: (messageId: string) => void;
		onEdit?: (messageId: string, content: string) => void | Promise<void>;
		onSaveAsCopy?: (messageId: string, content: string) => void | Promise<void>;
		onDelete?: (messageId: string) => void | Promise<void>;
		onFork?: (messageId: string) => void | Promise<void>;
	} = $props();

	let editing = $state(false);
	let draft = $state('');
	let selectedFile = $state<Record<string, any> | null>(null);

	let siblingIndex = $derived(siblings.indexOf(message.id));
	let MarkdownView = $derived($echoHostComponents.Markdown);

	function startEdit() {
		draft = String(message.content ?? '');
		editing = true;
	}

	async function copyText() {
		const ok = await copyToClipboard(String(message.content ?? ''));
		if (ok) toast.success($i18n.t('echo.chat.copied', { defaultValue: 'Copied.' }));
	}
</script>

<div id={`message-${message.id}`} class="group flex w-full flex-col items-end gap-1">
	{#if Array.isArray(message.files) && message.files.length > 0}
		<div class="flex flex-wrap justify-end gap-1.5">
			{#each message.files as file, idx (file.id ?? file.url ?? idx)}
				<button
					type="button"
					class="inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-gray-50 px-2 py-1 text-xs text-gray-700 hover:bg-gray-100 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-200"
					onclick={() => (selectedFile = file)}
				>
					<Icon name="file" className="size-3.5" />
					<span class="max-w-44 truncate">{file.name ?? 'file'}</span>
				</button>
			{/each}
		</div>
	{/if}

	{#if editing}
		<div class="w-full max-w-[85%]">
			<OutputEditView
				bind:content={draft}
				onCancel={() => (editing = false)}
				onSave={async (val) => {
					editing = false;
					await onEdit(message.id, val);
				}}
				onSaveAsCopy={onSaveAsCopy
					? async (val) => {
							editing = false;
							await onSaveAsCopy(message.id, val);
						}
					: undefined}
			/>
		</div>
	{:else}
		<div class="max-w-[85%] rounded-3xl bg-gray-100 px-4 py-2.5 text-sm text-gray-900 dark:bg-gray-850 dark:text-gray-100">
			{#if userName}
				<div class="sr-only">{userName}</div>
			{/if}
			{#if MarkdownView}
				<MarkdownView id={`user-${message.id}`} content={String(message.content ?? '')} />
			{:else}
				<div class="whitespace-pre-wrap break-words">{String(message.content ?? '')}</div>
			{/if}
		</div>
	{/if}

	<div class="flex items-center gap-1 text-xs text-gray-400 opacity-80 transition group-hover:opacity-100">
		{#if siblings.length > 1 && siblingIndex >= 0}
			<button
				type="button"
				disabled={siblingIndex <= 0}
				class="rounded px-1 py-0.5 hover:bg-gray-100 disabled:opacity-30 dark:hover:bg-gray-800"
				onclick={() => onSelectSibling(siblings[siblingIndex - 1])}
			>
				‹
			</button>
			<span class="tabular-nums">{siblingIndex + 1}/{siblings.length}</span>
			<button
				type="button"
				disabled={siblingIndex >= siblings.length - 1}
				class="rounded px-1 py-0.5 hover:bg-gray-100 disabled:opacity-30 dark:hover:bg-gray-800"
				onclick={() => onSelectSibling(siblings[siblingIndex + 1])}
			>
				›
			</button>
		{/if}

		<button type="button" class="rounded p-1 hover:bg-gray-100 dark:hover:bg-gray-800" title="Copy" onclick={copyText}>
			<Icon name="copy" className="size-3.5" />
		</button>
		{#if !readOnly}
			<button type="button" class="rounded p-1 hover:bg-gray-100 dark:hover:bg-gray-800" title="Edit" onclick={startEdit}>
				<Icon name="edit" className="size-3.5" />
			</button>
		{/if}
		{#if onFork}
			<button type="button" class="rounded p-1 hover:bg-gray-100 dark:hover:bg-gray-800" title="Fork" onclick={() => onFork(message.id)}>
				<Icon name="clone" className="size-3.5" />
			</button>
		{/if}
		{#if !readOnly && allowDelete}
			<button type="button" class="rounded p-1 hover:bg-gray-100 hover:text-red-500 dark:hover:bg-gray-800" title="Delete" onclick={() => onDelete(message.id)}>
				<Icon name="trash" className="size-3.5" />
			</button>
		{/if}
	</div>
</div>

{#if selectedFile && fileModalComponent}
	{@const FileModal = fileModalComponent}
	<FileModal file={selectedFile} show={true} onClose={() => (selectedFile = null)} />
{/if}
