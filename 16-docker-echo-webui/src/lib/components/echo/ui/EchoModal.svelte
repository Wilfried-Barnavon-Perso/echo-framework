<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.24.1 -->
<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { echoPortal, lockEchoBodyScroll, registerEchoEscapeLayer } from '$lib/utils/echo/portal';

	export let show = false;
	export let size: 'xs' | 'sm' | 'md' | 'lg' | 'xl' | string = 'md';
	export let ariaLabel = '';
	export let onRequestClose: (() => void) | undefined = undefined;

	const SIZE_CLASSES: Record<string, string> = {
		xs: 'max-w-xs',
		sm: 'max-w-md',
		md: 'max-w-lg',
		lg: 'max-w-2xl',
		xl: 'max-w-4xl'
	};

	const FOCUSABLE_SELECTOR =
		'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

	$: sizeClass = SIZE_CLASSES[size] ?? 'max-w-lg';

	let dialogEl: HTMLDivElement | undefined;
	let layerActive = false;
	let releaseEscape: (() => void) | null = null;
	let releaseScroll: (() => void) | null = null;
	let previousFocus: HTMLElement | null = null;

	function requestClose(): void {
		if (onRequestClose) {
			onRequestClose();
			return;
		}
		show = false;
	}

	function handleBackdropClick(event: MouseEvent): void {
		if (event.target === event.currentTarget) {
			requestClose();
		}
	}

	function deactivateLayer(): void {
		if (!layerActive) {
			return;
		}
		layerActive = false;
		releaseEscape?.();
		releaseEscape = null;
		releaseScroll?.();
		releaseScroll = null;
		const toRestore = previousFocus;
		previousFocus = null;
		if (toRestore && toRestore.isConnected) {
			toRestore.focus();
		}
	}

	function activateLayer(): void {
		if (layerActive || typeof document === 'undefined') {
			return;
		}
		layerActive = true;
		previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
		releaseEscape = registerEchoEscapeLayer(requestClose);
		releaseScroll = lockEchoBodyScroll();
		void tick().then(() => {
			if (!show || !dialogEl) {
				return;
			}
			if (!dialogEl.contains(document.activeElement)) {
				const firstFocusable = dialogEl.querySelector<HTMLElement>(FOCUSABLE_SELECTOR);
				(firstFocusable ?? dialogEl).focus();
			}
		});
	}

	function syncLayerState(isOpen: boolean): void {
		if (isOpen) {
			activateLayer();
		} else {
			deactivateLayer();
		}
	}

	$: syncLayerState(show);

	onDestroy(deactivateLayer);
</script>

{#if show}
	<div
		use:echoPortal
		role="presentation"
		class="fixed inset-0 z-[10010] flex items-center justify-center bg-black/60 backdrop-blur-[1px] p-4 overflow-y-auto"
		on:click={handleBackdropClick}
	>
		<div
			bind:this={dialogEl}
			role="dialog"
			tabindex="-1"
			aria-modal="true"
			aria-label={ariaLabel || undefined}
			class="relative w-full {sizeClass} max-h-[90vh] overflow-y-auto rounded-2xl bg-white dark:bg-gray-900 text-gray-900 dark:text-gray-100 border border-gray-200/80 dark:border-gray-800 shadow-2xl"
		>
			<slot />
		</div>
	</div>
{/if}
