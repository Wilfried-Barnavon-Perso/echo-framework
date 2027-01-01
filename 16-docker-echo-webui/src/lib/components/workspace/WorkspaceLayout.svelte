<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, type Snippet } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { page } from '$app/stores';
	import { workspaceCounts, type WorkspaceSection } from '$lib/stores';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let { children }: { children: Snippet } = $props();

	interface WorkspaceTabDef {
		key: WorkspaceSection;
		href: string;
		labelKey: string;
		fallback: string;
	}

	const TABS: readonly WorkspaceTabDef[] = [
		{ key: 'skills', href: '/workspace/skills', labelKey: 'echo.workspace.skills', fallback: 'Skills' },
		{
			key: 'metaArtifacts',
			href: '/workspace/meta-artifacts',
			labelKey: 'echo.workspace.memory',
			fallback: 'Memory'
		},
		{ key: 'prompts', href: '/workspace/prompts', labelKey: 'echo.workspace.prompts', fallback: 'Prompts' },
		{ key: 'vault', href: '/workspace/vault', labelKey: 'echo.workspace.vault', fallback: 'Vault' },
		{ key: 'desktop', href: '/workspace/desktop', labelKey: 'echo.workspace.desktop', fallback: 'Desktop' },
		{
			key: 'archived',
			href: '/workspace/archived',
			labelKey: 'echo.workspace.archives',
			fallback: 'Archived'
		}
	];

	const pathname = $derived($page.url.pathname);
	const isActive = (href: string) => pathname === href || pathname.startsWith(`${href}/`);
</script>

<div class="flex h-full min-h-0 flex-col overflow-hidden">
	<header class="shrink-0 border-b border-gray-200 bg-white/80 px-4 pt-3 backdrop-blur dark:border-gray-800 dark:bg-gray-950/80">
		<div class="mb-2 flex items-center justify-between gap-2">
			<h1 class="text-base font-semibold text-gray-900 dark:text-gray-100">
				{$i18n.t('echo.workspace.title', { defaultValue: 'Workspace' })}
			</h1>
		</div>
		<nav aria-label={$i18n.t('echo.workspace.title', { defaultValue: 'Workspace' })} class="flex gap-1 overflow-x-auto pb-0">
			{#each TABS as tab (tab.key)}
				{@const active = isActive(tab.href)}
				{@const count = $workspaceCounts[tab.key]}
				<a
					href={tab.href}
					aria-current={active ? 'page' : undefined}
					class="inline-flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium whitespace-nowrap transition {active
						? 'border-gray-900 text-gray-900 dark:border-gray-100 dark:text-gray-100'
						: 'border-transparent text-gray-500 hover:border-gray-300 hover:text-gray-800 dark:text-gray-400 dark:hover:border-gray-700 dark:hover:text-gray-200'}"
				>
					<span>{$i18n.t(tab.labelKey, { defaultValue: tab.fallback })}</span>
					{#if typeof count === 'number'}
						<span class="rounded-full bg-gray-100 px-1.5 py-0.5 text-[10px] font-medium text-gray-600 tabular-nums dark:bg-gray-800 dark:text-gray-300">
							{count}
						</span>
					{/if}
				</a>
			{/each}
		</nav>
	</header>

	<main class="min-h-0 flex-1 overflow-y-auto p-4">
		{@render children()}
	</main>
</div>
