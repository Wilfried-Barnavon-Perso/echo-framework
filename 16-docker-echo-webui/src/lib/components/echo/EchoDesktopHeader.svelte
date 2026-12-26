<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import EchoIcon from '$lib/components/echo/ui/EchoIcon.svelte';
	import EchoDesktopModeSelector from './EchoDesktopModeSelector.svelte';
	import EchoDesktopClipboardToggle from './EchoDesktopClipboardToggle.svelte';
	import {
		formatEchoDesktopEncoderLabel,
		hasEchoDesktopViewerStream,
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
	export let zoom = 1;
	export let onZoomIn: (() => void) | null = null;
	export let onZoomOut: (() => void) | null = null;
	export let onZoomReset: (() => void) | null = null;
	export let onOpenTouchKeyboard: (() => void) | null = null;

	const i18n: Writable<i18nType> = getContext('i18n');

	$: hasViewerStream = hasEchoDesktopViewerStream(device?.mode) && Boolean(device?.online);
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
		<EchoDesktopModeSelector
			mode={device?.mode ?? 'local_only'}
			disabled={!device || !device.online || modeBusy}
			onChange={onChangeMode}
		/>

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
			<EchoIcon name="speaker" size={13} />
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
			<EchoIcon name="refresh" size={13} />
		</button>

		<EchoDesktopClipboardToggle
			enabled={clipboardEnabled}
			disabled={!hasViewerStream || clipboardBusy}
			onToggle={onToggleClipboard}
		/>

		{#if hasViewerStream && onZoomIn && onZoomOut && onZoomReset}
			<div
				class="inline-flex h-6 items-center rounded-md border border-gray-200 dark:border-gray-700 bg-white/80 dark:bg-gray-800/80 text-[11px] font-medium text-gray-700 dark:text-gray-200"
			>
				<button
					type="button"
					disabled={zoom <= 1}
					title={$i18n.t('echo.desktop.zoom_out')}
					aria-label={$i18n.t('echo.desktop.zoom_out')}
					on:click={() => onZoomOut?.()}
					class="inline-flex h-full w-5 items-center justify-center hover:bg-gray-100 dark:hover:bg-gray-700 rounded-l-md transition disabled:opacity-40 disabled:cursor-not-allowed"
				>
					−
				</button>
				<button
					type="button"
					title={$i18n.t('echo.desktop.zoom_reset')}
					aria-label={$i18n.t('echo.desktop.zoom_reset')}
					on:click={() => onZoomReset?.()}
					class="inline-flex h-full px-1.5 items-center justify-center border-x border-gray-200 dark:border-gray-700 font-mono text-[10px] hover:bg-gray-100 dark:hover:bg-gray-700 transition"
				>
					{Math.round(zoom * 100)}%
				</button>
				<button
					type="button"
					disabled={zoom >= 4}
					title={$i18n.t('echo.desktop.zoom_in')}
					aria-label={$i18n.t('echo.desktop.zoom_in')}
					on:click={() => onZoomIn?.()}
					class="inline-flex h-full w-5 items-center justify-center hover:bg-gray-100 dark:hover:bg-gray-700 rounded-r-md transition disabled:opacity-40 disabled:cursor-not-allowed"
				>
					+
				</button>
			</div>
		{/if}

		{#if device?.online && device.mode === 'user_control' && onOpenTouchKeyboard}
			<button
				type="button"
				title={$i18n.t('echo.desktop.touch_keyboard')}
				aria-label={$i18n.t('echo.desktop.touch_keyboard')}
				on:click={() => onOpenTouchKeyboard?.()}
				class="hidden [@media(pointer:coarse)]:inline-flex h-6 w-6 items-center justify-center rounded-md border border-gray-200 dark:border-gray-700 bg-white/80 dark:bg-gray-800/80 text-gray-600 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white transition"
			>
				<svg
					width="13"
					height="13"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="1.5"
					stroke-linecap="round"
					stroke-linejoin="round"
					class="shrink-0"
					aria-hidden="true"
				>
					<rect x="2" y="5" width="20" height="14" rx="2" />
					<path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M6 14h.01M18 14h.01M9 14h6" />
				</svg>
			</button>
		{/if}

		<button
			type="button"
			on:click={() => onOpenSettings?.()}
			class="px-2 py-0.5 rounded-md border border-gray-200 dark:border-gray-700 bg-white/80 dark:bg-gray-800/80 text-[11px] font-medium text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-700 transition"
		>
			{$i18n.t('echo.desktop.open_settings')}
		</button>
	</div>
</div>
