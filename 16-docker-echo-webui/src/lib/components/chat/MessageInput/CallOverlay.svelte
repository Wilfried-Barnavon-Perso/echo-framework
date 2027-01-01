<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import { config, settings } from '$lib/stores';
	import { synthesizeOpenAISpeech, transcribeAudio } from '$lib/apis/audio';
	import { getEchoToken } from '$lib/apis/echo';
	import {
		AudioQueue,
		MIN_DECIBELS_VAD,
		VAD_SILENCE_DURATION_MS,
		buildTtsRequestOptions,
		calculateRMS,
		getMessageContentParts,
		getSupportedAudioRecordingMimeType,
		normalizeRMS,
		resolveRecordedAudioMimeAndExt
	} from '$lib/utils/audio';
	import { createRealtimeCallBridge, type RealtimeCallBridge } from '$lib/utils/realtime';
	import { acquireWakeLock, releaseWakeLock } from '$lib/utils/wakeLock';
	import VideoInputMenu from './VideoInputMenu.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		show = $bindable(false),
		onSubmitPrompt,
		onClose
	}: {
		show?: boolean;
		onSubmitPrompt?: (text: string) => Promise<string | void> | string | void;
		onClose?: () => void;
	} = $props();

	let rmsLevel = $state(0);
	let status = $state<'listening' | 'thinking' | 'speaking'>('listening');
	let muted = $state(false);
	let videoOpen = $state(false);
	let audioEl = $state<HTMLAudioElement | null>(null);
	let videoEl = $state<HTMLVideoElement | null>(null);

	let stream: MediaStream | null = null;
	let videoStream = $state<MediaStream | null>(null);
	let audioCtx: AudioContext | null = null;
	let recorder: MediaRecorder | null = null;
	let chunks: Blob[] = [];
	let queue: AudioQueue | null = null;
	let ttsAbort: AbortController | null = null;
	let realtime: RealtimeCallBridge | null = null;
	let rafId: number | null = null;
	let lastSoundTime = 0;
	let speakingDetected = false;
	const BARGE_IN_RMS = 0.06;

	function stopTts() {
		ttsAbort?.abort();
		ttsAbort = null;
		queue?.stop();
	}

	function cleanupMedia() {
		if (rafId !== null) {
			cancelAnimationFrame(rafId);
			rafId = null;
		}
		stopTts();
		queue?.destroy();
		queue = null;
		realtime?.close();
		realtime = null;
		if (recorder && recorder.state !== 'inactive') {
			recorder.stop();
		}
		recorder = null;
		if (audioCtx) {
			void audioCtx.close().catch(() => {});
			audioCtx = null;
		}
		for (const track of stream?.getTracks() ?? []) track.stop();
		stream = null;
		for (const track of videoStream?.getTracks() ?? []) track.stop();
		videoStream = null;
		void releaseWakeLock();
	}

	async function speakReply(text: string) {
		const parts = getMessageContentParts(text);
		if (parts.length === 0 || !queue) {
			status = 'listening';
			return;
		}
		status = 'speaking';
		ttsAbort?.abort();
		ttsAbort = new AbortController();
		const { voiceId, serverOptions, clientPlaybackRate } = buildTtsRequestOptions(
			$settings,
			$config
		);
		queue.setPlaybackRate(clientPlaybackRate);
		const token = getEchoToken();
		try {
			for (const part of parts) {
				if (ttsAbort.signal.aborted) break;
				const res = await synthesizeOpenAISpeech(
					token,
					{ input: part, voice: voiceId, ...serverOptions },
					ttsAbort.signal
				);
				const blob = await res.blob();
				const url = URL.createObjectURL(blob);
				queue.enqueue(url);
			}
		} catch (err) {
			if ((err as { name?: string })?.name !== 'AbortError') {
				status = 'listening';
			}
		}
	}

	async function processUtterance(audioChunks: Blob[], recMime?: string) {
		if (audioChunks.length === 0) return;
		status = 'thinking';
		try {
			const { mimeType, ext } = resolveRecordedAudioMimeAndExt(audioChunks, recMime);
			const file = new File([new Blob(audioChunks, { type: mimeType })], `call-${Date.now()}.${ext}`, {
				type: mimeType
			});
			const res = await transcribeAudio(getEchoToken(), file);
			const transcript = (res?.text ?? '').trim();
			if (!transcript) {
				status = 'listening';
				return;
			}
			const reply = await onSubmitPrompt?.(transcript);
			if (typeof reply === 'string' && reply.trim()) {
				await speakReply(reply);
			} else {
				status = 'listening';
			}
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
			status = 'listening';
		}
	}

	function startUtteranceRecorder() {
		if (!stream) return;
		chunks = [];
		const mimeType = getSupportedAudioRecordingMimeType();
		recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
		recorder.ondataavailable = (ev) => {
			if (ev.data.size > 0) chunks.push(ev.data);
		};
		recorder.onstop = () => {
			const captured = chunks;
			const recMime = recorder?.mimeType;
			chunks = [];
			if (captured.length > 0 && show) {
				void processUtterance(captured, recMime);
			}
		};
		recorder.start(250);
	}

	async function startCall() {
		await acquireWakeLock();
		if (audioEl) {
			queue = new AudioQueue(audioEl);
			queue.onStopped = () => {
				if (status === 'speaking') status = 'listening';
			};
		}

		const rtCfg = (($config?.audio as Record<string, unknown> | undefined)?.realtime ?? {}) as {
			enabled?: boolean;
			url?: string;
		};
		if (rtCfg.enabled && rtCfg.url) {
			realtime = createRealtimeCallBridge({
				url: rtCfg.url,
				token: getEchoToken()
			});
		}

		try {
			stream = await navigator.mediaDevices.getUserMedia({ audio: true });
			audioCtx = new AudioContext();
			const source = audioCtx.createMediaStreamSource(stream);
			const analyser = audioCtx.createAnalyser();
			analyser.minDecibels = MIN_DECIBELS_VAD;
			analyser.fftSize = 256;
			source.connect(analyser);
			const data = new Uint8Array(analyser.fftSize);
			lastSoundTime = Date.now();

			const tick = () => {
				analyser.getByteTimeDomainData(data);
				const rms = muted ? 0 : calculateRMS(data);
				rmsLevel = normalizeRMS(rms);

				if (rms > BARGE_IN_RMS) {
					lastSoundTime = Date.now();
					if (status === 'speaking') {
						// Barge-in interrupts TTS immediately.
						stopTts();
						status = 'listening';
					}
					if (!speakingDetected && status === 'listening') {
						speakingDetected = true;
						startUtteranceRecorder();
					}
				} else if (speakingDetected && Date.now() - lastSoundTime > VAD_SILENCE_DURATION_MS) {
					speakingDetected = false;
					if (recorder && recorder.state !== 'inactive') {
						recorder.stop();
					}
				}
				rafId = requestAnimationFrame(tick);
			};
			rafId = requestAnimationFrame(tick);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
			close();
		}
	}

	async function startVideo(mode: 'camera' | 'screen') {
		try {
			for (const track of videoStream?.getTracks() ?? []) track.stop();
			videoStream =
				mode === 'camera'
					? await navigator.mediaDevices.getUserMedia({ video: true })
					: await navigator.mediaDevices.getDisplayMedia({ video: true });
			if (videoEl) videoEl.srcObject = videoStream;
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
		}
	}

	function close() {
		cleanupMedia();
		show = false;
		onClose?.();
	}

	onMount(() => {
		if (show) void startCall();
	});

	onDestroy(cleanupMedia);
</script>

{#if show}
	<div class="fixed inset-0 z-[150] flex flex-col items-center justify-between bg-gray-950/95 p-6 text-white">
		<audio bind:this={audioEl} class="hidden"></audio>
		<div class="flex w-full max-w-2xl items-center justify-between">
			<span class="text-xs font-medium uppercase tracking-wider text-gray-400">
				{$i18n.t(`echo.call.status_${status}`, { defaultValue: status })}
			</span>
			<button
				type="button"
				aria-label={$i18n.t('echo.common.close', { defaultValue: 'Close' })}
				onclick={close}
				class="rounded-full p-2 text-gray-300 hover:bg-white/10"
			>
				<Icon name="x" className="size-5" />
			</button>
		</div>

		<div class="flex flex-col items-center gap-6">
			{#if videoStream}
				<video bind:this={videoEl} autoplay playsinline muted class="max-h-64 rounded-2xl border border-white/10"></video>
			{/if}
			<div
				class="flex size-36 items-center justify-center rounded-full bg-indigo-500/20 transition-transform duration-100"
				style="transform: scale({1 + rmsLevel * 0.45})"
			>
				<div class="size-24 rounded-full bg-indigo-500/70 shadow-2xl shadow-indigo-500/40"></div>
			</div>
		</div>

		<div class="flex items-center gap-4">
			<VideoInputMenu
				bind:show={videoOpen}
				onSelectCamera={() => void startVideo('camera')}
				onSelectScreen={() => void startVideo('screen')}
			/>
			<button
				type="button"
				onclick={() => (muted = !muted)}
				class="rounded-full px-4 py-2.5 text-xs font-medium {muted ? 'bg-amber-500 text-black' : 'bg-white/10 text-white hover:bg-white/20'}"
			>
				{muted
					? $i18n.t('echo.call.unmute', { defaultValue: 'Unmute' })
					: $i18n.t('echo.call.mute', { defaultValue: 'Mute' })}
			</button>
			<button
				type="button"
				onclick={close}
				class="rounded-full bg-red-600 px-5 py-2.5 text-xs font-semibold text-white hover:bg-red-500"
			>
				{$i18n.t('echo.call.end', { defaultValue: 'End call' })}
			</button>
		</div>
	</div>
{/if}
