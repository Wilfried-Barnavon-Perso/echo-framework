<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import { copyToClipboard } from '$lib/utils';

	type RenderFn = typeof import('katex').renderToString;

	let katexPromise: Promise<RenderFn> | null = null;
	function loadKatex(): Promise<RenderFn> {
		if (!katexPromise) {
			katexPromise = Promise.all([
				import('katex'),
				// @ts-expect-error katex/contrib/mhchem ne fournit pas de fichier .d.ts
				import('katex/contrib/mhchem'),
				import('katex/dist/katex.min.css')
			]).then(([mod]) => mod.renderToString);
		}
		return katexPromise;
	}

	function escapeHtml(raw: string): string {
		return raw
			.replace(/&/g, '&amp;')
			.replace(/</g, '&lt;')
			.replace(/>/g, '&gt;')
			.replace(/"/g, '&quot;');
	}

	let {
		content = '',
		displayMode = false
	}: {
		content?: string;
		displayMode?: boolean;
	} = $props();

	let renderToString: RenderFn | null = $state(null);

	onMount(() => {
		void loadKatex().then((fn) => {
			renderToString = fn;
		});
	});

	const renderedHtml = $derived.by(() => {
		if (!renderToString) return escapeHtml(content);
		try {
			return renderToString(content, { displayMode, throwOnError: false });
		} catch (err) {
			if (err instanceof RangeError) {
				return `<code class="text-xs">${escapeHtml(content)}</code>`;
			}
			return `<code class="text-xs text-red-600 dark:text-red-400">${escapeHtml(content)}</code>`;
		}
	});

	async function handleCopy(): Promise<void> {
		const ok = await copyToClipboard(content);
		if (ok) {
			toast.success($i18n.t('echo.markdown.katex_copied', { defaultValue: 'LaTeX copié' }));
		}
	}
</script>

{#if displayMode}
	<div
		class="my-2 cursor-pointer overflow-x-auto rounded px-2 py-1 text-center hover:bg-gray-100/70 dark:hover:bg-gray-800/50"
		role="button"
		tabindex="0"
		title={$i18n.t('echo.markdown.copy_latex', { defaultValue: 'Cliquer pour copier le LaTeX' })}
		onclick={handleCopy}
		onkeydown={(e) => {
			if (e.key === 'Enter' || e.key === ' ') {
				e.preventDefault();
				void handleCopy();
			}
		}}
	>
		{@html renderedHtml}
	</div>
{:else}
	<span
		class="cursor-pointer rounded px-0.5 hover:bg-gray-100/70 dark:hover:bg-gray-800/50"
		role="button"
		tabindex="0"
		title={$i18n.t('echo.markdown.copy_latex', { defaultValue: 'Cliquer pour copier le LaTeX' })}
		onclick={handleCopy}
		onkeydown={(e) => {
			if (e.key === 'Enter' || e.key === ' ') {
				e.preventDefault();
				void handleCopy();
			}
		}}
	>
		{@html renderedHtml}
	</span>
{/if}
