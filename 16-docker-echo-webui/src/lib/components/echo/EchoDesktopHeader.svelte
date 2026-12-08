<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import Icon from '$lib/components/chat/FileNav/Icon.svelte';
	import type { EchoDesktopDevice, EchoDesktopMode } from '$lib/apis/echo/desktop';

	export let devices: EchoDesktopDevice[] = [];
	export let device: EchoDesktopDevice | null = null;
	export let transport: 'h264' | 'jpeg' | '' = '';
	export let audioEnabled = false;
	export let audioSupported = true;
	export let modeBusy = false;
	export let monitorBusy = false;
	export let onSelectDevice: ((deviceId: string) => void) | null = null;
	export let onChangeMode: ((mode: EchoDesktopMode) => Promise<void> | void) | null = null;
	export let onSelectMonitor: ((monitorId: number) => Promise<void> | void) | null = null;
	export let onToggleAudio: (() => void) | null = null;
	export let onPaste: (() => Promise<void> | void) | null = null;
	export let onOpenSettings: (() => void) | null = null;

	const i18n: Writable<i18nType> = getContext('i18n');

	const MODES: { id: EchoDesktopMode; key: string }[] = [
		{ id: 'private', key: 'echo.desktop.mode_private' },
		{ id: 'observe', key: 'echo.desktop.mode_observe' },
		{ id: 'control', key: 'echo.desktop.mode_control' }
	];
</script>

<div
	class="min-h-8 shrink-0 px-2.5 py-1 border-b border-gray-200/70 dark:border-gray-800/80 bg-gray-50/70 dark:bg-gray-900/50 flex flex-wrap items-center justify-between gap-2 text-xs select-none"
>
	<div class="min-w-0 flex items-center gap-2">
		<span
			class="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] font-medium border {device?.online
				? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-500/20'
				: 'bg-gray-200/70 text-gray-600 dark:bg-gray-800 dark:text-gray-400 border-gray-300/60 dark:border-gray-700'}"
		>
			<span
				class="h-1.5 w-1.5 rounded-full {device?.online ? 'bg-emerald-500' : 'bg-gray-400'}"
			></span>
			{device?.online
				? $i18n.t('echo.desktop.status_online')
				: $i18n.t('echo.desktop.status_offline')}
		</span>

		{#if devices.length > 0}
			<select
				aria-label={$i18n.t('echo.desktop.device_selector_label')}
				value={device?.device_id ?? ''}
				on:change={(event) => onSelectDevice?.(event.currentTarget.value)}
				class="max-w-44 rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-850 px-2 py-0.5 text-[11px] font-medium text-gray-700 dark:text-gray-200 outline-none focus:border-gray-400 dark:focus:border-gray-500"
			>
				{#each devices as item (item.device_id)}
					<option value={item.device_id}>
						{item.name}
					</option>
				{/each}
			</select>
		{/if}

		{#if device?.online && (device.monitors?.length ?? 0) > 1}
			<select
				aria-label={$i18n.t('echo.desktop.monitor_selector_label')}
				value={device.monitor_id ?? device.monitors[0]?.id ?? ''}
				disabled={monitorBusy}
				on:change={(event) => onSelectMonitor?.(Number(event.currentTarget.value))}
				class="max-w-44 rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-850 px-2 py-0.5 text-[11px] text-gray-700 dark:text-gray-200 outline-none focus:border-gray-400 dark:focus:border-gray-500 disabled:opacity-50"
			>
				{#each device.monitors as monitor (monitor.id)}
					<option value={monitor.id}>
						{$i18n.t('echo.desktop.monitor_item', {
							id: monitor.id,
							name: monitor.name || '#' + monitor.id,
							width: monitor.width || 0,
							height: monitor.height || 0
						})}
					</option>
				{/each}
			</select>
		{/if}
	</div>

	<div class="shrink-0 flex flex-wrap items-center gap-1.5">
		<div
			class="inline-flex items-center rounded-md border border-gray-200 dark:border-gray-700 bg-gray-100/80 dark:bg-gray-800/80 p-0.5"
			role="group"
		>
			{#each MODES as modeItem (modeItem.id)}
				{@const selected = device?.mode === modeItem.id}
				<button
					type="button"
					disabled={!device || !device.online || modeBusy}
					on:click={() => onChangeMode?.(modeItem.id)}
					class="px-2 py-0.5 rounded text-[11px] font-medium transition disabled:opacity-45 disabled:cursor-not-allowed {selected
						? modeItem.id === 'control'
							? 'bg-red-500/15 text-red-700 dark:text-red-300'
							: modeItem.id === 'observe'
								? 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
								: 'bg-white dark:bg-gray-700 text-gray-900 dark:text-white shadow-xs'
						: 'text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-200'}"
				>
					{$i18n.t(modeItem.key)}
				</button>
			{/each}
		</div>

		{#if device?.online && device.mode !== 'private'}
			<button
				type="button"
				disabled={modeBusy}
				on:click={() => onChangeMode?.('private')}
				class="px-2 py-0.5 rounded-md text-[11px] font-semibold bg-amber-500 hover:bg-amber-600 text-white shadow-xs transition disabled:opacity-50"
			>
				{$i18n.t('echo.desktop.take_control')}
			</button>
		{/if}

		{#if transport === 'h264'}
			<span
				class="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-500/25"
			>
				{$i18n.t('echo.desktop.transport_h264')}
			</span>
		{:else if transport === 'jpeg'}
			<span
				class="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/25"
			>
				{$i18n.t('echo.desktop.transport_jpeg')}
			</span>
		{/if}

		<button
			type="button"
			title={audioEnabled
				? $i18n.t('echo.desktop.audio_mute')
				: $i18n.t('echo.desktop.audio_unmute')}
			aria-label={audioEnabled
				? $i18n.t('echo.desktop.audio_mute')
				: $i18n.t('echo.desktop.audio_unmute')}
			aria-pressed={audioEnabled}
			disabled={!device?.online || !audioSupported}
			on:click={() => onToggleAudio?.()}
			class="relative inline-flex h-6 w-6 items-center justify-center rounded-md border border-gray-200 dark:border-gray-700 bg-white/80 dark:bg-gray-800/80 text-gray-600 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white transition disabled:opacity-40 disabled:cursor-not-allowed"
		>
			<Icon name="speaker" size={13} />
			{#if !audioEnabled}
				<span class="pointer-events-none absolute h-px w-3.5 -rotate-45 bg-current"></span>
			{/if}
		</button>

		<button
			type="button"
			disabled={!device?.online}
			on:click={() => onPaste?.()}
			class="px-2 py-0.5 rounded-md border border-gray-200 dark:border-gray-700 bg-white/80 dark:bg-gray-800/80 text-[11px] font-medium text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-700 transition disabled:opacity-40 disabled:cursor-not-allowed"
		>
			{$i18n.t('echo.desktop.paste_btn')}
		</button>

		<button
			type="button"
			on:click={() => onOpenSettings?.()}
			class="px-2 py-0.5 rounded-md border border-gray-200 dark:border-gray-700 bg-white/80 dark:bg-gray-800/80 text-[11px] font-medium text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-700 transition"
		>
			{$i18n.t('echo.desktop.open_settings')}
		</button>
	</div>
</div>
