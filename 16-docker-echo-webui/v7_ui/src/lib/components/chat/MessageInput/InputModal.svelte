<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		show = $bindable(false),
		value = $bindable(''),
		placeholder = '',
		onClose,
		onSubmit
	}: {
		show?: boolean;
		value?: string;
		placeholder?: string;
		onClose?: () => void;
		onSubmit?: (text: string) => void;
	} = $props();
</script>

{#if show}
	<div class="fixed inset-0 z-[140] flex items-center justify-center bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			class="flex h-[70vh] w-full max-w-3xl flex-col rounded-2xl border border-gray-200 bg-white p-4 shadow-2xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.composer.expanded_editor', { defaultValue: 'Expanded editor' })}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.common.close', { defaultValue: 'Close' })}
					onclick={() => {
						show = false;
						onClose?.();
					}}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			<textarea
				id="echo-composer-modal-textarea"
				name="echo-composer-modal-textarea"
				bind:value
				{placeholder}
				class="min-h-0 flex-1 resize-none rounded-xl border border-gray-200 bg-gray-50/60 p-3 text-sm text-gray-900 outline-hidden focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950/60 dark:text-gray-100"
			></textarea>

			<div class="mt-3 flex justify-end gap-2">
				<button
					type="button"
					onclick={() => {
						show = false;
						onClose?.();
					}}
					class="rounded-xl border border-gray-200 px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.common.close', { defaultValue: 'Close' })}
				</button>
				{#if onSubmit}
					<button
						type="button"
						disabled={!value.trim()}
						onclick={() => {
							show = false;
							onSubmit?.(value);
						}}
						class="rounded-xl bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-40 dark:bg-gray-100 dark:text-gray-900"
					>
						{$i18n.t('echo.side_chat.send', { defaultValue: 'Send' })}
					</button>
				{/if}
			</div>
		</div>
	</div>
{/if}
