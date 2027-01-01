<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import type { Tokens } from 'marked';
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import type {
		ColonFenceToken,
		DetailsToken,
		EchoMarkdownToken,
		KatexToken
	} from '$lib/utils/marked';
	import { copyToClipboard } from '$lib/utils';
	import Collapsible from '$lib/components/common/Collapsible.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';
	import FullHeightIframe from '$lib/components/common/FullHeightIframe.svelte';
	import EchoCodeBlock from '../CodeBlock/EchoCodeBlock.svelte';
	import AlertRenderer, { type AlertType } from './AlertRenderer.svelte';
	import ColonFenceBlock from './ColonFenceBlock.svelte';
	import HTMLToken from './HTMLToken.svelte';
	import KatexRenderer from './KatexRenderer.svelte';
	import MarkdownInlineTokens from './MarkdownInlineTokens.svelte';
	import MarkdownTokens from './MarkdownTokens.svelte';

	const ALERT_PREFIX_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*/i;

	let {
		id = '',
		tokens = [],
		done = true,
		readOnlyTasks = false,
		allowHtml = true,
		allowRemoteContent = true,
		save = false,
		chatId = '',
		sourceIds = [],
		onSourceClick,
		onDetailsExpand,
		onTaskToggle,
		onSave
	}: {
		id?: string;
		tokens?: EchoMarkdownToken[];
		done?: boolean;
		readOnlyTasks?: boolean;
		allowHtml?: boolean;
		allowRemoteContent?: boolean;
		save?: boolean;
		chatId?: string;
		sourceIds?: string[];
		onSourceClick?: (id: number, rawIdentifier: string) => void;
		onDetailsExpand?: (token: DetailsToken) => void;
		onTaskToggle?: (text: string, checked: boolean) => void;
		onSave?: (path: string) => void;
	} = $props();

	function parseAlertBlockquote(token: Tokens.Blockquote): {
		type: AlertType;
		tokens: EchoMarkdownToken[];
	} | null {
		const first = token.tokens?.[0];
		if (!first || first.type !== 'paragraph') return null;
		const match = ALERT_PREFIX_RE.exec(first.text || '');
		if (!match) return null;
		const type = match[1].toUpperCase() as AlertType;
		const strippedText = (first.text || '').slice(match[0].length);
		const rest = token.tokens.slice(1);
		const firstInline = strippedText
			? [{ ...first, text: strippedText, tokens: [{ type: 'text', raw: strippedText, text: strippedText }] }]
			: [];
		return { type, tokens: [...firstInline, ...rest] as EchoMarkdownToken[] };
	}

	function parseEmbedList(raw?: string): string[] {
		if (!raw) return [];
		try {
			const parsed = JSON.parse(raw);
			return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === 'string') : [];
		} catch {
			return raw.split(',').map((s) => s.trim()).filter(Boolean);
		}
	}

	function tableToCsv(table: Tokens.Table): string {
		const escape = (cell: string) => `"${cell.replace(/"/g, '""')}"`;
		const header = table.header.map((c) => escape(c.text)).join(',');
		const rows = table.rows.map((r) => r.map((c) => escape(c.text)).join(','));
		return `\uFEFF${[header, ...rows].join('\r\n')}`;
	}

	function tableToTsv(table: Tokens.Table): string {
		const header = table.header.map((c) => c.text).join('\t');
		const rows = table.rows.map((r) => r.map((c) => c.text).join('\t'));
		return [header, ...rows].join('\n');
	}

	async function copyTable(table: Tokens.Table): Promise<void> {
		const ok = await copyToClipboard(tableToTsv(table));
		if (ok) {
			toast.success($i18n.t('echo.markdown.table_copied', { defaultValue: 'Tableau copié' }));
		}
	}

	function exportTableCsv(table: Tokens.Table, idx: number): void {
		if (typeof document === 'undefined') return;
		const blob = new Blob([tableToCsv(table)], { type: 'text/csv;charset=utf-8;' });
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = `table-${idx + 1}.csv`;
		document.body.appendChild(a);
		a.click();
		document.body.removeChild(a);
		URL.revokeObjectURL(url);
	}
</script>

{#each tokens as token, idx (`${id}-${token.type}-${idx}`)}
	{#if token.type === 'heading'}
		{@const h = token as Tokens.Heading}
		{@const tag = `h${Math.min(Math.max(h.depth, 1), 6)}`}
		<svelte:element this={tag} class="mb-2 mt-3 font-semibold text-gray-900 dark:text-gray-100">
			<MarkdownInlineTokens tokens={h.tokens} {allowHtml} {allowRemoteContent} {sourceIds} {onSourceClick} />
		</svelte:element>
	{:else if token.type === 'paragraph'}
		{@const p = token as Tokens.Paragraph}
		<p class="my-1.5 leading-relaxed">
			<MarkdownInlineTokens tokens={p.tokens} {allowHtml} {allowRemoteContent} {sourceIds} {onSourceClick} />
		</p>
	{:else if token.type === 'code'}
		{@const codeToken = token as Tokens.Code}
		{@const parts = (codeToken.lang || '').split(/\s+/)}
		{@const lang = parts[0] || ''}
		{@const titleMatch = /(?:title|filename)=["']?([^"'\s]+)["']?/i.exec(codeToken.lang || '')}
		<EchoCodeBlock
			id={`${id}-code-${idx}`}
			{lang}
			code={codeToken.text}
			meta={titleMatch ? { filename: titleMatch[1] } : null}
			{save}
			{chatId}
			{onSave}
		/>
	{:else if token.type === 'blockquote'}
		{@const bq = token as Tokens.Blockquote}
		{@const alert = parseAlertBlockquote(bq)}
		{#if alert}
			<AlertRenderer type={alert.type}>
				<MarkdownTokens
					id={`${id}-alert-${idx}`}
					tokens={alert.tokens}
					{done}
					{readOnlyTasks}
					{allowHtml}
					{allowRemoteContent}
					{save}
					{chatId}
					{sourceIds}
					{onSourceClick}
					{onDetailsExpand}
					{onTaskToggle}
					{onSave}
				/>
			</AlertRenderer>
		{:else}
			<blockquote class="my-2 border-l-4 border-gray-300 pl-3 text-gray-700 dark:border-gray-700 dark:text-gray-300">
				<MarkdownTokens
					id={`${id}-bq-${idx}`}
					tokens={bq.tokens}
					{done}
					{readOnlyTasks}
					{allowHtml}
					{allowRemoteContent}
					{save}
					{chatId}
					{sourceIds}
					{onSourceClick}
					{onDetailsExpand}
					{onTaskToggle}
					{onSave}
				/>
			</blockquote>
		{/if}
	{:else if token.type === 'list'}
		{@const list = token as Tokens.List}
		<svelte:element this={list.ordered ? 'ol' : 'ul'} start={list.ordered && list.start ? list.start : undefined} class="my-1.5 space-y-1 {list.ordered ? 'list-decimal pl-5' : 'list-disc pl-5'}">
			{#each list.items as item, itemIdx (`${idx}-li-${itemIdx}`)}
				<li class={item.task ? 'list-none -ml-5 flex items-start gap-2' : ''}>
					{#if item.task}
						<input
		id="echo-lib-components-chat-messages-markdown-markdowntokens-1"
		name="echo-lib-components-chat-messages-markdown-markdowntokens-1"
							type="checkbox"
							checked={item.checked}
							disabled={readOnlyTasks}
							class="mt-1 size-3.5 rounded border-gray-300 accent-indigo-600"
							onchange={(e) =>
								onTaskToggle?.(item.text, (e.currentTarget as HTMLInputElement).checked)}
						/>
					{/if}
					<div class="min-w-0 flex-1">
						<MarkdownTokens
							id={`${id}-li-${idx}-${itemIdx}`}
							tokens={item.tokens}
							{done}
							{readOnlyTasks}
							{allowHtml}
							{allowRemoteContent}
							{save}
							{chatId}
							{sourceIds}
							{onSourceClick}
							{onDetailsExpand}
							{onTaskToggle}
							{onSave}
						/>
					</div>
				</li>
			{/each}
		</svelte:element>
	{:else if token.type === 'table'}
		{@const table = token as Tokens.Table}
		<div class="group relative my-2 overflow-hidden rounded-lg border border-gray-200 dark:border-gray-800">
			<div class="flex justify-end gap-1 border-b border-gray-200 bg-gray-50 px-2 py-1 text-[11px] dark:border-gray-800 dark:bg-gray-900">
				<button
					type="button"
					class="inline-flex items-center gap-1 rounded px-2 py-0.5 text-gray-600 hover:bg-gray-200 dark:text-gray-300 dark:hover:bg-gray-800"
					onclick={() => void copyTable(table)}
				>
					<Icon name="copy" className="size-3" />
					<span>{$i18n.t('echo.markdown.copy_table', { defaultValue: 'Copier' })}</span>
				</button>
				<button
					type="button"
					class="inline-flex items-center gap-1 rounded px-2 py-0.5 text-gray-600 hover:bg-gray-200 dark:text-gray-300 dark:hover:bg-gray-800"
					onclick={() => exportTableCsv(table, idx)}
				>
					<Icon name="download" className="size-3" />
					<span>CSV</span>
				</button>
			</div>
			<div class="overflow-x-auto">
				<table class="w-full border-collapse text-left text-xs">
					<thead class="bg-gray-50 dark:bg-gray-900">
						<tr>
							{#each table.header as cell, cIdx (`th-${cIdx}`)}
								<th class="border-b border-gray-200 px-3 py-1.5 font-semibold text-gray-800 dark:border-gray-800 dark:text-gray-100" style:text-align={table.align[cIdx] ?? undefined}>
									<MarkdownInlineTokens tokens={cell.tokens} {allowHtml} {allowRemoteContent} {sourceIds} {onSourceClick} />
								</th>
							{/each}
						</tr>
					</thead>
					<tbody>
						{#each table.rows as row, rIdx (`tr-${rIdx}`)}
							<tr class="border-b border-gray-100 last:border-b-0 dark:border-gray-850">
								{#each row as cell, cIdx (`td-${rIdx}-${cIdx}`)}
									<td class="px-3 py-1.5 text-gray-700 dark:text-gray-200" style:text-align={table.align[cIdx] ?? undefined}>
										<MarkdownInlineTokens tokens={cell.tokens} {allowHtml} {allowRemoteContent} {sourceIds} {onSourceClick} />
									</td>
								{/each}
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		</div>
	{:else if token.type === 'blockKatex'}
		{@const math = token as KatexToken}
		<KatexRenderer content={math.text} displayMode={true} />
	{:else if token.type === 'colonFence'}
		{#if allowRemoteContent}
			{@const fence = token as ColonFenceToken}
			<ColonFenceBlock token={fence}>
				<MarkdownTokens
					id={`${id}-cf-${idx}`}
					tokens={fence.tokens}
					{done}
					{readOnlyTasks}
					{allowHtml}
					{allowRemoteContent}
					{save}
					{chatId}
					{sourceIds}
					{onSourceClick}
					{onDetailsExpand}
					{onTaskToggle}
					{onSave}
				/>
			</ColonFenceBlock>
		{:else}
			<pre class="my-2 whitespace-pre-wrap rounded bg-gray-100 p-2 text-xs dark:bg-gray-900">{token.raw}</pre>
		{/if}
	{:else if token.type === 'details'}
		{@const detail = token as DetailsToken}
		{#if allowRemoteContent && detail.attributes.hidden !== 'true'}
			<div class="my-2">
				<Collapsible
					title={detail.attributes.display_label || detail.summary || detail.attributes.name || 'Details'}
					open={detail.attributes.open === 'true'}
				>
					{#if detail.attributes.type === 'tool_calls'}
						<div class="space-y-2 text-xs text-gray-600 dark:text-gray-300">
							{#if detail.attributes.arguments}
								<div>
									<div class="mb-1 text-[10px] font-semibold uppercase tracking-wide text-gray-500">
										{$i18n.t('echo.tool_call.arguments', { defaultValue: 'Arguments' })}
									</div>
									<pre class="overflow-x-auto rounded bg-gray-100 p-2 font-mono text-[11px] dark:bg-gray-900">{detail.attributes.arguments}</pre>
								</div>
							{/if}
							{#if detail.attributes.result}
								<div>
									<div class="mb-1 text-[10px] font-semibold uppercase tracking-wide text-gray-500">
										{$i18n.t('echo.tool_call.result', { defaultValue: 'Result' })}
									</div>
									<pre class="overflow-x-auto rounded bg-gray-100 p-2 font-mono text-[11px] dark:bg-gray-900">{detail.attributes.result}</pre>
								</div>
							{/if}
							{#each parseEmbedList(detail.attributes.embeds) as embedId (embedId)}
								<div class="mt-2">
									<FullHeightIframe src={`echo-embed://${embedId}${chatId ? `?chat_id=${encodeURIComponent(chatId)}` : ''}`} {chatId} />
								</div>
							{/each}
							{#if detail.text && !detail.attributes.result}
								<pre class="mt-2 overflow-x-auto rounded bg-gray-100 p-2 font-mono text-[11px] dark:bg-gray-900">{detail.text}</pre>
							{/if}
						</div>
					{:else}
						<MarkdownTokens
							id={`${id}-det-${idx}`}
							tokens={detail.tokens}
							{done}
							{readOnlyTasks}
							{allowHtml}
							{allowRemoteContent}
							{save}
							{chatId}
							{sourceIds}
							{onSourceClick}
							{onDetailsExpand}
							{onTaskToggle}
							{onSave}
						/>
					{/if}
				</Collapsible>
			</div>
		{:else if detail.attributes.hidden !== 'true'}
			<pre class="my-2 whitespace-pre-wrap rounded bg-gray-100 p-2 text-xs dark:bg-gray-900">{detail.text}</pre>
		{/if}
	{:else if token.type === 'html'}
		{#if allowHtml && allowRemoteContent}
			<HTMLToken html={token.raw} />
		{:else}
			<pre class="my-1 whitespace-pre-wrap font-mono text-xs text-gray-500">{token.raw}</pre>
		{/if}
	{:else if token.type === 'hr'}
		<hr class="my-3 border-gray-200 dark:border-gray-800" />
	{:else if token.type === 'space'}
		<!-- whitespace -->
	{:else if token.type === 'text'}
		<p class="my-1">{(token as Tokens.Text).text}</p>
	{/if}
{/each}
