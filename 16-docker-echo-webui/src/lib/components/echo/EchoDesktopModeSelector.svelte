<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import {
		ECHO_DESKTOP_MODE_OPTIONS,
		type EchoDesktopMode
	} from '$lib/apis/echo/desktop';

	export let mode: EchoDesktopMode = 'local_only';
	export let disabled = false;
	export let onChange: ((mode: EchoDesktopMode) => Promise<void> | void) | null = null;

	const i18n: Writable<i18nType> = getContext('i18n');

	const MODE_ACTIVE_CLASSES: Record<EchoDesktopMode, string> = {
		local_only: 'bg-white dark:bg-gray-700 text-gray-900 dark:text-white shadow-xs',
		remote_console: 'bg-teal-500/15 text-teal-700 dark:text-teal-300',
		user_view: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
		agent_view: 'bg-amber-500/15 text-amber-700 dark:text-amber-300',
		user_control: 'bg-blue-500/15 text-blue-700 dark:text-blue-300',
		agent_control: 'bg-red-500/15 text-red-700 dark:text-red-300'
	};
</script>

<select
	class="lg:hidden max-w-44 rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-850 px-2 py-0.5 text-[11px] font-medium text-gray-700 dark:text-gray-200 outline-none focus:border-gray-400 dark:focus:border-gray-500 disabled:opacity-45 disabled:cursor-not-allowed"
	aria-label={$i18n.t('echo.desktop.mode_selector_label')}
	value={mode}
	{disabled}
	on:change={(event) => onChange?.(event.currentTarget.value as EchoDesktopMode)}
>
	{#each ECHO_DESKTOP_MODE_OPTIONS as modeItem (modeItem.id)}
		<option value={modeItem.id} title={$i18n.t(modeItem.tooltipKey)}>{modeItem.label}</option>
	{/each}
</select>

<div
	class="hidden lg:inline-flex items-center rounded-md border border-gray-200 dark:border-gray-700 bg-gray-100/80 dark:bg-gray-800/80 p-0.5"
	role="group"
>
	{#each ECHO_DESKTOP_MODE_OPTIONS as modeItem (modeItem.id)}
		{@const selected = mode === modeItem.id}
		<button
			type="button"
			{disabled}
			title={$i18n.t(modeItem.tooltipKey)}
			aria-label={`${modeItem.label} — ${$i18n.t(modeItem.tooltipKey)}`}
			aria-pressed={selected}
			on:click={() => onChange?.(modeItem.id)}
			class="px-2 py-0.5 rounded text-[11px] font-medium transition disabled:opacity-45 disabled:cursor-not-allowed {selected
				? MODE_ACTIVE_CLASSES[modeItem.id]
				: 'text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-200'}"
		>
			{modeItem.label}
		</button>
	{/each}
</div>
