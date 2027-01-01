<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import type { TerminalConnection } from '$lib/apis/terminal';
	import { openTerminalSocket } from '$lib/apis/terminal/socket';

	interface Props {
		connection: TerminalConnection;
		chatId: string | null;
		fullscreenEnabled?: boolean;
	}

	const MIME_TYPE = 'audio/webm; codecs="opus"';
	const MAX_LATENCY_SEC = 0.5;
	const TARGET_LIVE_OFFSET_SEC = 0.15;
	const PURGE_THRESHOLD_SEC = 10;
	const PURGE_KEEP_SEC = 5;
	const MAX_QUEUED_BYTES = 512 * 1024;

	let { connection, chatId, fullscreenEnabled = false }: Props = $props();
	const i18n: Writable<i18nType> = getContext('i18n');

	let active = $state(false);
	let audio: HTMLAudioElement | null = null;
	let mediaSource: MediaSource | null = null;
	let socket: WebSocket | null = null;
	let buffer: SourceBuffer | null = null;
	let queue: ArrayBuffer[] = [];
	let queuedBytes = 0;
	let url = '';

	function stop() {
		if (socket) {
			socket.onopen = socket.onmessage = socket.onclose = null;
			socket.close();
			socket = null;
		}
		if (buffer) {
			buffer.onupdateend = buffer.onerror = null;
		}
		buffer = null;
		mediaSource = null;
		queue = [];
		queuedBytes = 0;
		if (audio) {
			audio.onerror = null;
			audio.pause();
			audio.removeAttribute('src');
			audio.load();
			audio = null;
		}
		if (url) {
			URL.revokeObjectURL(url);
			url = '';
		}
		active = false;
	}

	function fail() {
		stop();
		toast.error($i18n.t('echo.desktop.audio_unavailable'));
	}

	function append() {
		if (!audio || !buffer || buffer.updating || mediaSource?.readyState !== 'open') return;
		try {
			if (buffer.buffered.length) {
				const end = buffer.buffered.end(buffer.buffered.length - 1);
				if (end - audio.currentTime > MAX_LATENCY_SEC) {
					audio.currentTime = end - TARGET_LIVE_OFFSET_SEC;
				}
				if (audio.currentTime - buffer.buffered.start(0) > PURGE_THRESHOLD_SEC) {
					buffer.remove(0, audio.currentTime - PURGE_KEEP_SEC);
					return;
				}
			}
			const packet = queue.shift();
			if (packet) {
				queuedBytes -= packet.byteLength;
				buffer.appendBuffer(packet);
			}
		} catch {
			fail();
		}
	}

	function toggle() {
		if (audio) {
			stop();
			return;
		}
		if (typeof MediaSource === 'undefined' || !MediaSource.isTypeSupported(MIME_TYPE)) {
			toast.error($i18n.t('echo.desktop.audio_unsupported'));
			return;
		}
		const current = new Audio();
		audio = current;
		active = true;
		try {
			const source = new MediaSource();
			mediaSource = source;
			url = URL.createObjectURL(source);
			current.src = url;
			current.onerror = fail;
			source.addEventListener(
				'sourceopen',
				() => {
					if (audio !== current || mediaSource !== source) return;
					try {
						buffer = source.addSourceBuffer(MIME_TYPE);
						buffer.onupdateend = append;
						buffer.onerror = fail;
						socket = openTerminalSocket(connection, chatId, '/desktop/audio');
						socket.onmessage = (event) => {
							if (typeof event.data === 'string') return;
							if (!(event.data instanceof ArrayBuffer) || !event.data.byteLength) {
								fail();
								return;
							}
							queuedBytes += event.data.byteLength;
							if (queuedBytes > MAX_QUEUED_BYTES) {
								fail();
								return;
							}
							queue.push(event.data);
							append();
						};
						socket.onclose = fail;
					} catch {
						fail();
					}
				},
				{ once: true }
			);
			void current.play().catch(() => {
				if (audio === current) fail();
			});
		} catch {
			fail();
		}
	}

	onDestroy(stop);
</script>

<button
	type="button"
	class="absolute top-1.5 flex h-6 w-6 items-center justify-center rounded-md text-gray-400/70 hover:bg-white/80 hover:text-gray-700 focus-visible:bg-white/80 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 dark:hover:bg-gray-900/80 dark:hover:text-gray-200 dark:focus-visible:bg-gray-900/80 {fullscreenEnabled
		? 'right-9'
		: 'right-1.5'}"
	aria-label={active ? $i18n.t('echo.desktop.audio_mute') : $i18n.t('echo.desktop.audio_unmute')}
	aria-pressed={active}
	title={active ? $i18n.t('echo.desktop.audio_mute') : $i18n.t('echo.desktop.audio_unmute')}
	onclick={toggle}
>
	<svg
		xmlns="http://www.w3.org/2000/svg"
		viewBox="0 0 24 24"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
		class="h-3.5 w-3.5"
		aria-hidden="true"
	>
		<path d="M11 5L6 9H2v6h4l5 4V5z" />
		{#if active}
			<path d="M15.54 8.46a5 5 0 0 1 0 7.07" />
			<path d="M19.07 4.93a10 10 0 0 1 0 14.14" />
		{:else}
			<line x1="23" y1="9" x2="17" y2="15" />
			<line x1="17" y1="9" x2="23" y2="15" />
		{/if}
	</svg>
</button>
