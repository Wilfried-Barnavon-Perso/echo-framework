<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { page } from '$app/stores';
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
</script>

<main class="flex min-h-dvh flex-col items-center justify-center gap-4 px-6 text-center">
	<h1 class="text-4xl font-semibold text-gray-900 dark:text-gray-100">
		{$page.status}
	</h1>
	<p class="max-w-md text-sm text-gray-600 dark:text-gray-400">
		{$page.error?.message || $i18n.t('echo.shell.errors.generic')}
	</p>
	<a
		href="/"
		class="rounded-lg bg-gray-900 px-4 py-2 text-xs font-medium text-white hover:bg-gray-800 dark:bg-white dark:text-gray-900"
	>
		{$i18n.t('echo.shell.errors.back_home')}
	</a>
</main>
