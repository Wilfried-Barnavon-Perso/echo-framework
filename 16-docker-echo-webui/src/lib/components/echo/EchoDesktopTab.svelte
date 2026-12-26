<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext, onDestroy, onMount, tick, type SvelteComponent } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';
	import { echoHostComponents, type EchoHostDesktopHandle } from '$lib/stores/echo/hostComponents';
	import EchoDesktopHeader from './EchoDesktopHeader.svelte';
	import { chatId } from '$lib/stores';
	import { echoDesktopDevices, refreshEchoDesktopDevices } from '$lib/stores/echo';
	import { getEchoToken } from '$lib/apis/echo';
	import {
		hasEchoDesktopViewerStream,
		openEchoDesktopWs,
		selectEchoDesktopMonitor,
		setEchoDesktopClipboard,
		setEchoDesktopMode,
		type EchoDesktopDevice,
		type EchoDesktopMode
	} from '$lib/apis/echo/desktop';
	import { writeBrowserClipboardText } from '$lib/utils/remoteKeyboard';

	export let deviceId: string = '';
	export let active = true;
	export let overlay = false;

	const i18n: Writable<i18nType> = getContext('i18n');
	const AUDIO_MIME = 'audio/webm; codecs="opus"';

	let mounted = false;
	let loading = true;
	let nativeComponent: SvelteComponent | null = null;
	$: native = nativeComponent as unknown as EchoHostDesktopHandle | null;
	let modeBusy = false;
	let monitorBusy = false;
	let clipboardBusy = false;
	let streamStatus = '';
	let streamError = '';

	// Video WebSocket & reconnect state
	let activeTargetId = '';
	let videoWs: WebSocket | null = null;
	let streamGeneration = 0;
	let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
	let reconnectAttempt = 0;
	let liveFps = 12;
	let zoom = 1;

	// Audio on-demand (MediaSource + Opus)
	let audioSupported = true;
	let audioEnabled = false;
	let audioEl: HTMLAudioElement | null = null;
	let audioMediaSource: MediaSource | null = null;
	let audioWs: WebSocket | null = null;
	let audioBuffer: SourceBuffer | null = null;
	let audioQueue: ArrayBuffer[] = [];
	let audioQueuedBytes = 0;
	let audioUrl = '';

	let selectedDevice: EchoDesktopDevice | null = null;
	$: selectedDevice = deviceId
		? $echoDesktopDevices.find((item) => item.device_id === deviceId) ?? null
		: null;
	$: isLocalOnly = Boolean(selectedDevice && selectedDevice.mode === 'local_only');
	$: isRemoteConsole = Boolean(selectedDevice && selectedDevice.mode === 'remote_console');
	$: isViewerBlocked = isLocalOnly || isRemoteConsole;
	$: if (isViewerBlocked) {
		zoom = 1;
		native?.resetZoom();
	}
	$: clipboardEnabled = Boolean(selectedDevice?.clipboard_enabled);
	$: isInteractive = Boolean(selectedDevice?.online && selectedDevice.mode === 'user_control');
	$: isBoundToOtherChat = Boolean(
		selectedDevice?.online &&
			selectedDevice.mode !== 'local_only' &&
			selectedDevice.mode !== 'remote_console' &&
			selectedDevice.mode !== 'user_view' &&
			selectedDevice.bound_chat_id &&
			$chatId &&
			selectedDevice.bound_chat_id !== $chatId
	);
	$: isSessionLocked = Boolean(selectedDevice?.session_locked);
	$: amberBannerCount = (isSessionLocked ? 1 : 0) + (isBoundToOtherChat && selectedDevice ? 1 : 0);

	const send = (message: Record<string, unknown>) => {
		if (videoWs?.readyState === WebSocket.OPEN) {
			videoWs.send(JSON.stringify(message));
		}
	};

	const sendFrameAck = (keyframe = false) => {
		const msg: Record<string, unknown> = {
			type: 'frameAck',
			window: 6,
			fps: liveFps,
			h264: native?.supportsH264?.() ?? typeof VideoDecoder !== 'undefined'
		};
		if (keyframe) {
			msg.keyframe = true;
		}
		send(msg);
	};

	const handleSelectFps = (nextFps: number) => {
		liveFps = nextFps >= 24 ? 24 : 12;
		if (videoWs?.readyState === WebSocket.OPEN) {
			sendFrameAck(false);
		}
	};

	const handleRefreshStream = () => {
		if (videoWs?.readyState === WebSocket.OPEN) {
			sendFrameAck(true);
		}
	};

	const handleVisibilityChange = () => {
		if (
			document.visibilityState === 'visible' &&
			active &&
			videoWs?.readyState === WebSocket.OPEN
		) {
			sendFrameAck(true);
		}
	};

	const stopAudio = () => {
		if (audioWs) {
			audioWs.onopen = audioWs.onmessage = audioWs.onclose = null;
			audioWs.close();
			audioWs = null;
		}
		if (audioBuffer) {
			audioBuffer.onupdateend = audioBuffer.onerror = null;
		}
		audioBuffer = null;
		audioMediaSource = null;
		audioQueue = [];
		audioQueuedBytes = 0;
		if (audioEl) {
			audioEl.onerror = null;
			audioEl.pause();
			audioEl.removeAttribute('src');
			audioEl.load();
			audioEl = null;
		}
		if (audioUrl) {
			URL.revokeObjectURL(audioUrl);
			audioUrl = '';
		}
		audioEnabled = false;
	};

	const audioFailed = () => {
		stopAudio();
		toast.error($i18n.t('echo.desktop.audio_unavailable'));
	};

	const appendAudio = () => {
		if (!audioEl || !audioBuffer || audioBuffer.updating || audioMediaSource?.readyState !== 'open') {
			return;
		}
		try {
			if (audioBuffer.buffered.length) {
				const end = audioBuffer.buffered.end(audioBuffer.buffered.length - 1);
				if (end - audioEl.currentTime > 0.5) {
					audioEl.currentTime = end - 0.18;
				}
				if (audioEl.currentTime - audioBuffer.buffered.start(0) > 10) {
					audioBuffer.remove(0, audioEl.currentTime - 5);
					return;
				}
				if (audioEl.paused && audioEnabled) {
					void audioEl.play().catch(() => {});
				}
			}
			const packet = audioQueue.shift();
			if (packet) {
				audioQueuedBytes -= packet.byteLength;
				audioBuffer.appendBuffer(packet);
			}
		} catch {
			audioFailed();
		}
	};

	const toggleAudio = () => {
		if (audioEnabled || audioEl) {
			stopAudio();
			return;
		}
		if (
			!selectedDevice?.online ||
			selectedDevice.mode === 'local_only' ||
			selectedDevice.mode === 'remote_console'
		)
			return;
		if (typeof MediaSource === 'undefined' || !MediaSource.isTypeSupported(AUDIO_MIME)) {
			audioSupported = false;
			toast.error($i18n.t('echo.desktop.audio_unsupported'));
			return;
		}

		const targetId = selectedDevice.device_id;
		const current = new Audio();
		audioEl = current;
		audioEnabled = true;

		try {
			const source = new MediaSource();
			audioMediaSource = source;
			audioUrl = URL.createObjectURL(source);
			current.src = audioUrl;
			current.onerror = audioFailed;
			source.addEventListener(
				'sourceopen',
				() => {
					if (audioEl !== current || audioMediaSource !== source) return;
					try {
						audioBuffer = source.addSourceBuffer(AUDIO_MIME);
						audioBuffer.onupdateend = appendAudio;
						audioBuffer.onerror = audioFailed;
						audioWs = openEchoDesktopWs(targetId, 'audio', getEchoToken());
						audioWs.onmessage = (event) => {
							if (audioEl !== current) return;
							if (typeof event.data === 'string') return;
							if (!(event.data instanceof ArrayBuffer) || !event.data.byteLength) {
								audioFailed();
								return;
							}
							audioQueuedBytes += event.data.byteLength;
							if (audioQueuedBytes > 512 * 1024) {
								audioFailed();
								return;
							}
							audioQueue.push(event.data);
							appendAudio();
						};
						audioWs.onclose = (ev) => {
							if (audioEl !== current) return;
							if (
								ev.code === 4023 ||
								ev.code === 1000 ||
								ev.code === 1001 ||
								!selectedDevice?.online ||
								selectedDevice.mode === 'local_only' ||
								selectedDevice.mode === 'remote_console'
							) {
								stopAudio();
								return;
							}
							audioFailed();
						};
					} catch {
						audioFailed();
					}
				},
				{ once: true }
			);
			void current.play().catch(() => {
				if (audioEl === current) audioFailed();
			});
		} catch {
			audioFailed();
		}
	};

	const disconnectVideo = () => {
		streamGeneration++;
		if (reconnectTimer !== null) {
			clearTimeout(reconnectTimer);
			reconnectTimer = null;
		}
		reconnectAttempt = 0;
		streamStatus = '';
		streamError = '';
		if (videoWs) {
			videoWs.onopen = videoWs.onmessage = videoWs.onclose = null;
			videoWs.close();
			videoWs = null;
		}
	};

	const connectVideo = async (targetId: string) => {
		const gen = ++streamGeneration;
		streamError = '';
		await tick();
		if (gen !== streamGeneration || activeTargetId !== targetId) return;

		const ws = openEchoDesktopWs(targetId, 'stream', getEchoToken(), () => {
			if (gen !== streamGeneration) return;
			sendFrameAck();
		});
		videoWs = ws;

		ws.onmessage = async (event) => {
			if (gen !== streamGeneration) return;
			if (typeof event.data === 'string') {
				try {
					const payload = JSON.parse(event.data);
					if (payload?.type === 'error' && payload?.message) {
						streamError = String(payload.message);
					} else if (
						payload?.type === 'clipboard_sync' &&
						typeof payload.text === 'string' &&
						selectedDevice?.clipboard_enabled
					) {
						void writeBrowserClipboardText(payload.text);
					}
				} catch {
					// Ignore non-JSON text frames
				}
				return;
			}
			if (!(event.data instanceof ArrayBuffer) || event.data.byteLength < 13) return;
			const packet = event.data;
			sendFrameAck();
			reconnectAttempt = 0;
			streamStatus = '';
			streamError = '';
			if (!native) return;
			const hadH264 = native.supportsH264();
			try {
				await native.draw(packet);
				if (gen !== streamGeneration) return;
				const hasH264Now = native.supportsH264();
				if (hadH264 && !hasH264Now) {
					sendFrameAck(true);
				}
			} catch (reason) {
				if (gen === streamGeneration) {
					streamError = reason instanceof Error ? reason.message : String(reason);
					sendFrameAck(true);
				}
			}
		};

		ws.onclose = (ev) => {
			if (gen !== streamGeneration) return;
			videoWs = null;
			if (
				active &&
				selectedDevice?.online &&
				selectedDevice.device_id === targetId &&
				selectedDevice.mode !== 'local_only' &&
				selectedDevice.mode !== 'remote_console' &&
				ev.code !== 4004 &&
				ev.code !== 1008
			) {
				const delay = Math.min(8000, 1000 * 2 ** reconnectAttempt);
				reconnectAttempt += 1;
				streamStatus = $i18n.t('echo.desktop.reconnecting');
				reconnectTimer = setTimeout(() => {
					reconnectTimer = null;
					if (gen === streamGeneration && activeTargetId === targetId) {
						void connectVideo(targetId);
					}
				}, delay);
			} else if (ev.code === 4023) {
				streamStatus = '';
				streamError = '';
			} else if (ev.code === 4004 || ev.code === 1008) {
				streamStatus = '';
				streamError = ev.reason || '';
			}
		};
	};

	$: {
		const nextTargetId =
			mounted && active && selectedDevice?.online && !isViewerBlocked
				? selectedDevice.device_id
				: '';
		if (nextTargetId !== activeTargetId) {
			activeTargetId = nextTargetId;
			disconnectVideo();
			stopAudio();
			if (nextTargetId) {
				void connectVideo(nextTargetId);
			}
		}
	}

	const updateDeviceInStore = (updated: EchoDesktopDevice) => {
		echoDesktopDevices.update((list) => {
			const idx = list.findIndex((item) => item.device_id === updated.device_id);
			if (idx >= 0) {
				return list.map((item, i) => (i === idx ? updated : item));
			}
			return [updated, ...list];
		});
	};

	const handleChangeMode = async (mode: EchoDesktopMode) => {
		if (!selectedDevice || modeBusy) return;
		modeBusy = true;
		try {
			const updated = await setEchoDesktopMode(selectedDevice.device_id, mode, $chatId || null);
			updateDeviceInStore(updated);
		} catch (reason) {
			toast.error(
				reason instanceof Error ? reason.message : $i18n.t('echo.api.default_error')
			);
		} finally {
			modeBusy = false;
		}
	};

	const handleSelectMonitor = async (monitorId: number) => {
		if (!selectedDevice || monitorBusy) return;
		monitorBusy = true;
		try {
			const updated = await selectEchoDesktopMonitor(selectedDevice.device_id, monitorId);
			updateDeviceInStore(updated);
		} catch (reason) {
			toast.error(
				reason instanceof Error ? reason.message : $i18n.t('echo.api.default_error')
			);
		} finally {
			monitorBusy = false;
		}
	};

	const handleToggleClipboard = async () => {
		if (
			!selectedDevice ||
			clipboardBusy ||
			!selectedDevice.online ||
			!hasEchoDesktopViewerStream(selectedDevice.mode)
		) {
			return;
		}
		clipboardBusy = true;
		try {
			const updated = await setEchoDesktopClipboard(
				selectedDevice.device_id,
				!clipboardEnabled
			);
			updateDeviceInStore(updated);
		} catch (reason) {
			toast.error(
				reason instanceof Error ? reason.message : $i18n.t('echo.api.default_error')
			);
		} finally {
			clipboardBusy = false;
		}
	};

	const openDesktopSettings = () => {
		goto('/workspace/desktop');
	};

	onMount(async () => {
		mounted = true;
		document.addEventListener('visibilitychange', handleVisibilityChange);
		audioSupported =
			typeof MediaSource !== 'undefined' && MediaSource.isTypeSupported(AUDIO_MIME);
		try {
			await refreshEchoDesktopDevices();
		} finally {
			loading = false;
		}
	});

	onDestroy(() => {
		mounted = false;
		document.removeEventListener('visibilitychange', handleVisibilityChange);
		activeTargetId = '';
		disconnectVideo();
		stopAudio();
	});
</script>

<div class="h-full w-full flex flex-col overflow-hidden bg-white dark:bg-gray-950">
	<EchoDesktopHeader
		device={selectedDevice}
		{audioEnabled}
		{audioSupported}
		{liveFps}
		{modeBusy}
		{monitorBusy}
		{clipboardEnabled}
		{clipboardBusy}
		onChangeMode={handleChangeMode}
		onSelectMonitor={handleSelectMonitor}
		onSelectFps={handleSelectFps}
		onToggleAudio={toggleAudio}
		onToggleClipboard={handleToggleClipboard}
		onRefresh={handleRefreshStream}
		onOpenSettings={openDesktopSettings}
		{zoom}
		onZoomIn={() => native?.zoomBy(0.25)}
		onZoomOut={() => native?.zoomBy(-0.25)}
		onZoomReset={() => native?.resetZoom()}
		onOpenTouchKeyboard={() => native?.openTouchKeyboard()}
	/>

	<div class="relative flex-1 min-h-0 overflow-hidden bg-black">
		{#if loading && $echoDesktopDevices.length === 0}
			<div class="h-full w-full flex items-center justify-center bg-white dark:bg-gray-950">
				<EchoSpinner className="size-5" />
			</div>
		{:else if !selectedDevice}
			<div
				class="h-full w-full flex flex-col items-center justify-center gap-3 px-6 text-center bg-white dark:bg-gray-950"
			>
				<div class="text-sm font-semibold text-gray-800 dark:text-gray-100">
					{$i18n.t('echo.desktop.empty_title')}
				</div>
				<p class="max-w-md text-xs text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.desktop.empty_desc')}
				</p>
				<button
					type="button"
					on:click={openDesktopSettings}
					class="px-3 py-1.5 rounded-lg text-xs font-medium bg-gray-900 text-white dark:bg-white dark:text-gray-900 hover:opacity-90 transition"
				>
					{$i18n.t('echo.desktop.open_settings')}
				</button>
			</div>
		{:else if !selectedDevice.online}
			<div
				class="h-full w-full flex flex-col items-center justify-center gap-3 px-6 text-center bg-white dark:bg-gray-950"
			>
				<div class="text-sm font-semibold text-gray-800 dark:text-gray-100">
					{selectedDevice.name}
				</div>
				{#if selectedDevice.os_info}
					<div class="text-[11px] font-mono text-gray-500 dark:text-gray-400">
						{selectedDevice.os_info}
					</div>
				{/if}
				<div class="text-xs font-medium text-amber-600 dark:text-amber-400">
					{$i18n.t('echo.desktop.offline_title')}
				</div>
				<p class="max-w-md text-xs text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.desktop.offline_desc')}
				</p>
				<div class="flex items-center gap-2">
					<button
						type="button"
						on:click={() => refreshEchoDesktopDevices(true)}
						class="px-3 py-1.5 rounded-lg text-xs font-medium border border-gray-200 dark:border-gray-700 text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 transition"
					>
						{$i18n.t('echo.desktop.refresh_btn')}
					</button>
					<button
						type="button"
						on:click={openDesktopSettings}
						class="px-3 py-1.5 rounded-lg text-xs font-medium bg-gray-900 text-white dark:bg-white dark:text-gray-900 hover:opacity-90 transition"
					>
						{$i18n.t('echo.desktop.open_settings')}
					</button>
				</div>
			</div>
		{:else if isLocalOnly}
			<div
				class="h-full w-full flex flex-col items-center justify-center gap-3 px-6 text-center bg-white dark:bg-gray-950"
			>
				<div class="text-sm font-semibold text-gray-800 dark:text-gray-100">
					{selectedDevice.name}
				</div>
				{#if selectedDevice.os_info}
					<div class="text-[11px] font-mono text-gray-500 dark:text-gray-400">
						{selectedDevice.os_info}
					</div>
				{/if}
				<div class="text-xs font-medium text-gray-700 dark:text-gray-300">
					{$i18n.t('echo.desktop.local_only_title')}
				</div>
				<p class="max-w-md text-xs text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.desktop.local_only_desc')}
				</p>
				<div class="flex flex-wrap items-center justify-center gap-2">
					<button
						type="button"
						disabled={modeBusy}
						on:click={() => handleChangeMode('user_view')}
						class="px-3 py-1.5 rounded-lg text-xs font-medium border border-gray-200 dark:border-gray-700 text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 transition disabled:opacity-50"
					>
						{$i18n.t('echo.desktop.local_only_switch_user_view')}
					</button>
					<button
						type="button"
						disabled={modeBusy}
						on:click={() => handleChangeMode('user_control')}
						class="px-3 py-1.5 rounded-lg text-xs font-medium bg-gray-900 text-white dark:bg-white dark:text-gray-900 hover:opacity-90 transition disabled:opacity-50"
					>
						{$i18n.t('echo.desktop.local_only_switch_user_control')}
					</button>
				</div>
			</div>
		{:else if isRemoteConsole}
			<div
				class="h-full w-full flex flex-col items-center justify-center gap-3 px-6 text-center bg-white dark:bg-gray-950"
			>
				<div class="text-sm font-semibold text-gray-800 dark:text-gray-100">
					{selectedDevice.name}
				</div>
				{#if selectedDevice.os_info}
					<div class="text-[11px] font-mono text-gray-500 dark:text-gray-400">
						{selectedDevice.os_info}
					</div>
				{/if}
				<div class="text-xs font-medium text-teal-700 dark:text-teal-300">
					{$i18n.t('echo.desktop.remote_console_title')}
				</div>
				<p class="max-w-md text-xs text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.desktop.remote_console_desc')}
				</p>
				<div class="flex flex-wrap items-center justify-center gap-2">
					<button
						type="button"
						disabled={modeBusy}
						on:click={() => handleChangeMode('user_view')}
						class="px-3 py-1.5 rounded-lg text-xs font-medium border border-gray-200 dark:border-gray-700 text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 transition disabled:opacity-50"
					>
						{$i18n.t('echo.desktop.local_only_switch_user_view')}
					</button>
					<button
						type="button"
						disabled={modeBusy}
						on:click={() => handleChangeMode('user_control')}
						class="px-3 py-1.5 rounded-lg text-xs font-medium bg-gray-900 text-white dark:bg-white dark:text-gray-900 hover:opacity-90 transition disabled:opacity-50"
					>
						{$i18n.t('echo.desktop.local_only_switch_user_control')}
					</button>
				</div>
			</div>
		{:else}
			{#if $echoHostComponents.NativeDesktop}
				<svelte:component
					this={$echoHostComponents.NativeDesktop}
					bind:this={nativeComponent}
					{send}
					interactive={isInteractive}
					hideCursor={isInteractive}
					{clipboardEnabled}
					onZoomChange={(value: number) => {
						zoom = value;
					}}
				/>
			{/if}

			{#if amberBannerCount > 0}
				<div
					class="pointer-events-none absolute inset-x-0 top-3 z-20 flex flex-col items-center gap-2 px-4"
				>
					{#if isSessionLocked}
						<div
							class="pointer-events-auto flex items-center gap-2.5 rounded-lg border border-amber-500/40 bg-amber-950/90 px-3 py-1.5 text-xs text-amber-100 shadow-md backdrop-blur-sm"
						>
							<span>{$i18n.t('echo.desktop.session_locked_notice')}</span>
						</div>
					{/if}
					{#if isBoundToOtherChat && selectedDevice}
						<div
							class="pointer-events-auto flex items-center gap-2.5 rounded-lg border border-amber-500/40 bg-amber-950/90 px-3 py-1.5 text-xs text-amber-100 shadow-md backdrop-blur-sm"
						>
							<span>{$i18n.t('echo.desktop.bound_other_chat_notice')}</span>
							<button
								type="button"
								disabled={modeBusy}
								on:click={() => selectedDevice && handleChangeMode(selectedDevice.mode)}
								class="shrink-0 rounded-md bg-amber-500 px-2.5 py-0.5 text-[11px] font-medium text-gray-950 hover:bg-amber-400 transition disabled:opacity-50"
							>
								{$i18n.t('echo.desktop.claim_here_btn')}
							</button>
						</div>
					{/if}
				</div>
			{/if}

			{#if streamStatus || streamError}
				<div
					class="pointer-events-none absolute inset-x-0 {amberBannerCount >= 2
						? 'top-24'
						: amberBannerCount === 1
							? 'top-14'
							: 'top-3'} z-20 flex justify-center px-4"
				>
					<div
						class="rounded-lg px-3 py-1.5 text-xs font-medium shadow-md backdrop-blur-sm {streamError
							? 'bg-red-600/90 text-white'
							: 'bg-gray-900/80 text-gray-100'}"
					>
						{streamError || streamStatus}
					</div>
				</div>
			{/if}

			{#if overlay}
				<div class="absolute inset-0 z-10"></div>
			{/if}
		{/if}
	</div>
</div>
