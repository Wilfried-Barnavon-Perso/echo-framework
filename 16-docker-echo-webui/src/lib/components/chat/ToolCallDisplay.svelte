<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { decode } from 'html-entities';
	import { getContext } from 'svelte';
	import i18n from '$lib/i18n';
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import Badge from '$lib/components/common/Badge.svelte';
	import Loader from '$lib/components/common/Loader.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';
	import {
		extractEchoErrorCode,
		formatJSONString,
		isToolResultError,
		parseArguments,
		parseJSONString,
		type DetailToken
	} from '$lib/utils/toolCallParser';

	const RESULT_PREVIEW_LIMIT = 10000;
	const echoLazyExpand = getContext<(() => Promise<void> | void) | undefined>('echoLazyExpand');

	let {
		id = '',
		attributes = {},
		resultContent = '',
		open = $bindable(false),
		grouped = false,
		allowEmbeds = false,
		className = '',
		resolvable = false,
		resolving = false,
		onResolve = () => {},
		onChange = () => {},
		iframeComponent = null,
		mcpAppComponent = null
	}: {
		id?: string;
		attributes?: NonNullable<DetailToken['attributes']>;
		resultContent?: string;
		open?: boolean;
		grouped?: boolean;
		allowEmbeds?: boolean;
		className?: string;
		resolvable?: boolean;
		resolving?: boolean;
		onResolve?: (approved: boolean) => void;
		onChange?: (isOpen: boolean) => void;
		iframeComponent?: EchoHostComponent | null;
		mcpAppComponent?: EchoHostComponent | null;
	} = $props();

	let expandedResult = $state(false);
	$effect(() => {
		if (!open) expandedResult = false;
	});

	let result = $derived(resultContent || decode(String(attributes?.result ?? '')));
	let embeds = $derived(parseJSONString(decode(String(attributes?.embeds ?? ''))));
	let isAskUser = $derived(attributes?.name === 'ask_user');
	let needsInput = $derived(isAskUser && attributes?.status === 'pending');
	let needsApproval = $derived(!isAskUser && attributes?.status === 'pending' && resolvable);
	let rawArgs = $derived(
		open || needsApproval || needsInput || (Array.isArray(embeds) && embeds.length > 0)
			? decode(String(attributes?.arguments ?? ''))
			: ''
	);
	let isRejected = $derived(attributes?.status === 'rejected');
	let isDone = $derived(
		attributes?.done === 'true' || attributes?.status === 'failed' || attributes?.status === 'incomplete'
	);
	let isExecuting = $derived(!isDone && !isRejected && attributes?.status === 'completed');
	let isPreparing = $derived(!isDone && !isRejected && !needsApproval && !needsInput && !isExecuting);
	let isActive = $derived(isPreparing || isExecuting);
	let isError = $derived(attributes?.status === 'failed' || (isDone && isToolResultError(result)));
	let echoErrorCode = $derived(isError ? extractEchoErrorCode(result) : '');
	let parsedArgs = $derived(parseArguments(rawArgs));
	let displayLabel = $derived(
		!needsInput &&
			!isRejected &&
			!isError &&
			!['pending', 'queued', 'requires_approval', 'incomplete'].includes(String(attributes?.status ?? ''))
			? String(isDone ? (attributes?.display_label ?? '') : (attributes?.running_label ?? ''))
			: ''
	);
	let formattedResult = $derived(result ? formatJSONString(result) : '');
	let isTruncated = $derived(formattedResult.length > RESULT_PREVIEW_LIMIT && !expandedResult);
	let shownResult = $derived(isTruncated ? formattedResult.slice(0, RESULT_PREVIEW_LIMIT) : formattedResult);
	let toolName = $derived(String(attributes?.name ?? 'tool'));

	function toggleOpen() {
		open = !open;
		if (open) void echoLazyExpand?.();
		onChange(open);
	}

	function handleKeydown(event: KeyboardEvent) {
		if (event.target !== event.currentTarget) return;
		if (event.key === 'Enter' || event.key === ' ') {
			event.preventDefault();
			toggleOpen();
		}
	}
</script>

<div {id} class="w-full min-w-0 {className}">
	{#if allowEmbeds && !grouped && Array.isArray(embeds) && embeds.length > 0}
		<div class="w-full py-1">
			<div class="text-xs text-gray-500">{toolName}</div>
			{#each embeds as embed, idx (idx)}
				<div class="my-2">
					{#if typeof embed === 'object' && embed !== null && embed.type === 'mcp_app' && mcpAppComponent}
						{@const McpApp = mcpAppComponent}
						<McpApp app={embed} />
					{:else if typeof embed === 'string' && iframeComponent}
						{@const IframeView = iframeComponent}
						<IframeView
							src={embed}
							title={toolName || 'ECHO Embed'}
							payload={rawArgs}
						/>
					{/if}
				</div>
			{/each}
		</div>
	{:else}
		<div
			role="button"
			tabindex="0"
			aria-expanded={open}
			class="flex w-full min-w-0 cursor-pointer items-center gap-1.5 py-1 text-left text-[0.90625rem] text-gray-500 transition hover:text-gray-700 dark:hover:text-gray-300"
			onclick={toggleOpen}
			onkeydown={handleKeydown}
		>
			{#if isActive}
				<Loader size="sm" />
			{:else if isRejected || isError}
				<span class="text-red-500 dark:text-red-400"><Icon name="x" className="size-4" /></span>
			{:else if isDone}
				<span class="text-emerald-500 dark:text-emerald-400"><Icon name="check" className="size-4" /></span>
			{:else}
				<span class="text-gray-400"><Icon name="sparkles" className="size-3.5" /></span>
			{/if}

			<span class="min-w-0 flex-1 truncate {isActive ? 'animate-pulse' : ''}" title={toolName}>
				{#if isRejected}
					{$i18n.t('echo.tool_call.denied', { name: toolName, defaultValue: `Denied ${toolName}` })}
				{:else if displayLabel}
					{displayLabel}
				{:else if isDone}
					{$i18n.t('echo.tool_call.view_result', {
						name: toolName,
						defaultValue: `Result: ${toolName}`
					})}
				{:else if needsInput}
					{$i18n.t('echo.tool_call.input_needed', { defaultValue: 'Input needed' })}
				{:else if needsApproval}
					{$i18n.t('echo.tool_call.allow_prompt', {
						name: toolName,
						defaultValue: `Allow ${toolName}?`
					})}
				{:else}
					{$i18n.t('echo.tool_call.executing', {
						name: toolName,
						defaultValue: `Executing ${toolName}…`
					})}
				{/if}
			</span>

			{#if echoErrorCode}
				<Badge tone="danger" content={echoErrorCode} />
			{/if}

			{#if needsApproval && !isAskUser}
				<span class="flex shrink-0 gap-1">
					<button
						type="button"
						disabled={resolving}
						class="rounded-md bg-gray-100 px-2.5 py-0.5 text-[0.6875rem] text-gray-700 hover:bg-gray-200 disabled:opacity-50 dark:bg-white/10 dark:text-gray-200 dark:hover:bg-white/15"
						onclick={(e) => {
							e.stopPropagation();
							onResolve(true);
						}}
					>
						{$i18n.t('echo.tool_call.allow', { defaultValue: 'Allow' })}
					</button>
					<button
						type="button"
						disabled={resolving}
						class="rounded-md px-2 py-0.5 text-[0.6875rem] text-gray-500 hover:text-gray-800 disabled:opacity-50 dark:text-gray-400 dark:hover:text-gray-200"
						onclick={(e) => {
							e.stopPropagation();
							onResolve(false);
						}}
					>
						{$i18n.t('echo.tool_call.deny', { defaultValue: 'Deny' })}
					</button>
				</span>
			{:else}
				<Icon
					name={open ? 'chevron-down' : 'chevron-right'}
					className="size-3.5 shrink-0 text-gray-400"
				/>
			{/if}
		</div>

		{#if open}
			<div class="mb-1.5 space-y-2 rounded-lg border border-gray-200 bg-gray-50 p-2.5 text-xs dark:border-gray-800 dark:bg-gray-900/60">
				{#if parsedArgs}
					<div>
						<div class="mb-1 font-medium text-gray-500 dark:text-gray-400">
							{$i18n.t('echo.tool_call.arguments', { defaultValue: 'Arguments' })}
						</div>
						<pre class="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded bg-white p-2 font-mono text-[11px] dark:bg-gray-950">{JSON.stringify(parsedArgs, null, 2)}</pre>
					</div>
				{:else if rawArgs}
					<pre class="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded bg-white p-2 font-mono text-[11px] dark:bg-gray-950">{rawArgs}</pre>
				{/if}

				{#if formattedResult}
					<div>
						<div class="mb-1 flex items-center justify-between gap-2">
							<span class="font-medium text-gray-500 dark:text-gray-400">
								{$i18n.t('echo.tool_call.result', { defaultValue: 'Result' })}
							</span>
							{#if echoErrorCode}
								<Badge tone="danger" content={echoErrorCode} />
							{/if}
						</div>
						<pre class="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded bg-white p-2 font-mono text-[11px] dark:bg-gray-950">{shownResult}</pre>
						{#if isTruncated}
							<button
								type="button"
								class="mt-1.5 text-[11px] font-medium text-sky-600 hover:underline dark:text-sky-400"
								onclick={() => (expandedResult = true)}
							>
								{$i18n.t('echo.tool_call.show_all', {
									count: formattedResult.length,
									defaultValue: `Show all (${formattedResult.length} chars)`
								})}
							</button>
						{/if}
					</div>
				{/if}
			</div>
		{/if}
	{/if}
</div>
