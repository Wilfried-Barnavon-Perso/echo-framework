<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { getEchoToken } from '$lib/apis/echo';
	import { getFileOfficePreview } from '$lib/apis/embeds';
	import { getFileBlob, getFileContentUrl } from '$lib/apis/files';
	import Loader from '$lib/components/common/Loader.svelte';
	import FullHeightIframe from '$lib/components/common/FullHeightIframe.svelte';
	import SvgPanZoom from '$lib/components/chat/Messages/CodeBlock/SvgPanZoom.svelte';
	import { resolveFilePreviewKind } from '$lib/utils/documentPreview';
	import PDFViewer from './PDFViewer.svelte';
	import DocxPreview from './DocxPreview.svelte';
	import PptxPreview from './PptxPreview.svelte';
	import ImagePreview from './ImagePreview.svelte';
	import MarkdownDocument from './MarkdownDocument.svelte';
	import JsonTreeView from './JsonTreeView.svelte';
	import NotebookView from './NotebookView.svelte';

	let {
		fileId = '',
		filename = '',
		contentType = '',
		textContent = '',
		initialPage = 1
	}: {
		fileId?: string;
		filename?: string;
		contentType?: string;
		textContent?: string;
		initialPage?: number | string | null;
	} = $props();

	const kind = $derived(resolveFilePreviewKind(filename, contentType));
	let loading = $state(false);
	let errorMsg = $state('');
	let binaryBuffer: ArrayBuffer | null = $state(null);
	let blobUrl = $state('');
	let fetchedText = $state('');
	let officeMarkdown = $state('');
	let loadSeq = 0;

	function revokeBlob(): void {
		if (blobUrl) {
			URL.revokeObjectURL(blobUrl);
			blobUrl = '';
		}
	}

	const effectiveText = $derived(textContent || fetchedText);

	$effect(() => {
		const id = fileId;
		const previewKind = kind;
		const seq = ++loadSeq;
		errorMsg = '';
		binaryBuffer = null;
		fetchedText = '';
		officeMarkdown = '';
		revokeBlob();

		if (!id) return;
		const token = getEchoToken();

		if (previewKind === 'office') {
			loading = true;
			void getFileOfficePreview(token, id)
				.then((res) => {
					if (seq === loadSeq) officeMarkdown = res.markdown || '';
				})
				.catch((err) => {
					if (seq === loadSeq) errorMsg = err instanceof Error ? err.message : 'Preview unavailable';
				})
				.finally(() => {
					if (seq === loadSeq) loading = false;
				});
			return;
		}

		if (['pdf', 'docx', 'pptx', 'image', 'audio', 'video'].includes(previewKind)) {
			loading = true;
			void getFileBlob(token, id)
				.then(async (blob) => {
					if (seq !== loadSeq) return;
					if (previewKind === 'pdf' || previewKind === 'docx' || previewKind === 'pptx') {
						binaryBuffer = await blob.arrayBuffer();
					} else {
						blobUrl = URL.createObjectURL(blob);
					}
				})
				.catch((err) => {
					if (seq === loadSeq) errorMsg = err instanceof Error ? err.message : 'Failed to load file';
				})
				.finally(() => {
					if (seq === loadSeq) loading = false;
				});
			return;
		}

		if (!textContent && ['markdown', 'html', 'svg', 'json', 'notebook', 'text'].includes(previewKind)) {
			loading = true;
			void getFileBlob(token, id)
				.then(async (blob) => {
					if (seq === loadSeq) fetchedText = await blob.text();
				})
				.catch((err) => {
					if (seq === loadSeq) errorMsg = err instanceof Error ? err.message : 'Failed to load text';
				})
				.finally(() => {
					if (seq === loadSeq) loading = false;
				});
		}
	});

	onDestroy(() => {
		revokeBlob();
	});
</script>

<div class="w-full">
	{#if errorMsg}
		<div class="rounded-lg border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300">
			{errorMsg}
		</div>
	{:else if loading}
		<div class="flex justify-center p-8">
			<Loader size="md" label={filename} />
		</div>
	{:else if kind === 'pdf'}
		<PDFViewer data={binaryBuffer} {initialPage} />
	{:else if kind === 'docx'}
		<DocxPreview data={binaryBuffer} />
	{:else if kind === 'pptx'}
		<PptxPreview data={binaryBuffer} />
	{:else if kind === 'office'}
		<MarkdownDocument id={`office-${fileId}`} content={officeMarkdown} />
	{:else if kind === 'image'}
		<ImagePreview src={blobUrl || (fileId ? getFileContentUrl(fileId) : '')} alt={filename} />
	{:else if kind === 'svg'}
		<SvgPanZoom svg={effectiveText} />
	{:else if kind === 'html'}
		<FullHeightIframe src={effectiveText} title={filename || 'HTML Preview'} />
	{:else if kind === 'markdown'}
		<MarkdownDocument id={`file-md-${fileId}`} content={effectiveText} />
	{:else if kind === 'json'}
		<div class="max-h-[70vh] overflow-auto rounded-lg border border-gray-200 bg-white p-3 dark:border-gray-800 dark:bg-gray-950">
			<JsonTreeView data={effectiveText} />
		</div>
	{:else if kind === 'notebook'}
		<NotebookView content={effectiveText} />
	{:else if kind === 'audio'}
		<audio controls src={blobUrl || (fileId ? getFileContentUrl(fileId) : '')} class="w-full"></audio>
	{:else if kind === 'video'}
		<video controls src={blobUrl || (fileId ? getFileContentUrl(fileId) : '')} class="max-h-[70vh] w-full rounded-lg">
			<track kind="captions" />
		</video>
	{:else if kind === 'text'}
		<pre class="max-h-[70vh] overflow-auto rounded-lg border border-gray-200 bg-gray-50 p-3 font-mono text-xs text-gray-800 dark:border-gray-800 dark:bg-gray-900 dark:text-gray-100">{effectiveText}</pre>
	{:else}
		<div class="rounded-lg border border-gray-200 bg-gray-50 p-4 text-xs text-gray-600 dark:border-gray-800 dark:bg-gray-900 dark:text-gray-300">
			Aperçu non disponible pour ce type de fichier ({filename || contentType || 'binary'}).
		</div>
	{/if}
</div>
