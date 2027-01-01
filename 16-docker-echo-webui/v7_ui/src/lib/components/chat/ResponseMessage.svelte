<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import { echoHostComponents } from '$lib/stores/echo/hostComponents';
	import { copyToClipboard } from '$lib/utils';
	import { printIsolatedElement } from '$lib/utils/echoPrint';
	import { getOutputText, type OutputItem } from '$lib/utils/responseStream';
	import { groupConsecutiveDetails, type DetailToken, type StatusEntry } from '$lib/utils/toolCallParser';
	import type { ChatMessageNode } from '$lib/utils/windowedHistory';
	import Icon from '$lib/components/icons/Icon.svelte';
	import StatusHistory from './StatusHistory.svelte';
	import ConsecutiveDetailsGroup from './ConsecutiveDetailsGroup.svelte';
	import ToolCallDisplay from './ToolCallDisplay.svelte';
	import OutputEditView from './OutputEditView.svelte';

	let {
		message,
		siblings = [],
		readOnly = false,
		allowDelete = true,
		resolvingCallId = '',
		iframeComponent = null,
		mcpAppComponent = null,
		fileModalComponent = null,
		onSelectSibling = () => {},
		onEdit = () => {},
		onSaveAsCopy,
		onRegenerate,
		onContinue,
		onFork,
		onDelete,
		onResolveToolCall
	}: {
		message: ChatMessageNode;
		siblings?: string[];
		readOnly?: boolean;
		allowDelete?: boolean;
		resolvingCallId?: string;
		iframeComponent?: EchoHostComponent | null;
		mcpAppComponent?: EchoHostComponent | null;
		fileModalComponent?: EchoHostComponent | null;
		onSelectSibling?: (messageId: string) => void;
		onEdit?: (messageId: string, content: string) => void | Promise<void>;
		onSaveAsCopy?: (messageId: string, content: string) => void | Promise<void>;
		onRegenerate?: (messageId: string) => void | Promise<void>;
		onContinue?: (messageId: string) => void | Promise<void>;
		onFork?: (messageId: string) => void | Promise<void>;
		onDelete?: (messageId: string) => void | Promise<void>;
		onResolveToolCall?: (messageId: string, callId: string, approved: boolean) => void | Promise<void>;
	} = $props();

	let editing = $state(false);
	let draft = $state('');
	let selectedFile = $state<Record<string, any> | null>(null);

	let MarkdownView = $derived($echoHostComponents.Markdown);
	let siblingIndex = $derived(siblings.indexOf(message.id));
	let messageDone = $derived(message.done !== false);
	let statusHistory = $derived(
		Array.isArray(message.statusHistory) ? (message.statusHistory as StatusEntry[]) : []
	);
	let outputItems = $derived(Array.isArray(message.output) ? (message.output as OutputItem[]) : []);
	let displayText = $derived(
		outputItems.length > 0 ? getOutputText(outputItems) || String(message.content ?? '') : String(message.content ?? '')
	);
	let detailTokens = $derived.by((): DetailToken[] => {
		const outputsByCallId: Record<string, OutputItem> = {};
		for (const item of outputItems) {
			if (item?.type === 'function_call_output' && item.call_id) {
				outputsByCallId[item.call_id] = item;
			}
		}
		const list: DetailToken[] = [];
		for (const item of outputItems) {
			if (item?.type === 'function_call') {
				const callId = String(item.call_id ?? item.id ?? '');
				const resItem = outputsByCallId[callId];
				const resText = Array.isArray(resItem?.output)
					? resItem.output.map((p) => String(p?.text ?? '')).join('')
					: '';
				list.push({
					text: resText,
					attributes: {
						type: 'tool_calls',
						id: callId,
						name: String(item.name ?? 'tool'),
						status: String(item.status ?? ''),
						done: resItem || item.status === 'failed' || item.status === 'incomplete' ? 'true' : 'false',
						arguments: typeof item.arguments === 'string' ? item.arguments : JSON.stringify(item.arguments ?? ''),
						display_label: item.display_labels?.completed ?? item.display_label ?? '',
						running_label: item.display_labels?.running ?? ''
					}
				});
			} else if (item?.type === 'reasoning') {
				const summaryParts = Array.isArray(item.summary) ? item.summary : [];
				const text = summaryParts.map((p) => String(p?.text ?? '')).join('');
				list.push({
					text,
					attributes: { type: 'reasoning', done: item.status === 'completed' ? 'true' : 'false' }
				});
			}
		}
		return list;
	});
	let detailGroups = $derived(groupConsecutiveDetails(detailTokens));

	async function copyText() {
		const ok = await copyToClipboard(displayText);
		if (ok) toast.success($i18n.t('echo.chat.copied', { defaultValue: 'Copied.' }));
	}

	async function printMessage() {
		const res = await printIsolatedElement(`#message-${message.id}`);
		if (!res.success && res.error) toast.error(res.error);
	}
</script>

<article id={`message-${message.id}`} class="group flex w-full flex-col gap-1.5">
	<div class="flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
		<span class="font-medium text-gray-800 dark:text-gray-200">
			{message.modelName || message.model || $i18n.t('echo.side_chat.role_assistant')}
		</span>
		{#if !messageDone}
			<span class="inline-block size-1.5 animate-pulse rounded-full bg-sky-500"></span>
		{/if}
	</div>

	{#if statusHistory.length > 0}
		<StatusHistory {statusHistory} {messageDone} />
	{/if}

	{#if detailGroups.length > 0}
		<div class="space-y-1">
			{#each detailGroups as group, idx (idx)}
				{#if group.kind === 'group'}
					<ConsecutiveDetailsGroup
						tokens={group.tokens}
						{messageDone}
						resolvable={!readOnly && Boolean(onResolveToolCall)}
						{resolvingCallId}
						onResolve={(callId, approved) => onResolveToolCall?.(message.id, callId, approved)}
						{iframeComponent}
						{mcpAppComponent}
					/>
				{:else if group.tokens[0]?.attributes?.type === 'tool_calls'}
					{@const tok = group.tokens[0]}
					<ToolCallDisplay
						attributes={tok.attributes}
						resultContent={tok.text ?? ''}
						resolvable={!readOnly && Boolean(onResolveToolCall)}
						resolving={resolvingCallId === String(tok.attributes?.id ?? '')}
						onResolve={(approved) => onResolveToolCall?.(message.id, String(tok.attributes?.id ?? ''), approved)}
						{iframeComponent}
						{mcpAppComponent}
					/>
				{:else if group.tokens[0]?.text}
					<pre class="max-h-56 overflow-auto whitespace-pre-wrap rounded-lg bg-gray-50 p-2 font-mono text-xs text-gray-600 dark:bg-gray-900 dark:text-gray-300">{group.tokens[0].text}</pre>
				{/if}
			{/each}
		</div>
	{/if}

	{#if message.error}
		<div class="rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700 dark:border-red-900/50 dark:bg-red-950/30 dark:text-red-300">
			{typeof message.error === 'object' ? (message.error.content ?? JSON.stringify(message.error)) : String(message.error)}
		</div>
	{/if}

	{#if editing}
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
	{:else if displayText}
		<div class="prose prose-sm dark:prose-invert max-w-none text-gray-900 dark:text-gray-100">
			{#if MarkdownView}
				<MarkdownView id={`assistant-${message.id}`} content={displayText} done={messageDone} />
			{:else}
				<div class="whitespace-pre-wrap break-words">{displayText}</div>
			{/if}
		</div>
	{/if}

	{#if Array.isArray(message.files) && message.files.length > 0}
		<div class="flex flex-wrap gap-1.5">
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

	<div class="buttons flex flex-wrap items-center gap-1 text-xs text-gray-400 opacity-80 transition group-hover:opacity-100">
		{#if siblings.length > 1 && siblingIndex >= 0}
			<button type="button" disabled={siblingIndex <= 0} class="rounded px-1 py-0.5 hover:bg-gray-100 disabled:opacity-30 dark:hover:bg-gray-800" onclick={() => onSelectSibling(siblings[siblingIndex - 1])}>‹</button>
			<span class="tabular-nums">{siblingIndex + 1}/{siblings.length}</span>
			<button type="button" disabled={siblingIndex >= siblings.length - 1} class="rounded px-1 py-0.5 hover:bg-gray-100 disabled:opacity-30 dark:hover:bg-gray-800" onclick={() => onSelectSibling(siblings[siblingIndex + 1])}>›</button>
		{/if}
		<button type="button" class="rounded p-1 hover:bg-gray-100 dark:hover:bg-gray-800" title="Copy" onclick={copyText}><Icon name="copy" className="size-3.5" /></button>
		{#if !readOnly}
			<button type="button" class="rounded p-1 hover:bg-gray-100 dark:hover:bg-gray-800" title="Edit" onclick={() => { draft = displayText; editing = true; }}><Icon name="edit" className="size-3.5" /></button>
		{/if}
		{#if !readOnly && onRegenerate}
			<button type="button" class="rounded px-1.5 py-0.5 hover:bg-gray-100 dark:hover:bg-gray-800" onclick={() => onRegenerate(message.id)}>{$i18n.t('echo.chat.regenerate', { defaultValue: 'Regenerate' })}</button>
		{/if}
		{#if !readOnly && onContinue && messageDone}
			<button type="button" class="rounded px-1.5 py-0.5 hover:bg-gray-100 dark:hover:bg-gray-800" onclick={() => onContinue(message.id)}>{$i18n.t('echo.chat.continue', { defaultValue: 'Continue' })}</button>
		{/if}
		{#if onFork}
			<button type="button" class="rounded p-1 hover:bg-gray-100 dark:hover:bg-gray-800" title="Fork" onclick={() => onFork(message.id)}><Icon name="clone" className="size-3.5" /></button>
		{/if}
		<button type="button" class="rounded p-1 hover:bg-gray-100 dark:hover:bg-gray-800" title="Print" onclick={printMessage}><Icon name="download" className="size-3.5" /></button>
		{#if !readOnly && allowDelete && onDelete}
			<button type="button" class="rounded p-1 hover:bg-gray-100 hover:text-red-500 dark:hover:bg-gray-800" title="Delete" onclick={() => onDelete(message.id)}><Icon name="trash" className="size-3.5" /></button>
		{/if}
	</div>
</article>

{#if selectedFile && fileModalComponent}
	{@const FileModal = fileModalComponent}
	<FileModal file={selectedFile} show={true} onClose={() => (selectedFile = null)} />
{/if}
