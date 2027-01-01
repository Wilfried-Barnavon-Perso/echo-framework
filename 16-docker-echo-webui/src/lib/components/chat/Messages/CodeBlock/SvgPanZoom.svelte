<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import type { PanZoom } from 'panzoom';
	import Icon from '$lib/components/icons/Icon.svelte';
	import { copyToClipboard } from '$lib/utils';

	let {
		svg = '',
		content = '',
		className = 'w-full overflow-hidden rounded-lg border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-950'
	}: {
		svg?: string;
		content?: string;
		className?: string;
	} = $props();

	let stageEl: HTMLDivElement | null = $state(null);
	let panzoomInstance: PanZoom | null = null;
	let copied = $state(false);
	let svgSource = $derived(svg || content || '');

	$effect(() => {
		const el = stageEl;
		const hasSvg = Boolean(svgSource);
		if (!el || !hasSvg) {
			panzoomInstance?.dispose();
			panzoomInstance = null;
			return;
		}
		let cancelled = false;
		void (async () => {
			const { default: panzoom } = await import('panzoom');
			if (cancelled || !stageEl) return;
			panzoomInstance?.dispose();
			panzoomInstance = panzoom(el, {
				maxZoom: 8,
				minZoom: 0.25,
				smoothScroll: false
			});
		})();
		return () => {
			cancelled = true;
			panzoomInstance?.dispose();
			panzoomInstance = null;
		};
	});

	function zoomBy(factor: number): void {
		if (!panzoomInstance || !stageEl) return;
		const rect = stageEl.getBoundingClientRect();
		panzoomInstance.zoomTo(rect.width / 2, rect.height / 2, factor);
	}

	function resetView(): void {
		panzoomInstance?.moveTo(0, 0);
		panzoomInstance?.zoomAbs(0, 0, 1);
	}

	async function handleCopy(): Promise<void> {
		if (!svgSource) return;
		const ok = await copyToClipboard(svgSource);
		if (ok) {
			copied = true;
			setTimeout(() => (copied = false), 1500);
		}
	}

	onDestroy(() => {
		panzoomInstance?.dispose();
		panzoomInstance = null;
	});
</script>

<div class="relative {className}">
	<div class="absolute right-2 top-2 z-10 flex items-center gap-1 rounded-md border border-gray-200 bg-white/90 p-1 shadow-sm backdrop-blur dark:border-gray-700 dark:bg-gray-900/90">
		<button type="button" class="rounded px-1.5 py-0.5 text-xs hover:bg-gray-100 dark:hover:bg-gray-800" onclick={() => zoomBy(1.25)} aria-label="Zoom in">+</button>
		<button type="button" class="rounded px-1.5 py-0.5 text-xs hover:bg-gray-100 dark:hover:bg-gray-800" onclick={() => zoomBy(0.8)} aria-label="Zoom out">−</button>
		<button type="button" class="rounded px-1.5 py-0.5 text-xs hover:bg-gray-100 dark:hover:bg-gray-800" onclick={resetView} aria-label="Reset zoom">1:1</button>
		<button type="button" class="rounded p-1 hover:bg-gray-100 dark:hover:bg-gray-800" onclick={handleCopy} aria-label="Copy SVG">
			<Icon name={copied ? 'check' : 'copy'} className="size-3.5" />
		</button>
	</div>
	<div class="min-h-40 overflow-hidden p-3">
		<div bind:this={stageEl} class="flex cursor-grab items-center justify-center active:cursor-grabbing">
			{@html svgSource}
		</div>
	</div>
</div>
