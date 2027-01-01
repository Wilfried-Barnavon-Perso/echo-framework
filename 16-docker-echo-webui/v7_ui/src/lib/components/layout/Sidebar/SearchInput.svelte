<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		value = $bindable(''),
		placeholder = '',
		onInput,
		onOpenModal
	}: {
		value?: string;
		placeholder?: string;
		onInput?: (next: string) => void;
		onOpenModal?: () => void;
	} = $props();
</script>

<div class="relative flex items-center px-2 py-1">
	<Icon name="search" className="pointer-events-none absolute left-4 size-3.5 text-gray-400" />
	<input
		id="echo-lib-components-layout-sidebar-searchinput-1"
		name="echo-lib-components-layout-sidebar-searchinput-1"
		type="search"
		bind:value
		oninput={() => onInput?.(value)}
		onkeydown={(e) => {
			if (e.key === 'Enter' && onOpenModal) {
				e.preventDefault();
				onOpenModal();
			}
		}}
		placeholder={placeholder || $i18n.t('echo.shell.sidebar.search_placeholder')}
		class="w-full rounded-lg border border-gray-200 bg-gray-50 py-1.5 pl-7 pr-7 text-xs text-gray-900 outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-800/80 dark:text-gray-100"
	/>
	{#if value}
		<button
			type="button"
			aria-label={$i18n.t('echo.shell.common.dismiss')}
			onclick={() => {
				value = '';
				onInput?.('');
			}}
			class="absolute right-3.5 rounded p-0.5 text-gray-400 hover:text-gray-700 dark:hover:text-gray-200"
		>
			<Icon name="x" className="size-3" />
		</button>
	{/if}
</div>
