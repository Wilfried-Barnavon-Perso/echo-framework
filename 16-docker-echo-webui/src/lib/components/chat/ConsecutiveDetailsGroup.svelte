<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { getContext } from 'svelte';
	import { decode } from 'html-entities';
	import i18n from '$lib/i18n';
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import Loader from '$lib/components/common/Loader.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';
	import { isToolResultError, parseJSONString, type DetailToken } from '$lib/utils/toolCallParser';
	import ToolCallDisplay from './ToolCallDisplay.svelte';

	const echoLazyExpand = getContext<(() => Promise<void> | void) | undefined>('echoLazyExpand');

	let {
		id = '',
		tokens = [],
		messageDone = true,
		allowEmbeds = false,
		compactPreview = false,
		resolvable = false,
		resolvingCallId = '',
		onResolve = () => {},
		iframeComponent = null,
		mcpAppComponent = null,
		children
	}: {
		id?: string;
		tokens?: DetailToken[];
		messageDone?: boolean;
		allowEmbeds?: boolean;
		compactPreview?: boolean;
		resolvable?: boolean;
		resolvingCallId?: string;
		onResolve?: (callId: string, approved: boolean) => void;
		iframeComponent?: EchoHostComponent | null;
		mcpAppComponent?: EchoHostComponent | null;
		children?: Snippet;
	} = $props();

	let open = $state(false);

	let toolTokens = $derived(tokens.filter((t) => t?.attributes?.type === 'tool_calls'));
	let pendingToolTokens = $derived(toolTokens.filter((t) => t?.attributes?.status === 'pending'));
	let hasActiveDetails = $derived(
		tokens.some((token) => {
			const attrs = token?.attributes;
			if (attrs?.type === 'tool_calls') {
				return (
					attrs.status !== 'rejected' &&
					attrs.status !== 'failed' &&
					attrs.status !== 'incomplete' &&
					attrs.done !== 'true'
				);
			}
			return !messageDone && Boolean(attrs?.done) && attrs?.done !== 'true';
		})
	);
	let hasRejected = $derived(toolTokens.some((t) => t?.attributes?.status === 'rejected'));
	let hasError = $derived(
		toolTokens.some(
			(t) =>
				t?.attributes?.status === 'failed' ||
				(t?.attributes?.done === 'true' && isToolResultError(decode(String(t?.text ?? ''))))
		)
	);
	let summaryText = $derived.by(() => {
		const counts: Record<string, number> = {};
		for (const token of toolTokens) {
			const name = String(token?.attributes?.name ?? 'tool');
			counts[name] = (counts[name] ?? 0) + 1;
		}
		return Object.entries(counts)
			.map(([name, count]) => (count > 1 ? `${count} ${name}` : name))
			.join(', ');
	});
	let allEmbeds = $derived.by(() => {
		if (!allowEmbeds) return [];
		const list: Array<{ embed: unknown; args: string }> = [];
		for (const token of toolTokens) {
			const parsed = parseJSONString(decode(String(token?.attributes?.embeds ?? '')));
			if (Array.isArray(parsed)) {
				const args = decode(String(token?.attributes?.arguments ?? ''));
				for (const embed of parsed) list.push({ embed, args });
			}
		}
		return list;
	});

	function toggle() {
		open = !open;
		if (open) void echoLazyExpand?.();
	}
</script>

<div {id} class="w-full min-w-0">
	<div
		role="button"
		tabindex="0"
		aria-expanded={open}
		class="flex w-full min-w-0 cursor-pointer items-center gap-1.5 py-0.5 text-left {compactPreview
			? 'text-xs'
			: 'text-[0.90625rem]'} text-gray-500 transition hover:text-gray-700 dark:hover:text-gray-300"
		onclick={toggle}
		onkeydown={(e) => {
			if (e.key === 'Enter' || e.key === ' ') {
				e.preventDefault();
				toggle();
			}
		}}
	>
		{#if hasActiveDetails}
			<Loader size="sm" />
		{:else if hasRejected || hasError}
			<span class="text-red-500 dark:text-red-400"><Icon name="x" className="size-4" /></span>
		{:else if toolTokens.length > 0}
			<span class="text-emerald-500 dark:text-emerald-400"><Icon name="check" className="size-4" /></span>
		{:else}
			<span class="text-gray-400"><Icon name="sparkles" className="size-3.5" /></span>
		{/if}

		<span class="min-w-0 flex-1 truncate {hasActiveDetails ? 'animate-pulse' : ''}">
			<span class="text-gray-700 dark:text-gray-200">
				{hasActiveDetails
					? $i18n.t('echo.tool_call.exploring', { defaultValue: 'Exploring' })
					: $i18n.t('echo.tool_call.explored', { defaultValue: 'Explored' })}
			</span>
			{#if summaryText}
				<span class="ml-1 text-gray-400 dark:text-gray-500">{summaryText}</span>
			{/if}
		</span>

		{#if resolvable && pendingToolTokens.length === 1 && pendingToolTokens[0]?.attributes?.name !== 'ask_user'}
			{@const callId = String(pendingToolTokens[0]?.attributes?.id ?? '')}
			<span class="flex shrink-0 gap-1">
				<button
					type="button"
					disabled={!callId || resolvingCallId === callId}
					class="rounded-md bg-gray-100 px-2.5 py-0.5 text-[0.6875rem] text-gray-700 hover:bg-gray-200 disabled:opacity-50 dark:bg-white/10 dark:text-gray-200"
					onclick={(e) => {
						e.stopPropagation();
						onResolve(callId, true);
					}}
				>
					{$i18n.t('echo.tool_call.allow', { defaultValue: 'Allow' })}
				</button>
				<button
					type="button"
					disabled={!callId || resolvingCallId === callId}
					class="rounded-md px-2 py-0.5 text-[0.6875rem] text-gray-500 hover:text-gray-800 disabled:opacity-50 dark:text-gray-400"
					onclick={(e) => {
						e.stopPropagation();
						onResolve(callId, false);
					}}
				>
					{$i18n.t('echo.tool_call.deny', { defaultValue: 'Deny' })}
				</button>
			</span>
		{:else}
			<Icon name={open ? 'chevron-down' : 'chevron-right'} className="size-3.5 shrink-0 text-gray-400" />
		{/if}
	</div>

	{#if open}
		<div class="my-1 space-y-1 pl-2">
			{#if children}
				{@render children()}
			{:else}
				{#each tokens as token, idx (token.attributes?.id ?? idx)}
					{#if token.attributes?.type === 'tool_calls'}
						<ToolCallDisplay
							attributes={token.attributes}
							resultContent={token.text ?? ''}
							grouped={true}
							{resolvable}
							resolving={resolvingCallId === String(token.attributes?.id ?? '')}
							onResolve={(approved) => onResolve(String(token.attributes?.id ?? ''), approved)}
							{iframeComponent}
							{mcpAppComponent}
						/>
					{:else if token.text}
						<pre class="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-gray-50 p-2 font-mono text-xs text-gray-600 dark:bg-gray-900 dark:text-gray-300">{token.text}</pre>
					{/if}
				{/each}
			{/if}
		</div>
	{/if}

	{#if allEmbeds.length > 0}
		{#each allEmbeds as item, idx (idx)}
			<div class="my-2">
				{#if typeof item.embed === 'object' && item.embed !== null && (item.embed as Record<string, any>).type === 'mcp_app' && mcpAppComponent}
					{@const McpApp = mcpAppComponent}
					<McpApp app={item.embed} />
				{:else if typeof item.embed === 'string' && iframeComponent}
					{@const IframeView = iframeComponent}
					<IframeView src={item.embed} args={item.args} allowScripts={true} allowForms={true} allowPopups={true} />
				{/if}
			</div>
		{/each}
	{/if}
</div>
