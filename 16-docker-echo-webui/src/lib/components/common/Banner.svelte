<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Banner } from '$lib/types';
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	const TYPE_CLASSES: Record<string, string> = {
		warning: 'bg-amber-50 text-amber-900 border-amber-200 dark:bg-amber-950/60 dark:text-amber-200 dark:border-amber-800',
		error: 'bg-red-50 text-red-900 border-red-200 dark:bg-red-950/60 dark:text-red-200 dark:border-red-800',
		success: 'bg-emerald-50 text-emerald-900 border-emerald-200 dark:bg-emerald-950/60 dark:text-emerald-200 dark:border-emerald-800',
		info: 'bg-sky-50 text-sky-900 border-sky-200 dark:bg-sky-950/60 dark:text-sky-200 dark:border-sky-800'
	};

	let {
		banner,
		onDismiss
	}: {
		banner: Banner;
		onDismiss?: (id: string) => void;
	} = $props();

	let dismissed = $state(false);
	const toneClass = $derived(TYPE_CLASSES[banner.type] ?? TYPE_CLASSES.info);
</script>

{#if !dismissed}
	<div
		class="flex items-center justify-between gap-3 border-b px-4 py-2 text-xs {toneClass}"
		role="status"
	>
		<div class="min-w-0 flex-1">
			{#if banner.title}<strong class="mr-1.5 font-semibold">{banner.title}</strong>{/if}
			<span>{banner.content}</span>
		</div>
		{#if banner.dismissible !== false}
			<button
				type="button"
				class="rounded px-1.5 py-0.5 font-medium opacity-75 hover:opacity-100"
				aria-label={$i18n.t('echo.shell.common.dismiss')}
				onclick={() => {
					dismissed = true;
					onDismiss?.(banner.id);
				}}
			>
				×
			</button>
		{/if}
	</div>
{/if}
