<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import { chatId as activeChatIdStore, theme as themeStore } from '$lib/stores';
	import { requestEchoTabOpen } from '$lib/stores/echo';
	import { getEchoToken, resolveUniqueCodexMainPath, sendToEchoCodexMain } from '$lib/apis/echo';
	import Icon from '$lib/components/icons/Icon.svelte';
	import Loader from '$lib/components/common/Loader.svelte';
	import FullHeightIframe from '$lib/components/common/FullHeightIframe.svelte';
	import SvgPanZoom from './SvgPanZoom.svelte';
	import DiffBlock from './DiffBlock.svelte';
	import { copyToClipboard } from '$lib/utils';
	import { isTemporaryChatId } from '$lib/utils/chatId';
	import {
		highlightCodeBlock,
		normalizeCodeLang,
		resolveCodexFilePath
	} from '$lib/utils/codeHighlight';

	let {
		id = '',
		lang = '',
		code = '',
		save = false,
		chatId = '',
		meta = null,
		initialCollapsed = false,
		onSave
	}: {
		id?: string;
		lang?: string;
		code?: string;
		save?: boolean;
		chatId?: string;
		meta?: { filename?: string; title?: string } | null;
		initialCollapsed?: boolean;
		onSave?: (path: string) => void;
	} = $props();

	let collapsed = $state(false);
	let copied = $state(false);
	let sendingToCodex = $state(false);
	let showPreview = $state(false);
	let highlightedHtml = $state('');
	let previewSvg = $state('');
	let previewError = $state('');
	let previewLoading = $state(false);
	let vegaView: { finalize(): void } | null = null;
	let vegaHostEl: HTMLDivElement | null = $state(null);

	$effect(() => {
		collapsed = initialCollapsed;
	});

	const normLang = $derived(normalizeCodeLang(lang));
	const lineCount = $derived(code ? code.split('\n').length : 0);
	const activeChatId = $derived(chatId || $activeChatIdStore || '');
	const canSendToCodex = $derived(Boolean(activeChatId) && !isTemporaryChatId(activeChatId));
	const isPreviewable = $derived(
		['mermaid', 'vega', 'vega-lite', 'html', 'svg'].includes(normLang)
	);
	const isDiff = $derived(normLang === 'diff' || normLang === 'patch');
	const isDark = $derived(
		$themeStore === 'dark' ||
			$themeStore === 'oled-dark' ||
			($themeStore === 'system' &&
				typeof window !== 'undefined' &&
				window.matchMedia?.('(prefers-color-scheme: dark)').matches)
	);

	$effect(() => {
		const currentCode = code;
		const currentLang = normLang;
		const dark = isDark;
		if (!currentCode || isDiff) {
			highlightedHtml = '';
			return;
		}
		let cancelled = false;
		void highlightCodeBlock(currentCode, { lang: currentLang, theme: dark ? 'dark' : 'light' }).then(
			(html) => {
				if (!cancelled) highlightedHtml = html;
			}
		);
		return () => {
			cancelled = true;
		};
	});

	$effect(() => {
		if (!showPreview || !code) {
			previewSvg = '';
			previewError = '';
			vegaView?.finalize();
			vegaView = null;
			return;
		}
		if (normLang === 'svg') {
			previewSvg = code;
			previewError = '';
			return;
		}
		if (normLang === 'html') {
			previewError = '';
			return;
		}
		if (normLang === 'mermaid') {
			let cancelled = false;
			previewLoading = true;
			previewError = '';
			void (async () => {
				try {
					const { default: mermaid } = await import('mermaid');
					mermaid.initialize({
						startOnLoad: false,
						theme: isDark ? 'dark' : 'default',
						securityLevel: 'strict'
					});
					const renderId = `echo-mermaid-${id || Math.random().toString(36).slice(2)}`;
					const { svg } = await mermaid.render(renderId, code);
					if (!cancelled) previewSvg = svg;
				} catch (err) {
					if (!cancelled) previewError = err instanceof Error ? err.message : 'Mermaid render error';
				} finally {
					if (!cancelled) previewLoading = false;
				}
			})();
			return () => {
				cancelled = true;
			};
		}
		if ((normLang === 'vega' || normLang === 'vega-lite') && vegaHostEl) {
			let cancelled = false;
			previewLoading = true;
			previewError = '';
			void (async () => {
				try {
					const parsed = JSON.parse(code);
					const vega = await import('vega');
					const spec =
						normLang === 'vega-lite'
							? (await import('vega-lite')).compile(parsed).spec
							: parsed;
					if (cancelled || !vegaHostEl) return;
					vegaView?.finalize();
					const view = new vega.View(vega.parse(spec), {
						renderer: 'svg',
						container: vegaHostEl,
						hover: true
					});
					vegaView = view;
					await view.runAsync();
				} catch (err) {
					if (!cancelled) previewError = err instanceof Error ? err.message : 'Vega render error';
				} finally {
					if (!cancelled) previewLoading = false;
				}
			})();
			return () => {
				cancelled = true;
				vegaView?.finalize();
				vegaView = null;
			};
		}
	});

	async function handleCopy(): Promise<void> {
		const ok = await copyToClipboard(code);
		if (ok) {
			copied = true;
			setTimeout(() => (copied = false), 1500);
		}
	}

	async function handleSendToCodex(): Promise<void> {
		if (!canSendToCodex) {
			toast.error($i18n.t('echo.codeblock.save_chat_first'));
			return;
		}
		if (sendingToCodex) return;
		sendingToCodex = true;
		try {
			const baseName = resolveCodexFilePath(lang, code, meta);
			const targetPath = await resolveUniqueCodexMainPath(getEchoToken(), activeChatId, baseName);
			const { path: savedPath } = await sendToEchoCodexMain({
				chatId: activeChatId,
				baseName,
				targetPath,
				content: code
			});
			requestEchoTabOpen(activeChatId, 'echo-codex', {
				workspace: 'main',
				file: savedPath
			});
			toast.success($i18n.t('echo.codeblock.sent_to_codex'));
			onSave?.(savedPath);
		} catch (err) {
			toast.error(
				err instanceof Error ? err.message : $i18n.t('echo.codeblock.send_to_codex_error')
			);
		} finally {
			sendingToCodex = false;
		}
	}

	onDestroy(() => {
		vegaView?.finalize();
		vegaView = null;
	});
</script>

<div
	class="my-2 overflow-hidden rounded-lg border border-gray-200 bg-gray-50 dark:border-gray-800 dark:bg-gray-900"
	data-codeblock-id={id || undefined}
>
	<div class="sticky top-0 z-10 flex items-center justify-between gap-2 border-b border-gray-200 bg-gray-100/95 px-3 py-1.5 text-xs backdrop-blur dark:border-gray-800 dark:bg-gray-850/95">
		<div class="flex min-w-0 items-center gap-2">
			<span class="truncate font-mono text-[11px] font-medium uppercase text-gray-600 dark:text-gray-300">
				{lang || 'text'}
			</span>
			{#if collapsed}
				<span class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.codeblock.hidden_lines', {
						COUNT: lineCount,
						defaultValue: '{{COUNT}} hidden lines'
					})}
				</span>
			{/if}
		</div>

		<div class="flex shrink-0 items-center gap-1">
			{#if isPreviewable}
				<button
					type="button"
					class="rounded px-2 py-0.5 text-[11px] font-medium text-gray-700 hover:bg-gray-200 dark:text-gray-200 dark:hover:bg-gray-800"
					onclick={() => (showPreview = !showPreview)}
				>
					{showPreview
						? $i18n.t('echo.codeblock.view_code', { defaultValue: 'Code' })
						: $i18n.t('echo.codeblock.view_preview', { defaultValue: 'Preview' })}
				</button>
			{/if}
			<button
				type="button"
				class="rounded px-2 py-0.5 text-[11px] font-medium text-gray-700 hover:bg-gray-200 dark:text-gray-200 dark:hover:bg-gray-800"
				onclick={() => (collapsed = !collapsed)}
			>
				{collapsed
					? $i18n.t('echo.codeblock.expand', { defaultValue: 'Expand' })
					: $i18n.t('echo.codeblock.collapse', { defaultValue: 'Collapse' })}
			</button>
			{#if save}
				<button
					type="button"
					disabled={!canSendToCodex || sendingToCodex}
					title={canSendToCodex
						? $i18n.t('echo.codeblock.send_to_codex')
						: $i18n.t('echo.codeblock.save_chat_first')}
					class="rounded px-2 py-0.5 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100 disabled:cursor-not-allowed disabled:opacity-50 dark:text-indigo-300 dark:hover:bg-indigo-950/60"
					onclick={handleSendToCodex}
				>
					{sendingToCodex ? '…' : $i18n.t('echo.codeblock.send_to_codex')}
				</button>
			{/if}
			<button
				type="button"
				class="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-medium text-gray-700 hover:bg-gray-200 dark:text-gray-200 dark:hover:bg-gray-800"
				onclick={handleCopy}
			>
				<Icon name={copied ? 'check' : 'copy'} className="size-3.5" />
				<span>
					{copied
						? $i18n.t('echo.codeblock.copied', { defaultValue: 'Copied' })
						: $i18n.t('echo.codeblock.copy', { defaultValue: 'Copy' })}
				</span>
			</button>
		</div>
	</div>

	{#if !collapsed}
		{#if showPreview && isPreviewable}
			<div class="bg-white p-3 dark:bg-gray-950">
				{#if previewError}
					<div class="rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300">
						{previewError}
					</div>
				{:else if normLang === 'html'}
					<FullHeightIframe src={code} {chatId} title={meta?.title || 'HTML Preview'} />
				{:else if normLang === 'svg' || normLang === 'mermaid'}
					{#if previewLoading}
						<Loader size="sm" />
					{:else if previewSvg}
						<SvgPanZoom svg={previewSvg} />
					{/if}
				{:else if normLang === 'vega' || normLang === 'vega-lite'}
					{#if previewLoading}
						<Loader size="sm" />
					{/if}
					<div bind:this={vegaHostEl} class="overflow-x-auto"></div>
				{/if}
			</div>
		{:else if isDiff}
			<DiffBlock diff={code} title={meta?.title || meta?.filename || ''} />
		{:else if highlightedHtml}
			<div class="echo-shiki-wrapper overflow-x-auto p-3 text-xs leading-relaxed [&>pre]:!m-0 [&>pre]:!bg-transparent">
				{@html highlightedHtml}
			</div>
		{:else}
			<pre class="overflow-x-auto p-3 font-mono text-xs leading-relaxed text-gray-800 dark:text-gray-100"><code>{code}</code></pre>
		{/if}
	{/if}
</div>
