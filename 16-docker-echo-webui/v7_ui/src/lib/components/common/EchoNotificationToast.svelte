<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import Icon from '$lib/components/icons/Icon.svelte';

	type ToastTone = 'info' | 'success' | 'warning' | 'error';

	let {
		title = '',
		message = '',
		tone = 'info',
		onClose,
		onClick
	}: {
		title?: string;
		message?: string;
		tone?: ToastTone;
		onClose?: () => void;
		onClick?: () => void;
	} = $props();

	const TONE_STYLES: Record<ToastTone, string> = {
		info: 'border-sky-200 bg-white text-gray-900 dark:border-sky-900/60 dark:bg-gray-900 dark:text-gray-100',
		success: 'border-emerald-200 bg-white text-gray-900 dark:border-emerald-900/60 dark:bg-gray-900 dark:text-gray-100',
		warning: 'border-amber-200 bg-white text-gray-900 dark:border-amber-900/60 dark:bg-gray-900 dark:text-gray-100',
		error: 'border-red-200 bg-white text-gray-900 dark:border-red-900/60 dark:bg-gray-900 dark:text-gray-100'
	};
</script>

<div
	role="status"
	aria-live="polite"
	class="flex w-full max-w-sm items-start gap-2.5 rounded-xl border px-3.5 py-2.5 shadow-lg {TONE_STYLES[tone]}"
>
	<div class="mt-0.5 shrink-0 text-gray-500 dark:text-gray-400">
		<Icon name="bell" className="size-4" />
	</div>
	<div class="min-w-0 flex-1">
		{#if onClick}
			<button type="button" onclick={onClick} class="w-full text-left">
				{#if title}<div class="truncate text-xs font-semibold">{title}</div>{/if}
				{#if message}<div class="line-clamp-2 text-[11px] text-gray-500 dark:text-gray-400">{message}</div>{/if}
			</button>
		{:else}
			{#if title}<div class="truncate text-xs font-semibold">{title}</div>{/if}
			{#if message}<div class="line-clamp-2 text-[11px] text-gray-500 dark:text-gray-400">{message}</div>{/if}
		{/if}
	</div>
	{#if onClose}
		<button
			type="button"
			onclick={onClose}
			aria-label="Close"
			class="rounded p-0.5 text-gray-400 hover:bg-gray-100 hover:text-gray-600 dark:hover:bg-gray-800"
		>
			<Icon name="x" className="size-3.5" />
		</button>
	{/if}
</div>
