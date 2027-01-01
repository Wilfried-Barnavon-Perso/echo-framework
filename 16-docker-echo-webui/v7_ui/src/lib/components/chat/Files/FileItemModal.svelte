<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import { getEchoToken } from '$lib/apis/echo';
	import { getFileById, getFileDataContent } from '$lib/apis/embeds';
	import { getFileContentUrl } from '$lib/apis/files';
	import Icon from '$lib/components/icons/Icon.svelte';
	import Loader from '$lib/components/common/Loader.svelte';
	import FilePreview from './FilePreview.svelte';

	const TRUNCATE_LIMIT = 10_000;

	let {
		show = $bindable(false),
		file = null,
		initialTab = 'content',
		onClose
	}: {
		show?: boolean;
		file?: { id?: string; name?: string; filename?: string; content_type?: string; content?: string } | null;
		initialTab?: 'content' | 'preview';
		onClose?: () => void;
	} = $props();

	let activeTab: 'content' | 'preview' = $state('content');
	let rawContent = $state('');
	let resolvedName = $state('');
	let resolvedMime = $state('');
	let showAll = $state(false);
	let loading = $state(false);
	let errorMsg = $state('');
	let loadSeq = 0;

	const isTruncated = $derived(!showAll && rawContent.length > TRUNCATE_LIMIT);
	const displayedContent = $derived(isTruncated ? rawContent.slice(0, TRUNCATE_LIMIT) : rawContent);

	$effect(() => {
		activeTab = initialTab;
	});

	$effect(() => {
		if (!show || !file) return;
		const seq = ++loadSeq;
		showAll = false;
		errorMsg = '';
		resolvedName = file.filename || file.name || file.id || '';
		resolvedMime = file.content_type || '';
		rawContent = file.content || '';

		if (!file.id || file.content) return;
		loading = true;
		const token = getEchoToken();
		void Promise.all([
			getFileById(token, file.id).catch(() => null),
			getFileDataContent(token, file.id).catch(() => null)
		])
			.then(([meta, data]) => {
				if (seq !== loadSeq) return;
				if (meta?.filename) resolvedName = meta.filename;
				if (meta?.meta?.content_type) resolvedMime = meta.meta.content_type;
				rawContent = data?.content ?? meta?.data?.content ?? '';
			})
			.catch((err) => {
				if (seq === loadSeq) errorMsg = err instanceof Error ? err.message : 'Unable to load file';
			})
			.finally(() => {
				if (seq === loadSeq) loading = false;
			});
	});

	function close(): void {
		show = false;
		onClose?.();
	}
</script>

{#if show && file}
	<div
		class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
		role="dialog"
		aria-modal="true"
		aria-label={resolvedName}
	>
		<div class="flex max-h-[88vh] w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-gray-200 bg-white shadow-xl dark:border-gray-800 dark:bg-gray-900">
			<div class="flex items-center justify-between gap-3 border-b border-gray-200 px-4 py-3 dark:border-gray-800">
				<div class="min-w-0 flex-1">
					<h3 class="truncate text-sm font-semibold text-gray-900 dark:text-gray-100">{resolvedName}</h3>
					{#if resolvedMime}
						<p class="truncate text-[11px] text-gray-500">{resolvedMime}</p>
					{/if}
				</div>
				<div class="flex shrink-0 items-center gap-1.5">
					{#if file.id}
						<a
							href={getFileContentUrl(file.id)}
							download={resolvedName}
							class="inline-flex items-center gap-1 rounded-lg border border-gray-300 px-2.5 py-1 text-xs font-medium hover:bg-gray-100 dark:border-gray-700 dark:hover:bg-gray-800"
						>
							<Icon name="download" className="size-3.5" />
							<span>{$i18n.t('echo.files.download', { defaultValue: 'Download' })}</span>
						</a>
					{/if}
					<button
						type="button"
						class="rounded-lg p-1.5 text-gray-500 hover:bg-gray-100 hover:text-gray-800 dark:hover:bg-gray-800 dark:hover:text-gray-100"
						onclick={close}
						aria-label="Close"
					>
						<Icon name="x" className="size-4" />
					</button>
				</div>
			</div>

			<div class="flex gap-1 border-b border-gray-200 px-4 py-2 text-xs dark:border-gray-800">
				<button
					type="button"
					class="rounded-md px-3 py-1 font-medium {activeTab === 'content' ? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900' : 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800'}"
					onclick={() => (activeTab = 'content')}
				>
					{$i18n.t('echo.files.tab_content', { defaultValue: 'Content' })}
				</button>
				<button
					type="button"
					class="rounded-md px-3 py-1 font-medium {activeTab === 'preview' ? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900' : 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800'}"
					onclick={() => (activeTab = 'preview')}
				>
					{$i18n.t('echo.files.tab_preview', { defaultValue: 'Preview' })}
				</button>
			</div>

			<div class="min-h-0 flex-1 overflow-auto p-4">
				{#if errorMsg}
					<div class="rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300">
						{errorMsg}
					</div>
				{:else if activeTab === 'content'}
					{#if loading}
						<div class="flex justify-center p-8">
							<Loader size="md" />
						</div>
					{:else if rawContent}
						<pre class="whitespace-pre-wrap break-words rounded-lg border border-gray-200 bg-gray-50 p-3 font-mono text-xs text-gray-800 dark:border-gray-800 dark:bg-gray-950 dark:text-gray-100">{displayedContent}</pre>
						{#if isTruncated}
							<div class="mt-2 flex items-center justify-between rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
								<span>Affichage tronqué à {TRUNCATE_LIMIT.toLocaleString()} caractères ({rawContent.length.toLocaleString()} au total).</span>
								<button
									type="button"
									class="rounded bg-amber-600 px-2.5 py-1 font-medium text-white hover:bg-amber-700"
									onclick={() => (showAll = true)}
								>
									{$i18n.t('echo.files.show_all', { defaultValue: 'Show all' })}
								</button>
							</div>
						{/if}
					{:else}
						<div class="text-xs text-gray-500">Aucun contenu textuel disponible.</div>
					{/if}
				{:else}
					<FilePreview
						fileId={file.id || ''}
						filename={resolvedName}
						contentType={resolvedMime}
						textContent={rawContent}
					/>
				{/if}
			</div>
		</div>
	</div>
{/if}
