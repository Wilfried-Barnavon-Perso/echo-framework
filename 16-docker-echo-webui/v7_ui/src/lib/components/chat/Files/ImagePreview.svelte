<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import type { PanZoom } from 'panzoom';
	import { safeImageUrl } from '$lib/utils/safeImageUrl';

	let {
		src = '',
		alt = '',
		className = 'w-full overflow-hidden rounded-lg border border-gray-200 bg-gray-50 dark:border-gray-800 dark:bg-gray-950'
	}: {
		src?: string;
		alt?: string;
		className?: string;
	} = $props();

	let stageEl: HTMLDivElement | null = $state(null);
	let panzoomInstance: PanZoom | null = null;
	const safeSrc = $derived(safeImageUrl(src, true));

	$effect(() => {
		const el = stageEl;
		if (!el || !safeSrc) {
			panzoomInstance?.dispose();
			panzoomInstance = null;
			return;
		}
		let cancelled = false;
		void (async () => {
			const { default: panzoom } = await import('panzoom');
			if (cancelled || !stageEl) return;
			panzoomInstance?.dispose();
			panzoomInstance = panzoom(el, { maxZoom: 10, minZoom: 0.2, smoothScroll: false });
		})();
		return () => {
			cancelled = true;
			panzoomInstance?.dispose();
			panzoomInstance = null;
		};
	});

	function reset(): void {
		panzoomInstance?.moveTo(0, 0);
		panzoomInstance?.zoomAbs(0, 0, 1);
	}

	onDestroy(() => {
		panzoomInstance?.dispose();
		panzoomInstance = null;
	});
</script>

<div class="relative {className}">
	<div class="absolute right-2 top-2 z-10 flex gap-1 rounded-md border border-gray-200 bg-white/90 p-1 text-xs shadow-sm dark:border-gray-700 dark:bg-gray-900/90">
		<button type="button" class="rounded px-2 py-0.5 hover:bg-gray-100 dark:hover:bg-gray-800" onclick={reset}>1:1</button>
	</div>
	<div class="flex min-h-60 items-center justify-center overflow-hidden p-4">
		<div bind:this={stageEl} class="cursor-grab active:cursor-grabbing">
			<img src={safeSrc} {alt} class="max-h-[70vh] max-w-full object-contain" />
		</div>
	</div>
</div>
