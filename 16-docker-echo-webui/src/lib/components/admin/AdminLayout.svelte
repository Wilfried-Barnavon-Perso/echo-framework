<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, type Snippet } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { page } from '$app/stores';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let { children }: { children?: Snippet } = $props();

	const NAV_ITEMS = [
		{ href: '/admin/users', prefix: '/admin/users', key: 'echo.admin.nav_users', fallback: 'Utilisateurs' },
		{ href: '/admin/functions', prefix: '/admin/functions', key: 'echo.admin.nav_functions', fallback: 'Fonctions' },
		{ href: '/admin/settings', prefix: '/admin/settings', key: 'echo.admin.nav_settings', fallback: 'Paramètres' }
	] as const;

	const pathname = $derived($page.url.pathname);
</script>

<div class="flex h-full min-h-0 flex-col bg-white text-gray-900 dark:bg-gray-900 dark:text-gray-100">
	<header class="flex flex-wrap items-center justify-between gap-3 border-b border-gray-200 px-5 py-3 dark:border-gray-800">
		<h1 class="text-base font-semibold">
			{$i18n.t('echo.admin.title', { defaultValue: 'Administration' })}
		</h1>
		<nav class="flex items-center gap-1" aria-label="Admin sections">
			{#each NAV_ITEMS as item (item.href)}
				{@const active = pathname === item.prefix || pathname.startsWith(`${item.prefix}/`)}
				<a
					href={item.href}
					class="rounded-lg px-3 py-1.5 text-xs font-medium transition {active
						? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900'
						: 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800'}"
				>
					{$i18n.t(item.key, { defaultValue: item.fallback })}
				</a>
			{/each}
		</nav>
	</header>

	<main class="min-h-0 flex-1 overflow-y-auto p-5">
		{@render children?.()}
	</main>
</div>
