<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import Icon from '$lib/components/chat/FileNav/Icon.svelte';
	import {
		ECHO_DESKTOP_MODE_OPTIONS,
		formatEchoDesktopEncoderLabel,
		type EchoDesktopDevice,
		type EchoDesktopMode
	} from '$lib/apis/echo/desktop';

	export let device: EchoDesktopDevice | null = null;
	export let audioEnabled = false;
	export let audioSupported = true;
	export let liveFps = 12;
	export let modeBusy = false;
	export let monitorBusy = false;
	export let clipboardEnabled = false;
	export let clipboardBusy = false;
	export let onChangeMode: ((mode: EchoDesktopMode) => Promise<void> | void) | null = null;
	export let onSelectMonitor: ((monitorId: number) => Promise<void> | void) | null = null;
	export let onSelectFps: ((fps: number) => void) | null = null;
	export let onToggleAudio: (() => void) | null = null;
	export let onToggleClipboard: (() => Promise<void> | void) | null = null;
	export let onRefresh: (() => void) | undefined = undefined;
	export let onOpenSettings: (() => void) | null = null;

	const i18n: Writable<i18nType> = getContext('i18n');

	$: hasViewerStream = Boolean(
		device?.online && device.mode !== 'local_only' && device.mode !== 'remote_console'
	);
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

		<span
			class="max-w-44 truncate text-[11px] font-semibold text-gray-800 dark:text-gray-100"
			title={device?.os_info || device?.name || ''}
		>
			{device?.name ?? ''}
		</span>

		{#if hasViewerStream && device && (device.monitors?.length ?? 0) > 1}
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

		{#if device?.online && device.agent_version}
			<span
				class="hidden sm:inline-flex items-center rounded px-1.5 py-0.5 font-mono text-[10px] bg-gray-200/70 text-gray-700 dark:bg-gray-800 dark:text-gray-300"
			>
				v{device.agent_version}
			</span>
		{/if}

		{#if hasViewerStream && device?.active_encoder}
			<span
				class="hidden md:inline-flex items-center rounded px-1.5 py-0.5 font-mono text-[10px] bg-gray-200/70 text-gray-700 dark:bg-gray-800 dark:text-gray-300"
				title={device.encoders?.length ? device.encoders.join(', ') : undefined}
			>
				{formatEchoDesktopEncoderLabel(device.active_encoder)}
			</span>
		{/if}
	</div>

	<div class="shrink-0 flex flex-wrap items-center gap-1.5">
		<div
			class="inline-flex items-center rounded-md border border-gray-200 dark:border-gray-700 bg-gray-100/80 dark:bg-gray-800/80 p-0.5"
			role="group"
		>
			{#each ECHO_DESKTOP_MODE_OPTIONS as modeItem (modeItem.id)}
				{@const selected = device?.mode === modeItem.id}
				<button
					type="button"
					disabled={!device || !device.online || modeBusy}
					title={$i18n.t(modeItem.tooltipKey)}
					aria-label={`${modeItem.label} — ${$i18n.t(modeItem.tooltipKey)}`}
					aria-pressed={selected}
					on:click={() => onChangeMode?.(modeItem.id)}
					class="px-2 py-0.5 rounded text-[11px] font-medium transition disabled:opacity-45 disabled:cursor-not-allowed {selected
						? modeItem.id === 'agent_control'
							? 'bg-red-500/15 text-red-700 dark:text-red-300'
							: modeItem.id === 'user_control'
								? 'bg-blue-500/15 text-blue-700 dark:text-blue-300'
								: modeItem.id === 'agent_view'
									? 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
									: modeItem.id === 'user_view'
										? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
										: modeItem.id === 'remote_console'
											? 'bg-teal-500/15 text-teal-700 dark:text-teal-300'
											: 'bg-white dark:bg-gray-700 text-gray-900 dark:text-white shadow-xs'
						: 'text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-200'}"
				>
					{modeItem.label}
				</button>
			{/each}
		</div>

		{#if device?.online && device.mode === 'agent_control'}
			<button
				type="button"
				disabled={modeBusy}
				title={$i18n.t('echo.desktop.mode_user_view_tooltip')}
				on:click={() => onChangeMode?.('user_view')}
				class="px-2 py-0.5 rounded-md text-[11px] font-semibold bg-amber-500 hover:bg-amber-600 text-white shadow-xs transition disabled:opacity-50"
			>
				{$i18n.t('echo.desktop.take_control')}
			</button>
		{/if}

		{#if hasViewerStream}
			<select
				aria-label={$i18n.t('echo.desktop.fps_selector_label')}
				value={liveFps}
				on:change={(event) => onSelectFps?.(Number(event.currentTarget.value))}
				class="rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-850 px-1.5 py-0.5 text-[11px] font-medium text-gray-700 dark:text-gray-200 outline-none focus:border-gray-400 dark:focus:border-gray-500"
			>
				<option value={12}>{$i18n.t('echo.desktop.fps_option', { fps: 12 })}</option>
				<option value={24}>{$i18n.t('echo.desktop.fps_option', { fps: 24 })}</option>
			</select>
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
			disabled={!hasViewerStream || !audioSupported}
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
			title={$i18n.t('echo.desktop.refresh_stream')}
			aria-label={$i18n.t('echo.desktop.refresh_stream')}
			disabled={!hasViewerStream}
			on:click={() => onRefresh?.()}
			class="relative inline-flex h-6 w-6 items-center justify-center rounded-md border border-gray-200 dark:border-gray-700 bg-white/80 dark:bg-gray-800/80 text-gray-600 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white transition disabled:opacity-40 disabled:cursor-not-allowed"
		>
			<Icon name="refresh" size={13} />
		</button>

		<button
			type="button"
			title={clipboardEnabled
				? $i18n.t('echo.desktop.clipboard_on_tooltip')
				: $i18n.t('echo.desktop.clipboard_off_tooltip')}
			aria-label={clipboardEnabled
				? $i18n.t('echo.desktop.clipboard_on_tooltip')
				: $i18n.t('echo.desktop.clipboard_off_tooltip')}
			aria-pressed={clipboardEnabled}
			disabled={!device?.online || device.mode === 'local_only' || clipboardBusy}
			on:click={() => onToggleClipboard?.()}
			class="inline-flex h-6 items-center gap-1 rounded-md border px-1.5 text-[11px] font-medium transition disabled:opacity-40 disabled:cursor-not-allowed {clipboardEnabled
				? 'border-blue-500/30 bg-blue-500/10 text-blue-700 dark:text-blue-300'
				: 'border-gray-200 dark:border-gray-700 bg-white/80 dark:bg-gray-800/80 text-gray-600 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white'}"
		>
			<Icon name="copy" size={12} />
			<span>{$i18n.t('echo.desktop.clipboard_label')}</span>
			<span
				class="rounded px-1 py-0 text-[9px] font-semibold uppercase {clipboardEnabled
					? 'bg-blue-500/20 text-blue-700 dark:text-blue-200'
					: 'bg-gray-200/80 text-gray-500 dark:bg-gray-700 dark:text-gray-400'}"
			>
				{clipboardEnabled ? 'ON' : 'OFF'}
			</span>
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
