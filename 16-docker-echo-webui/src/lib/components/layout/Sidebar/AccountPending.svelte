<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { userSignOut } from '$lib/apis/auths';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	const handleSignOut = async () => {
		try {
			await userSignOut();
		} finally {
			if (typeof localStorage !== 'undefined') {
				localStorage.removeItem('token');
			}
			location.href = '/auth';
		}
	};
</script>

<main class="flex min-h-dvh flex-col items-center justify-center gap-4 px-6 text-center">
	<h1 class="text-xl font-semibold text-gray-900 dark:text-gray-100">
		{$i18n.t('echo.shell.auth.pending_title')}
	</h1>
	<p class="max-w-md text-sm text-gray-600 dark:text-gray-400">
		{$i18n.t('echo.shell.auth.pending_body')}
	</p>
	<button
		type="button"
		onclick={handleSignOut}
		class="rounded-lg border border-gray-300 px-4 py-1.5 text-xs font-medium text-gray-800 hover:bg-gray-100 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
	>
		{$i18n.t('echo.shell.user_menu.sign_out')}
	</button>
</main>
