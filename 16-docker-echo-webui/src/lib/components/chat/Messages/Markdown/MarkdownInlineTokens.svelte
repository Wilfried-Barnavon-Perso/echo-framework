<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import type { Token, Tokens } from 'marked';
	import { decode as decodeHtml } from 'html-entities';
	import type {
		CitationToken,
		EchoMarkdownToken,
		FootnoteToken,
		KatexToken,
		MentionToken,
		UnderlineToken
	} from '$lib/utils/marked';
	import { safeImageUrl } from '$lib/utils/safeImageUrl';
	import KatexRenderer from './KatexRenderer.svelte';
	import HTMLToken from './HTMLToken.svelte';
	import MentionTokenView from './MentionToken.svelte';
	import SourceToken from './SourceToken.svelte';
	import MarkdownInlineTokens from './MarkdownInlineTokens.svelte';

	let {
		tokens = [],
		allowHtml = true,
		allowRemoteContent = true,
		sourceIds = [],
		onSourceClick
	}: {
		tokens?: EchoMarkdownToken[];
		allowHtml?: boolean;
		allowRemoteContent?: boolean;
		sourceIds?: string[];
		onSourceClick?: (id: number, rawIdentifier: string) => void;
	} = $props();

	function safeLinkHref(raw?: string): string | null {
		if (!raw) return null;
		const trimmed = raw.trim();
		if (/^(?:https?:|mailto:|tel:|\/|#)/i.test(trimmed)) return trimmed;
		return null;
	}
</script>

{#each tokens as token, idx (`${token.type}-${idx}`)}
	{#if token.type === 'text'}
		{@const t = token as Tokens.Text}
		{#if t.tokens && t.tokens.length > 0}
			<MarkdownInlineTokens tokens={t.tokens} {allowHtml} {allowRemoteContent} {sourceIds} {onSourceClick} />
		{:else}
			{t.text}
		{/if}
	{:else if token.type === 'escape'}
		{(token as Tokens.Escape).text}
	{:else if token.type === 'strong'}
		<strong>
			<MarkdownInlineTokens
				tokens={(token as Tokens.Strong).tokens}
				{allowHtml}
				{allowRemoteContent}
				{sourceIds}
				{onSourceClick}
			/>
		</strong>
	{:else if token.type === 'em'}
		<em>
			<MarkdownInlineTokens
				tokens={(token as Tokens.Em).tokens}
				{allowHtml}
				{allowRemoteContent}
				{sourceIds}
				{onSourceClick}
			/>
		</em>
	{:else if token.type === 'del'}
		<del>
			<MarkdownInlineTokens
				tokens={(token as Tokens.Del).tokens}
				{allowHtml}
				{allowRemoteContent}
				{sourceIds}
				{onSourceClick}
			/>
		</del>
	{:else if token.type === 'underline'}
		<u>
			<MarkdownInlineTokens
				tokens={(token as UnderlineToken).tokens}
				{allowHtml}
				{allowRemoteContent}
				{sourceIds}
				{onSourceClick}
			/>
		</u>
	{:else if token.type === 'codespan'}
		<code class="rounded bg-gray-100 px-1 py-0.5 font-mono text-[0.9em] text-gray-800 dark:bg-gray-800 dark:text-gray-100">
			{decodeHtml((token as Tokens.Codespan).text)}
		</code>
	{:else if token.type === 'link'}
		{@const link = token as Tokens.Link}
		{@const href = safeLinkHref(link.href)}
		{#if href}
			<a
				{href}
				title={link.title ?? undefined}
				target={/^https?:/i.test(href) ? '_blank' : undefined}
				rel={/^https?:/i.test(href) ? 'noopener noreferrer' : undefined}
				class="text-indigo-600 underline decoration-indigo-400/60 hover:text-indigo-700 dark:text-indigo-400 dark:hover:text-indigo-300"
			>
				<MarkdownInlineTokens
					tokens={link.tokens}
					{allowHtml}
					{allowRemoteContent}
					{sourceIds}
					{onSourceClick}
				/>
			</a>
		{:else}
			{link.text}
		{/if}
	{:else if token.type === 'image'}
		{@const img = token as Tokens.Image}
		{#if allowRemoteContent}
			<img
				src={safeImageUrl(img.href, true)}
				alt={img.text}
				title={img.title ?? undefined}
				loading="lazy"
				class="my-1 max-h-96 max-w-full rounded-lg border border-gray-200 dark:border-gray-800"
			/>
		{:else}
			<span class="rounded bg-gray-100 px-1.5 py-0.5 text-xs text-gray-500 dark:bg-gray-800">
				[{img.text || 'image'}]
			</span>
		{/if}
	{:else if token.type === 'br'}
		<br />
	{:else if token.type === 'inlineKatex'}
		{@const math = token as KatexToken}
		<KatexRenderer content={math.text} displayMode={math.displayMode} />
	{:else if token.type === 'citation'}
		{@const cit = token as CitationToken}
		<SourceToken
			ids={cit.ids}
			citationIdentifiers={cit.citationIdentifiers}
			{sourceIds}
			{onSourceClick}
		/>
	{:else if token.type === 'footnote'}
		{@const note = token as FootnoteToken}
		<sup class="text-[10px] font-semibold text-indigo-600 dark:text-indigo-400">
			<a href={`#fn-${note.id}`}>[{note.label}]</a>
		</sup>
	{:else if token.type === 'mention'}
		{#if allowRemoteContent}
			<MentionTokenView token={token as MentionToken} />
		{:else}
			<span>{token.raw}</span>
		{/if}
	{:else if token.type === 'html'}
		{#if allowHtml && allowRemoteContent}
			<HTMLToken html={token.raw} inline={true} />
		{:else}
			<span class="font-mono text-xs text-gray-500">{token.raw}</span>
		{/if}
	{:else}
		<span>{(token as Token).raw}</span>
	{/if}
{/each}
