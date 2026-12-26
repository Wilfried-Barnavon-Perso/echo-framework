<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.24.1 -->
<script lang="ts">
	import { getContext, onDestroy, tick } from 'svelte';
	import {
		ECHO_DROPDOWN_CTX_KEY,
		echoPortal,
		positionFloatingElement,
		type EchoDropdownContext
	} from '$lib/utils/echo/portal';

	export let maxWidth: number | undefined = undefined;
	export let contentClass = '';

	const dropdownCtx = getContext<EchoDropdownContext | undefined>(ECHO_DROPDOWN_CTX_KEY);

	let open = false;
	let triggerEl: HTMLDivElement | undefined;
	let subContentEl: HTMLDivElement | undefined;
	let closeTimer: ReturnType<typeof setTimeout> | null = null;
	let layerActive = false;
	let unregisterContent: (() => void) | null = null;
	let resizeObserver: ResizeObserver | null = null;
	let listeningReposition = false;

	function clearCloseTimer(): void {
		if (closeTimer !== null) {
			clearTimeout(closeTimer);
			closeTimer = null;
		}
	}

	function openNow(): void {
		clearCloseTimer();
		open = true;
	}

	function scheduleClose(): void {
		clearCloseTimer();
		closeTimer = setTimeout(() => {
			open = false;
			closeTimer = null;
		}, 120);
	}

	function toggleClick(event: MouseEvent): void {
		event.stopPropagation();
		clearCloseTimer();
		open = !open;
	}

	function handleTriggerKeydown(event: KeyboardEvent): void {
		if (event.key === 'Enter' || event.key === ' ' || event.key === 'ArrowRight') {
			event.preventDefault();
			event.stopPropagation();
			openNow();
		} else if (event.key === 'ArrowLeft' || event.key === 'Escape') {
			event.preventDefault();
			event.stopPropagation();
			clearCloseTimer();
			open = false;
		}
	}

	function handleSubContentClick(event: MouseEvent): void {
		const target = event.target as HTMLElement | null;
		if (!target) {
			return;
		}
		if (
			target.closest('[role="menuitem"], button:not([disabled]), a[href]') &&
			!target.closest('[data-echo-submenu-trigger="true"]')
		) {
			clearCloseTimer();
			open = false;
			dropdownCtx?.notifyItemSelected();
		}
	}

	function updatePosition(): void {
		positionFloatingElement(triggerEl, subContentEl, {
			placement: 'right',
			align: 'start',
			offset: 4,
			zIndex: 100000
		});
	}

	function deactivateLayer(): void {
		if (!layerActive) {
			return;
		}
		layerActive = false;
		unregisterContent?.();
		unregisterContent = null;
		resizeObserver?.disconnect();
		resizeObserver = null;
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
		window.addEventListener('scroll', updatePosition, true);
		window.addEventListener('resize', updatePosition);
		listeningReposition = true;

		void tick().then(() => {
			if (!open || !subContentEl) {
				return;
			}
			unregisterContent?.();
			unregisterContent = dropdownCtx?.registerContentElement(subContentEl) ?? null;
			updatePosition();
			if (typeof ResizeObserver !== 'undefined') {
				resizeObserver?.disconnect();
				resizeObserver = new ResizeObserver(updatePosition);
				resizeObserver.observe(subContentEl);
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

	$: syncLayerState(open);

	onDestroy(() => {
		clearCloseTimer();
		deactivateLayer();
	});
</script>

<div
	role="presentation"
	class="relative"
	on:mouseenter={openNow}
	on:mouseleave={scheduleClose}
>
	<div
		bind:this={triggerEl}
		role="menuitem"
		tabindex="0"
		data-echo-submenu-trigger="true"
		aria-haspopup="menu"
		aria-expanded={open}
		on:click={toggleClick}
		on:keydown={handleTriggerKeydown}
	>
		<slot name="trigger" />
	</div>

	{#if open}
		<div
			bind:this={subContentEl}
			use:echoPortal
			role="menu"
			class="fixed rounded-2xl border border-gray-200/80 bg-white p-1.5 shadow-xl dark:border-gray-800 dark:bg-gray-950 {contentClass}"
			style={maxWidth ? 'max-width: ' + maxWidth + 'px; width: max-content;' : undefined}
			on:mouseenter={openNow}
			on:mouseleave={scheduleClose}
			on:click={handleSubContentClick}
		>
			<slot />
		</div>
	{/if}
</div>
