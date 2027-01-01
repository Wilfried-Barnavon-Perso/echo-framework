<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { settings } from '$lib/stores';
	import type { EchoHostSettings } from '$lib/types';
	import InterfaceSettings from './InterfaceSettings.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		saveSettings
	}: {
		saveSettings?: (patch: Record<string, unknown>) => Promise<void> | void;
	} = $props();

	let draft = $state<EchoHostSettings>({});

	$effect(() => {
		draft = { ...($settings ?? {}) };
	});

	async function handleChange(patch: EchoHostSettings) {
		await saveSettings?.(patch);
	}
</script>

<div class="space-y-4">
	<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
		{$i18n.t('echo.settings.tab_interface', { defaultValue: 'Interface' })}
	</h3>
	<InterfaceSettings bind:values={draft} prefix="user-interface" onChange={(p) => void handleChange(p)} />
</div>
