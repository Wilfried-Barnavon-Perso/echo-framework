<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { chatId, showTabs } from '$lib/stores';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	$effect(() => {
		chatId.set('');
	});
</script>

<main class="flex min-h-[60dvh] flex-col items-center justify-center gap-3 p-6 text-center">
	<h2 class="text-base font-medium text-gray-800 dark:text-gray-200">
		{$i18n.t('echo.shell.layout.shell_ready')}
	</h2>
	<button
		type="button"
		onclick={() => showTabs.set(true)}
		class="rounded-lg border border-gray-300 px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-100 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
	>
		{$i18n.t('echo.shell.navbar.toggle_tabs')}
	</button>
</main>
