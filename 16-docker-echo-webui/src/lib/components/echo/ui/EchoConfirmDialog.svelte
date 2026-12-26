<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.24.1 -->
<script lang="ts">
	import { createEventDispatcher, getContext, onDestroy, tick } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { echoPortal, lockEchoBodyScroll, registerEchoEscapeLayer } from '$lib/utils/echo/portal';

	export let show = false;
	export let title = '';
	export let message = '';
	export let confirmLabel = '';
	export let cancelLabel = '';

	const i18n = getContext<Writable<i18nType> | undefined>('i18n');
	const dispatch = createEventDispatcher<{ confirm: void; cancel: void }>();

	$: confirmText = confirmLabel || ($i18n ? $i18n.t('echo.common.confirm') : 'Confirm');
	$: cancelText = cancelLabel || ($i18n ? $i18n.t('echo.common.cancel') : 'Cancel');

	let dialogEl: HTMLDivElement | undefined;
	let confirmBtnEl: HTMLButtonElement | undefined;
	let layerActive = false;
	let releaseEscape: (() => void) | null = null;
	let releaseScroll: (() => void) | null = null;
	let previousFocus: HTMLElement | null = null;

	function handleCancel(): void {
		show = false;
		dispatch('cancel');
	}

	function handleConfirm(): void {
		show = false;
		dispatch('confirm');
	}

	function handleBackdropClick(event: MouseEvent): void {
		if (event.target === event.currentTarget) {
			handleCancel();
		}
	}

	function handleDialogKeydown(event: KeyboardEvent): void {
		if (
			!show ||
			event.key !== 'Enter' ||
			event.isComposing ||
			event.shiftKey ||
			event.ctrlKey ||
			event.altKey ||
			event.metaKey ||
			event.defaultPrevented
		) {
			return;
		}
		const target = event.target as HTMLElement | null;
		if (
			target instanceof HTMLTextAreaElement ||
			target instanceof HTMLSelectElement ||
			target instanceof HTMLAnchorElement ||
			target?.isContentEditable ||
			(target instanceof HTMLButtonElement && target !== confirmBtnEl)
		) {
			return;
		}
		event.preventDefault();
		event.stopPropagation();
		handleConfirm();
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
		releaseEscape = registerEchoEscapeLayer(handleCancel);
		releaseScroll = lockEchoBodyScroll();
		void tick().then(() => {
			if (!show || !dialogEl) {
				return;
			}
			if (!dialogEl.contains(document.activeElement)) {
				const firstInput = dialogEl.querySelector<HTMLElement>(
					'input:not([disabled]), textarea:not([disabled]), select:not([disabled])'
				);
				(firstInput ?? confirmBtnEl ?? dialogEl).focus();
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
		class="fixed inset-0 z-[100010] flex items-center justify-center bg-black/60 backdrop-blur-[1px] p-4 overflow-y-auto"
		on:click={handleBackdropClick}
	>
		<div
			bind:this={dialogEl}
			role="alertdialog"
			tabindex="-1"
			aria-modal="true"
			aria-label={title || undefined}
			class="relative w-full max-w-md rounded-2xl border border-gray-200/80 bg-white p-5 text-gray-900 shadow-2xl dark:border-gray-800 dark:bg-gray-900 dark:text-gray-100"
			on:keydown={handleDialogKeydown}
		>
			{#if title}
				<h3 class="mb-2 text-base font-semibold text-gray-900 dark:text-gray-100">
					{title}
				</h3>
			{/if}

			<div class="mb-4">
				<slot>
					<p class="text-sm text-gray-600 dark:text-gray-300 whitespace-pre-line">{message}</p>
				</slot>
			</div>

			<div class="flex items-center justify-end gap-2">
				<button
					type="button"
					class="rounded-xl border border-gray-200 bg-white px-3.5 py-2 text-xs font-medium text-gray-700 transition hover:bg-gray-50 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-200 dark:hover:bg-gray-750"
					on:click={handleCancel}
				>
					{cancelText}
				</button>
				<button
					bind:this={confirmBtnEl}
					type="button"
					class="rounded-xl bg-gray-900 px-3.5 py-2 text-xs font-medium text-white transition hover:bg-gray-800 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
					on:click={handleConfirm}
				>
					{confirmText}
				</button>
			</div>
		</div>
	</div>
{/if}
