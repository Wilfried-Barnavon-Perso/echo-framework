<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import DOMPurify from 'dompurify';
	import Loader from '$lib/components/common/Loader.svelte';
	import { docxArrayBufferToHtml } from '$lib/utils/docxToHtml';

	let {
		data = null
	}: {
		data?: ArrayBuffer | null;
	} = $props();

	let loading = $state(false);
	let errorMsg = $state('');
	let sanitizedHtml = $state('');
	let loadSeq = 0;

	$effect(() => {
		const buffer = data;
		const seq = ++loadSeq;
		errorMsg = '';
		sanitizedHtml = '';

		if (!buffer) return;
		loading = true;
		void (async () => {
			try {
				const { renderAsync } = await import('docx-preview');
				const staging = document.createElement('div');
				await renderAsync(buffer.slice(0), staging, undefined, {
					inWrapper: true,
					ignoreLastRenderedPageBreak: true,
					useBase64URL: true
				});
				if (seq !== loadSeq) return;
				sanitizedHtml = DOMPurify.sanitize(staging.innerHTML, {
					ADD_TAGS: ['style'],
					FORBID_TAGS: ['script', 'iframe', 'object', 'embed'],
					FORBID_ATTR: ['onerror', 'onload', 'onclick', 'onmouseover'],
					ALLOWED_URI_REGEXP: /^(?:(?:https?|mailto|tel):|data:image\/(?:png|jpeg|jpg|gif|webp);base64,)/i
				});
			} catch {
				try {
					const fallback = await docxArrayBufferToHtml(buffer.slice(0));
					if (seq === loadSeq) sanitizedHtml = fallback.html;
				} catch (err) {
					if (seq === loadSeq) {
						errorMsg = err instanceof Error ? err.message : 'DOCX preview failed';
					}
				}
			} finally {
				if (seq === loadSeq) loading = false;
			}
		})();
	});
</script>

<div class="min-h-60 overflow-auto rounded-lg border border-gray-200 bg-white p-4 text-sm text-gray-900 dark:border-gray-800 dark:bg-gray-950 dark:text-gray-100">
	{#if errorMsg}
		<div class="rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300">
			{errorMsg}
		</div>
	{:else if loading}
		<div class="flex justify-center p-6">
			<Loader size="md" label="DOCX..." />
		</div>
	{:else if sanitizedHtml}
		<div class="echo-docx-preview max-w-none">{@html sanitizedHtml}</div>
	{/if}
</div>
