<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		value = $bindable(''),
		placeholder = '',
		id = '',
		disabled = false,
		required = false,
		autocomplete = 'current-password'
	}: {
		value?: string;
		placeholder?: string;
		id?: string;
		disabled?: boolean;
		required?: boolean;
		autocomplete?: HTMLInputElement['autocomplete'];
	} = $props();

	let revealed = $state(false);
</script>

<div class="relative flex w-full items-center">
	<input
		name="echo-lib-components-common-sensitiveinput-1"
		{id}
		type={revealed ? 'text' : 'password'}
		bind:value
		{placeholder}
		{disabled}
		{required}
		{autocomplete}
		class="w-full rounded-lg border border-gray-200 bg-transparent py-2 pl-3 pr-14 text-sm outline-none focus:border-gray-400 dark:border-gray-700 dark:focus:border-gray-500"
	/>
	<button
		type="button"
		class="absolute right-2 rounded px-1.5 py-0.5 text-xs text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-100"
		aria-label={revealed ? $i18n.t('echo.shell.common.hide') : $i18n.t('echo.shell.common.show')}
		onclick={() => (revealed = !revealed)}
	>
		{revealed ? $i18n.t('echo.shell.common.hide') : $i18n.t('echo.shell.common.show')}
	</button>
</div>
