<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { tick } from 'svelte';
	import * as FocusTrap from 'focus-trap';
	import i18n from '$lib/i18n';
	import { echoHostComponents } from '$lib/stores/echo/hostComponents';

	let {
		show = $bindable(false),
		title = '',
		message = '',
		cancelLabel,
		confirmLabel,
		input = false,
		inputPlaceholder = '',
		inputValue = $bindable(''),
		timeoutMs = null,
		scopedToContainer = false,
		closeOnOutsideClick = true,
		onConfirm = () => {},
		onCancel = () => {},
		children
	}: {
		show?: boolean;
		title?: string;
		message?: string;
		cancelLabel?: string;
		confirmLabel?: string;
		input?: boolean;
		inputPlaceholder?: string;
		inputValue?: string;
		timeoutMs?: number | null;
		scopedToContainer?: boolean;
		closeOnOutsideClick?: boolean;
		onConfirm?: (value: string) => void | Promise<void>;
		onCancel?: () => void;
		children?: Snippet;
	} = $props();

	let modalEl = $state<HTMLDivElement | null>(null);
	let dialogEl = $state<HTMLDivElement | null>(null);
	let remainingSeconds = $state<number | null>(null);
	let localInput = $state('');

	$effect(() => {
		if (!show) {
			remainingSeconds = null;
			return;
		}
		localInput = inputValue;
		let trap: FocusTrap.FocusTrap | null = null;
		let tickTimer: ReturnType<typeof setInterval> | null = null;
		let endTimer: ReturnType<typeof setTimeout> | null = null;

		if (typeof timeoutMs === 'number' && timeoutMs > 0) {
			remainingSeconds = Math.ceil(timeoutMs / 1000);
			tickTimer = setInterval(() => {
				remainingSeconds = remainingSeconds !== null && remainingSeconds > 0 ? remainingSeconds - 1 : 0;
			}, 1000);
			endTimer = setTimeout(() => {
				cancelHandler();
			}, timeoutMs);
		}

		tick().then(() => {
			if (!show) return;
			if (scopedToContainer) {
				dialogEl?.focus({ preventScroll: true });
			} else if (modalEl) {
				trap = FocusTrap.createFocusTrap(modalEl, { allowOutsideClick: true });
				trap.activate();
			}
		});

		return () => {
			if (tickTimer) clearInterval(tickTimer);
			if (endTimer) clearTimeout(endTimer);
			trap?.deactivate();
		};
	});

	async function confirmHandler() {
		inputValue = localInput;
		show = false;
		await tick();
		await onConfirm(localInput);
	}

	function cancelHandler() {
		show = false;
		onCancel();
	}

	function handleKeydown(event: KeyboardEvent) {
		if (event.key === 'Escape') {
			event.preventDefault();
			cancelHandler();
		} else if (event.key === 'Enter') {
			const target = event.target;
			if (target instanceof Element && target.closest('a, button, textarea')) return;
			event.preventDefault();
			void confirmHandler();
		}
	}
</script>

{#if show}
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div
		bind:this={modalEl}
		class={scopedToContainer
			? 'absolute inset-0 z-40 flex h-full w-full items-center justify-center bg-black/50 p-3'
			: 'fixed inset-0 z-50 flex h-screen w-full items-center justify-center bg-black/60 p-3'}
		onkeydown={handleKeydown}
		onmousedown={() => {
			if (closeOnOutsideClick) cancelHandler();
		}}
	>
		<div
			bind:this={dialogEl}
			role="dialog"
			aria-modal={scopedToContainer ? 'false' : 'true'}
			aria-label={title || $i18n.t('echo.confirm.title', { defaultValue: 'Confirm your action' })}
			tabindex="-1"
			class="w-full max-w-lg rounded-3xl border border-gray-200 bg-white p-5 shadow-2xl outline-hidden dark:border-gray-800 dark:bg-gray-950"
			onmousedown={(e) => e.stopPropagation()}
		>
			<div class="mb-2.5 text-sm font-medium text-gray-900 dark:text-gray-100">
				{title || $i18n.t('echo.confirm.title', { defaultValue: 'Confirm your action' })}
			</div>

			<div class="text-sm text-gray-600 dark:text-gray-300">
				{#if children}
					{@render children()}
				{:else if message}
					{@const MarkdownView = $echoHostComponents.Markdown}
					<div class="max-h-[55vh] overflow-y-auto pr-1">
						{#if MarkdownView}
							<MarkdownView id="confirm-dialog-md" content={message} />
						{:else}
							<div class="whitespace-pre-wrap break-words">{message}</div>
						{/if}
					</div>
				{:else}
					<p>{$i18n.t('echo.confirm.default_message', { defaultValue: 'Do you wish to continue?' })}</p>
				{/if}

				{#if input}
					<textarea
		id="echo-lib-components-chat-confirmdialog-1"
		name="echo-lib-components-chat-confirmdialog-1"
						bind:value={localInput}
						rows="3"
						placeholder={inputPlaceholder ||
							$i18n.t('echo.confirm.input_placeholder', { defaultValue: 'Enter your message' })}
						class="mt-2.5 w-full resize-none rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm outline-hidden dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100"
					></textarea>
				{/if}
			</div>

			<div class="mt-5 flex justify-end gap-2">
				<button
					type="button"
					class="h-8 rounded-lg bg-gray-100 px-3.5 text-xs text-gray-800 hover:bg-gray-200 dark:bg-gray-850 dark:text-gray-100"
					onclick={cancelHandler}
				>
					{cancelLabel ?? $i18n.t('echo.common.cancel')}
					{#if remainingSeconds !== null} ({remainingSeconds}s){/if}
				</button>
				<button
					type="button"
					class="h-8 rounded-lg bg-gray-900 px-3.5 text-xs text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900"
					onclick={() => confirmHandler()}
				>
					{confirmLabel ?? $i18n.t('echo.common.confirm')}
				</button>
			</div>
		</div>
	</div>
{/if}
