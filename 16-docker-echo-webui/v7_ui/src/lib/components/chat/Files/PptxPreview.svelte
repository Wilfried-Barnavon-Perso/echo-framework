<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import DOMPurify from 'dompurify';
	import Loader from '$lib/components/common/Loader.svelte';
	import { pptxToSlides, type PptxSlide } from '$lib/utils/pptxToHtml';

	let {
		data = null
	}: {
		data?: ArrayBuffer | null;
	} = $props();

	let slides: PptxSlide[] = $state([]);
	let activeIndex = $state(0);
	let loading = $state(false);
	let errorMsg = $state('');
	let loadSeq = 0;

	const currentSlide = $derived(slides[activeIndex] ?? null);
	const currentSlideHtml = $derived.by(() => {
		if (!currentSlide) return '';
		return typeof window !== 'undefined'
			? DOMPurify.sanitize(currentSlide.html, {
					ALLOWED_URI_REGEXP: /^(?:data:image\/(?:png|jpeg|jpg|gif|webp|svg\+xml);base64,)/i
				})
			: currentSlide.html;
	});

	$effect(() => {
		const buffer = data;
		const seq = ++loadSeq;
		slides = [];
		activeIndex = 0;
		errorMsg = '';

		if (!buffer) return;
		loading = true;
		void pptxToSlides(buffer.slice(0))
			.then((parsed) => {
				if (seq === loadSeq) slides = parsed;
			})
			.catch((err) => {
				if (seq === loadSeq) {
					errorMsg = err instanceof Error ? err.message : 'PPTX preview failed';
				}
			})
			.finally(() => {
				if (seq === loadSeq) loading = false;
			});
	});
</script>

<div class="flex flex-col overflow-hidden rounded-lg border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-950">
	{#if errorMsg}
		<div class="m-3 rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300">
			{errorMsg}
		</div>
	{:else if loading}
		<div class="flex justify-center p-6">
			<Loader size="md" label="PPTX..." />
		</div>
	{:else if slides.length === 0}
		<div class="p-4 text-xs text-gray-500">Aucune diapositive trouvée.</div>
	{:else}
		<div class="flex items-center justify-between border-b border-gray-200 bg-gray-50 px-3 py-1.5 text-xs dark:border-gray-800 dark:bg-gray-900">
			<button
				type="button"
				disabled={activeIndex <= 0}
				class="rounded border border-gray-300 px-2 py-0.5 disabled:opacity-40 dark:border-gray-700"
				onclick={() => (activeIndex = Math.max(0, activeIndex - 1))}
			>
				‹
			</button>
			<span class="font-mono text-[11px]">{activeIndex + 1} / {slides.length}</span>
			<button
				type="button"
				disabled={activeIndex >= slides.length - 1}
				class="rounded border border-gray-300 px-2 py-0.5 disabled:opacity-40 dark:border-gray-700"
				onclick={() => (activeIndex = Math.min(slides.length - 1, activeIndex + 1))}
			>
				›
			</button>
		</div>
		<div class="prose prose-sm max-w-none p-5 dark:prose-invert">
			{@html currentSlideHtml}
		</div>
		{#if currentSlide?.notes}
			<div class="border-t border-gray-200 bg-gray-50 px-4 py-2 text-xs text-gray-600 dark:border-gray-800 dark:bg-gray-900 dark:text-gray-300">
				<strong class="font-medium">Notes:</strong>
				<p class="mt-0.5 whitespace-pre-wrap">{currentSlide.notes}</p>
			</div>
		{/if}
	{/if}
</div>
