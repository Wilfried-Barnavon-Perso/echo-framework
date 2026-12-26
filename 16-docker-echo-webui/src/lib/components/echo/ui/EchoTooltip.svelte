<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.24.1 -->
<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import {
		echoPortal,
		positionFloatingElement,
		registerEchoEscapeLayer
	} from '$lib/utils/echo/portal';

	export let content = '';
	export let placement: 'top' | 'bottom' | 'left' | 'right' = 'top';
	export let className = 'inline-flex';

	let open = false;
	let anchorEl: HTMLDivElement | undefined;
	let tooltipEl: HTMLSpanElement | undefined;
	let layerActive = false;
	let releaseEscape: (() => void) | null = null;
	let listeningReposition = false;

	function updatePosition(): void {
		positionFloatingElement(anchorEl, tooltipEl, {
			placement,
			align: 'center',
			offset: 6,
			zIndex: 100020
		});
	}

	function deactivateLayer(): void {
		if (!layerActive) {
			return;
		}
		layerActive = false;
		releaseEscape?.();
		releaseEscape = null;
		if (listeningReposition && typeof window !== 'undefined') {
			window.removeEventListener('scroll', updatePosition, true);
			window.removeEventListener('resize', updatePosition);
			listeningReposition = false;
		}
	}

	function activateLayer(): void {
		if (layerActive || typeof window === 'undefined') {
			return;
		}
		layerActive = true;
		releaseEscape = registerEchoEscapeLayer(() => {
			open = false;
		});
		window.addEventListener('scroll', updatePosition, true);
		window.addEventListener('resize', updatePosition);
		listeningReposition = true;

		void tick().then(() => {
			if (!open || !content || !tooltipEl) {
				return;
			}
			updatePosition();
		});
	}

	function syncLayerState(isVisible: boolean): void {
		if (isVisible) {
			activateLayer();
		} else {
			deactivateLayer();
		}
	}

	$: syncLayerState(open && Boolean(content));
	$: if (open && content && tooltipEl) {
		placement;
		updatePosition();
	}

	onDestroy(deactivateLayer);
</script>

<!-- Slot must remain a direct child of the root container to preserve selectors like [&>button]:flex. -->
<div
	bind:this={anchorEl}
	role="presentation"
	class="relative {className}"
	on:mouseenter={() => (open = true)}
	on:mouseleave={() => (open = false)}
	on:focusin={() => (open = true)}
	on:focusout={() => (open = false)}
>
	<slot />
	{#if open && content}
		<span
			bind:this={tooltipEl}
			use:echoPortal
			role="tooltip"
			class="pointer-events-none fixed whitespace-nowrap rounded-lg bg-gray-900 px-2 py-1 text-[11px] font-medium text-white shadow-md dark:bg-gray-800 dark:border dark:border-gray-700"
		>
			{content}
		</span>
	{/if}
</div>
