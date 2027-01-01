<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import type { PanZoom } from 'panzoom';
	import type { PDFDocumentProxy, RenderTask } from 'pdfjs-dist';
	import Loader from '$lib/components/common/Loader.svelte';
	import { clampDocumentTargetPage, normalizeDocumentTargetPage } from '$lib/utils/documentPreview';

	let {
		data = null,
		initialPage = 1,
		className = 'w-full overflow-hidden rounded-lg border border-gray-200 bg-gray-100 dark:border-gray-800 dark:bg-gray-950'
	}: {
		data?: ArrayBuffer | Uint8Array | null;
		initialPage?: number | string | null;
		className?: string;
	} = $props();

	let canvasEl: HTMLCanvasElement | null = $state(null);
	let stageEl: HTMLDivElement | null = $state(null);
	let pdfDoc: PDFDocumentProxy | null = null;
	let renderTask: RenderTask | null = null;
	let panzoomInstance: PanZoom | null = null;
	let currentPage = $state(1);
	let totalPages = $state(0);
	let scale = $state(1.25);
	let loading = $state(false);
	let errorMsg = $state('');
	let loadSeq = 0;

	async function renderPage(pageNum: number, zoom: number): Promise<void> {
		if (!pdfDoc || !canvasEl) return;
		renderTask?.cancel();
		const target = clampDocumentTargetPage(pageNum, pdfDoc.numPages);
		currentPage = target;
		try {
			const page = await pdfDoc.getPage(target);
			const viewport = page.getViewport({ scale: zoom });
			const ctx = canvasEl.getContext('2d');
			if (!ctx) return;
			canvasEl.width = Math.ceil(viewport.width);
			canvasEl.height = Math.ceil(viewport.height);
			renderTask = page.render({ canvasContext: ctx, canvas: canvasEl, viewport });
			await renderTask.promise;
		} catch (err) {
			if (err instanceof Error && err.name === 'RenderingCancelledException') return;
			errorMsg = err instanceof Error ? err.message : 'PDF render error';
		}
	}

	$effect(() => {
		const buffer = data;
		const reqPage = normalizeDocumentTargetPage(initialPage) ?? 1;
		const seq = ++loadSeq;
		errorMsg = '';

		if (!buffer) {
			totalPages = 0;
			void pdfDoc?.destroy();
			pdfDoc = null;
			return;
		}

		loading = true;
		void (async () => {
			try {
				const pdfjs = await import('pdfjs-dist');
				if (!pdfjs.GlobalWorkerOptions.workerSrc) {
					const workerMod = await import('pdfjs-dist/build/pdf.worker.min.mjs?url');
					pdfjs.GlobalWorkerOptions.workerSrc = workerMod.default;
				}
				const copy = buffer instanceof Uint8Array ? buffer.slice() : new Uint8Array(buffer.slice(0));
				const task = pdfjs.getDocument({ data: copy });
				const doc = await task.promise;
				if (seq !== loadSeq) {
					await doc.destroy();
					return;
				}
				await pdfDoc?.destroy();
				pdfDoc = doc;
				totalPages = doc.numPages;
				currentPage = clampDocumentTargetPage(reqPage, doc.numPages);
				await renderPage(currentPage, scale);
			} catch (err) {
				if (seq === loadSeq) {
					errorMsg = err instanceof Error ? err.message : 'Failed to load PDF';
				}
			} finally {
				if (seq === loadSeq) loading = false;
			}
		})();
	});

	$effect(() => {
		const el = stageEl;
		if (!el) return;
		let cancelled = false;
		void (async () => {
			const { default: panzoom } = await import('panzoom');
			if (cancelled || !stageEl) return;
			panzoomInstance?.dispose();
			panzoomInstance = panzoom(el, { maxZoom: 4, minZoom: 0.5, smoothScroll: false });
		})();
		return () => {
			cancelled = true;
			panzoomInstance?.dispose();
			panzoomInstance = null;
		};
	});

	function goToPage(next: number): void {
		void renderPage(next, scale);
	}

	function adjustScale(delta: number): void {
		const next = Math.max(0.5, Math.min(3, Math.round((scale + delta) * 100) / 100));
		scale = next;
		void renderPage(currentPage, next);
	}

	onDestroy(() => {
		renderTask?.cancel();
		panzoomInstance?.dispose();
		void pdfDoc?.destroy();
	});
</script>

<div class="flex flex-col {className}">
	<div class="flex flex-wrap items-center justify-between gap-2 border-b border-gray-200 bg-white px-3 py-1.5 text-xs dark:border-gray-800 dark:bg-gray-900">
		<div class="flex items-center gap-1.5">
			<button
				type="button"
				disabled={currentPage <= 1}
				class="rounded border border-gray-300 px-2 py-0.5 disabled:opacity-40 dark:border-gray-700"
				onclick={() => goToPage(currentPage - 1)}
			>
				‹
			</button>
			<span class="font-mono text-[11px]">{currentPage} / {totalPages || 1}</span>
			<button
				type="button"
				disabled={currentPage >= totalPages}
				class="rounded border border-gray-300 px-2 py-0.5 disabled:opacity-40 dark:border-gray-700"
				onclick={() => goToPage(currentPage + 1)}
			>
				›
			</button>
		</div>
		<div class="flex items-center gap-1">
			<button type="button" class="rounded border border-gray-300 px-2 py-0.5 dark:border-gray-700" onclick={() => adjustScale(-0.25)}>−</button>
			<span class="w-12 text-center font-mono text-[11px]">{Math.round(scale * 100)}%</span>
			<button type="button" class="rounded border border-gray-300 px-2 py-0.5 dark:border-gray-700" onclick={() => adjustScale(0.25)}>+</button>
		</div>
	</div>

	<div class="relative flex min-h-72 flex-1 items-start justify-center overflow-auto p-4">
		{#if errorMsg}
			<div class="rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300">
				{errorMsg}
			</div>
		{:else if loading}
			<Loader size="md" label="PDF..." />
		{:else}
			<div bind:this={stageEl} class="cursor-grab active:cursor-grabbing">
				<canvas bind:this={canvasEl} class="shadow-md"></canvas>
			</div>
		{/if}
	</div>
</div>
