<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.24.1 -->
<script lang="ts">
	import { onDestroy, setContext, tick } from 'svelte';
	import {
		ECHO_DROPDOWN_CTX_KEY,
		echoPortal,
		positionFloatingElement,
		registerEchoEscapeLayer,
		type EchoDropdownContext
	} from '$lib/utils/echo/portal';

	export let show = false;
	export let align: 'start' | 'end' = 'start';
	export let sideOffset = 4;
	export let closeOnSelect = true;
	export let onOpenChange: ((open: boolean) => void) | undefined = undefined;

	let rootEl: HTMLDivElement | undefined;
	let triggerEl: HTMLDivElement | undefined;
	let contentEl: HTMLDivElement | undefined;

	const registeredSubElements = new Set<HTMLElement>();

	let layerActive = false;
	let releaseEscape: (() => void) | null = null;
	let resizeObserver: ResizeObserver | null = null;
	let listeningReposition = false;

	function setOpen(next: boolean): void {
		show = next;
		onOpenChange?.(next);
	}

	setContext<EchoDropdownContext>(ECHO_DROPDOWN_CTX_KEY, {
		registerContentElement(el: HTMLElement) {
			registeredSubElements.add(el);
			return () => {
				registeredSubElements.delete(el);
			};
		},
		notifyItemSelected() {
			if (closeOnSelect) {
				setOpen(false);
			}
		}
	});

	function updatePosition(): void {
		positionFloatingElement(triggerEl ?? rootEl, contentEl, {
			placement: 'bottom',
			align,
			offset: sideOffset,
			zIndex: 10020
		});
	}

	function eventInsideEl(path: EventTarget[], target: Node | null, el: HTMLElement | undefined): boolean {
		if (!el) {
			return false;
		}
		return path.includes(el) || (target !== null && el.contains(target));
	}

	function handleWindowClick(event: MouseEvent): void {
		if (!show) {
			return;
		}
		const path = event.composedPath();
		const target = event.target as Node | null;
		if (eventInsideEl(path, target, rootEl) || eventInsideEl(path, target, contentEl)) {
			return;
		}
		for (const subEl of registeredSubElements) {
			if (eventInsideEl(path, target, subEl)) {
				return;
			}
		}
		setOpen(false);
	}

	function handleTriggerKeydown(event: KeyboardEvent): void {
		if (event.key === 'Enter' || event.key === ' ') {
			event.preventDefault();
			setOpen(!show);
		}
	}

	function handleContentClick(event: MouseEvent): void {
		if (!closeOnSelect) {
			return;
		}
		const target = event.target as HTMLElement | null;
		if (!target) {
			return;
		}
		// Keep dropdown open when activating a nested submenu trigger.
		if (
			target.closest('[role="menuitem"]') &&
			!target.closest('[data-echo-submenu-trigger="true"]')
		) {
			setOpen(false);
		}
	}

	function deactivateLayer(): void {
		if (!layerActive) {
			return;
		}
		layerActive = false;
		releaseEscape?.();
		releaseEscape = null;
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
		releaseEscape = registerEchoEscapeLayer(() => setOpen(false));
		window.addEventListener('scroll', updatePosition, true);
		window.addEventListener('resize', updatePosition);
		listeningReposition = true;

		void tick().then(() => {
			if (!show || !contentEl) {
				return;
			}
			updatePosition();
			if (typeof ResizeObserver !== 'undefined') {
				resizeObserver?.disconnect();
				resizeObserver = new ResizeObserver(updatePosition);
				resizeObserver.observe(contentEl);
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
	$: if (show && contentEl) {
		align;
		sideOffset;
		updatePosition();
	}

	onDestroy(deactivateLayer);
</script>

<svelte:window on:click={handleWindowClick} />

<div bind:this={rootEl} class="relative inline-flex">
	<div
		bind:this={triggerEl}
		role="presentation"
		class="inline-flex"
		on:click={() => setOpen(!show)}
		on:keydown={handleTriggerKeydown}
	>
		<slot />
	</div>

	{#if show}
		<div
			bind:this={contentEl}
			use:echoPortal
			role="presentation"
			class="fixed"
			on:click={handleContentClick}
		>
			<slot name="content" />
		</div>
	{/if}
</div>
