<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import EchoIcon from '$lib/components/echo/ui/EchoIcon.svelte';

	export let enabled = false;
	export let disabled = false;
	export let onToggle: (() => Promise<void> | void) | null = null;

	const i18n: Writable<i18nType> = getContext('i18n');
</script>

<button
	type="button"
	title={enabled
		? $i18n.t('echo.desktop.clipboard_on_tooltip')
		: $i18n.t('echo.desktop.clipboard_off_tooltip')}
	aria-label={enabled
		? $i18n.t('echo.desktop.clipboard_on_tooltip')
		: $i18n.t('echo.desktop.clipboard_off_tooltip')}
	aria-pressed={enabled}
	{disabled}
	on:click={() => onToggle?.()}
	class="inline-flex h-6 items-center gap-1 rounded-md border px-1.5 text-[11px] font-medium transition disabled:opacity-40 disabled:cursor-not-allowed {enabled
		? 'border-blue-500/30 bg-blue-500/10 text-blue-700 dark:text-blue-300'
		: 'border-gray-200 dark:border-gray-700 bg-white/80 dark:bg-gray-800/80 text-gray-600 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white'}"
>
	<EchoIcon name="copy" size={12} />
	<span>{$i18n.t('echo.desktop.clipboard_label')}</span>
	<span
		class="rounded px-1 py-0 text-[9px] font-semibold uppercase {enabled
			? 'bg-blue-500/20 text-blue-700 dark:text-blue-200'
			: 'bg-gray-200/80 text-gray-500 dark:bg-gray-700 dark:text-gray-400'}"
	>
		{enabled ? 'ON' : 'OFF'}
	</span>
</button>
