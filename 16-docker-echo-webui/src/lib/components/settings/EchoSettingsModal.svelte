<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { settings } from '$lib/stores';
	import { updateUserSettings } from '$lib/apis/users';
	import {
		SETTINGS_TABS,
		searchSettingsTabs,
		type SettingsGroupId,
		type SettingsTabId
	} from '$lib/utils/settings-search';
	import Icon from '$lib/components/icons/Icon.svelte';
	import LlmAuth from '$lib/components/chat/Settings/LlmAuth.svelte';
	import General from './General.svelte';
	import Interface from './Interface.svelte';
	import Notifications from './Notifications.svelte';
	import Shortcuts from './Shortcuts.svelte';
	import Audio from './Audio.svelte';
	import DataControls from './DataControls.svelte';
	import Account from './Account.svelte';
	import About from './About.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	const GROUP_ORDER: readonly SettingsGroupId[] = ['Basics', 'Preferences', 'Data', 'Profile'];

	let {
		show = $bindable(false),
		initialTab = 'general',
		ttsCapabilitiesLoader,
		ttsPreviewFn
	}: {
		show?: boolean;
		initialTab?: SettingsTabId;
		ttsCapabilitiesLoader?: () => Promise<{ voices?: Array<{ id: string; name?: string }> } | null>;
		ttsPreviewFn?: (payload: { text: string; voice: string; rate: number; pitch: number }) => Promise<void>;
	} = $props();

	let activeTab = $state<SettingsTabId>('general');
	let query = $state('');

	$effect(() => {
		if (show && SETTINGS_TABS.some((tab) => tab.id === initialTab)) {
			activeTab = initialTab;
		}
	});

	const matchingTabs = $derived(
		searchSettingsTabs(query, (key, opts) => $i18n.t(key, opts))
	);

	const groupedTabs = $derived(
		GROUP_ORDER.map((group) => ({
			group,
			items: matchingTabs.filter((tab) => tab.group === group)
		})).filter((entry) => entry.items.length > 0)
	);

	async function saveSettings(patch: Record<string, unknown>) {
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		const merged = { ...($settings ?? {}), ...patch };
		settings.set(merged);
		try {
			await updateUserSettings(token, { ui: merged });
		} catch {
			toast.error($i18n.t('echo.settings.save_error', { defaultValue: 'Échec de l’enregistrement des paramètres.' }));
		}
	}
</script>

{#if show}
	<div class="fixed inset-0 z-[155] flex items-center justify-center bg-black/55 p-3 sm:p-6">
		<div
			role="dialog"
			aria-modal="true"
			aria-labelledby="echo-settings-modal-title"
			class="flex h-[84dvh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-2xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="flex items-center justify-between border-b border-gray-200 px-5 py-3 dark:border-gray-800">
				<h2 id="echo-settings-modal-title" class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.settings.title', { defaultValue: 'Paramètres' })}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.shell.common.dismiss', { defaultValue: 'Fermer' })}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			<div class="flex min-h-0 flex-1 flex-col md:flex-row">
				<aside class="flex w-full shrink-0 flex-col border-b border-gray-200 bg-gray-50/70 p-3 md:w-60 md:border-r md:border-b-0 dark:border-gray-800 dark:bg-gray-950/40">
					<input
						id="settings-modal-search"
						name="settingsSearch"
						type="search"
						bind:value={query}
						placeholder={$i18n.t('echo.settings.search_placeholder', { defaultValue: 'Rechercher…' })}
						class="mb-3 w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-900"
					/>
					<nav class="flex gap-1 overflow-x-auto md:flex-col md:overflow-y-auto" aria-label="Settings tabs">
						{#each groupedTabs as section (section.group)}
							<div class="hidden px-2 pt-2 pb-1 text-[10px] font-semibold uppercase tracking-wider text-gray-400 md:block">
								{$i18n.t(`echo.settings.group_${section.group.toLowerCase()}`, { defaultValue: section.group })}
							</div>
							{#each section.items as tab (tab.id)}
								<button
									type="button"
									onclick={() => (activeTab = tab.id)}
									class="whitespace-nowrap rounded-lg px-2.5 py-1.5 text-left text-xs transition {activeTab === tab.id
										? 'bg-gray-900 font-medium text-white dark:bg-gray-100 dark:text-gray-900'
										: 'text-gray-700 hover:bg-gray-200/70 dark:text-gray-300 dark:hover:bg-gray-800'}"
								>
									{$i18n.t(tab.labelKey, { defaultValue: tab.fallbackLabel })}
								</button>
							{/each}
						{/each}
					</nav>
				</aside>

				<main class="min-h-0 flex-1 overflow-y-auto p-5">
					{#if activeTab === 'general'}
						<General {saveSettings} />
					{:else if activeTab === 'interface'}
						<Interface {saveSettings} />
					{:else if activeTab === 'notifications'}
						<Notifications {saveSettings} />
					{:else if activeTab === 'shortcuts'}
						<Shortcuts />
					{:else if activeTab === 'llm_auth'}
						<LlmAuth />
					{:else if activeTab === 'audio'}
						<Audio
							{ttsCapabilitiesLoader}
							{ttsPreviewFn}
							saveAudioSettings={saveSettings}
						/>
					{:else if activeTab === 'data_controls'}
						<DataControls />
					{:else if activeTab === 'account'}
						<Account />
					{:else if activeTab === 'about'}
						<About />
					{/if}
				</main>
			</div>
		</div>
	</div>
{/if}
