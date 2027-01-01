<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts" module>
	export type AdminSettingsTabId = 'general' | 'interface' | 'models' | 'observability';
	export const ADMIN_SETTINGS_TABS: readonly AdminSettingsTabId[] = [
		'general',
		'interface',
		'models',
		'observability'
	];
</script>

<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import EchoCortexAuditPanel from '$lib/components/echo/EchoCortexAuditPanel.svelte';
	import EchoAdminModels from '$lib/components/admin/Settings/EchoAdminModels.svelte';
	import SettingsGeneral from './SettingsGeneral.svelte';
	import SettingsInterface from './SettingsInterface.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	const TABS: ReadonlyArray<{ id: AdminSettingsTabId; key: string; fallback: string }> = [
		{ id: 'general', key: 'echo.admin.tab_general', fallback: 'Général' },
		{ id: 'interface', key: 'echo.admin.tab_interface', fallback: 'Interface' },
		{ id: 'models', key: 'echo.admin.tab_models', fallback: 'Modèles' },
		{ id: 'observability', key: 'echo.admin.tab_observability', fallback: 'Observabilité' }
	];

	let { tab = 'general' }: { tab?: string } = $props();

	const activeTab = $derived<AdminSettingsTabId>(
		TABS.some((item) => item.id === tab) ? (tab as AdminSettingsTabId) : 'general'
	);
</script>

<div class="space-y-4">
	<nav class="flex flex-wrap gap-1 border-b border-gray-200 pb-2 dark:border-gray-800" aria-label="Admin settings tabs">
		{#each TABS as item (item.id)}
			<a
				href={`/admin/settings/${item.id}`}
				class="rounded-lg px-3 py-1.5 text-xs font-medium transition {activeTab === item.id
					? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900'
					: 'text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800'}"
			>
				{$i18n.t(item.key, { defaultValue: item.fallback })}
			</a>
		{/each}
	</nav>

	{#if activeTab === 'general'}
		<SettingsGeneral />
	{:else if activeTab === 'interface'}
		<SettingsInterface />
	{:else if activeTab === 'models'}
		<EchoAdminModels />
	{:else if activeTab === 'observability'}
		<EchoCortexAuditPanel />
	{/if}
</div>
