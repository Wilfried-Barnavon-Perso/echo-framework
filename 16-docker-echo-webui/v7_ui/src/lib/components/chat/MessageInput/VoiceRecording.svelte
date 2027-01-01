<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import { transcribeAudio } from '$lib/apis/audio';
	import { getEchoToken } from '$lib/apis/echo';
	import {
		MIN_DECIBELS_STT,
		calculateRMS,
		getSupportedAudioRecordingMimeType,
		normalizeRMS,
		resolveRecordedAudioMimeAndExt
	} from '$lib/utils/audio';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		recording = $bindable(false),
		language,
		onConfirm,
		onCancel
	}: {
		recording?: boolean;
		language?: string;
		onConfirm?: (text: string) => void;
		onCancel?: () => void;
	} = $props();

	let transcribing = $state(false);
	let elapsedSec = $state(0);
	let level = $state(0);
	let stream: MediaStream | null = null;
	let recorder: MediaRecorder | null = null;
	let audioCtx: AudioContext | null = null;
	let chunks: Blob[] = [];
	let rafId: number | null = null;
	let timer: ReturnType<typeof setInterval> | null = null;
	let confirmed = false;

	function stopTracks() {
		if (rafId !== null) {
			cancelAnimationFrame(rafId);
			rafId = null;
		}
		if (timer) {
			clearInterval(timer);
			timer = null;
		}
		if (audioCtx) {
			void audioCtx.close().catch(() => {});
			audioCtx = null;
		}
		if (stream) {
			for (const track of stream.getTracks()) track.stop();
			stream = null;
		}
	}

	async function start() {
		try {
			chunks = [];
			elapsedSec = 0;
			confirmed = false;
			stream = await navigator.mediaDevices.getUserMedia({ audio: true });
			audioCtx = new AudioContext();
			const source = audioCtx.createMediaStreamSource(stream);
			const analyser = audioCtx.createAnalyser();
			analyser.minDecibels = MIN_DECIBELS_STT;
			analyser.fftSize = 256;
			source.connect(analyser);
			const data = new Uint8Array(analyser.fftSize);
			const loop = () => {
				analyser.getByteTimeDomainData(data);
				level = normalizeRMS(calculateRMS(data));
				rafId = requestAnimationFrame(loop);
			};
			rafId = requestAnimationFrame(loop);

			const mimeType = getSupportedAudioRecordingMimeType();
			recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
			recorder.ondataavailable = (ev) => {
				if (ev.data.size > 0) chunks.push(ev.data);
			};
			recorder.onstop = () => {
				void handleStop();
			};
			recorder.start(250);
			timer = setInterval(() => {
				elapsedSec += 1;
			}, 1000);
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
			recording = false;
			onCancel?.();
		}
	}

	async function handleStop() {
		const recMime = recorder?.mimeType;
		stopTracks();
		recorder = null;
		if (!confirmed || chunks.length === 0) {
			recording = false;
			return;
		}
		transcribing = true;
		try {
			const { mimeType, ext } = resolveRecordedAudioMimeAndExt(chunks, recMime);
			const blob = new Blob(chunks, { type: mimeType });
			const file = new File([blob], `voice-${Date.now()}.${ext}`, { type: mimeType });
			const token = getEchoToken();
			const res = await transcribeAudio(token, file, language);
			onConfirm?.((res?.text ?? '').trim());
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
		} finally {
			transcribing = false;
			recording = false;
		}
	}

	function cancel() {
		confirmed = false;
		if (recorder && recorder.state !== 'inactive') {
			recorder.stop();
		} else {
			stopTracks();
			recording = false;
		}
		onCancel?.();
	}

	function confirm() {
		confirmed = true;
		if (recorder && recorder.state !== 'inactive') {
			recorder.stop();
		}
	}

	function formatTime(sec: number): string {
		const m = Math.floor(sec / 60);
		const s = sec % 60;
		return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
	}

	onMount(() => {
		void start();
	});

	onDestroy(() => {
		confirmed = false;
		if (recorder && recorder.state !== 'inactive') recorder.stop();
		stopTracks();
	});
</script>

<div class="flex w-full items-center gap-3 rounded-2xl border border-gray-200 bg-gray-50 px-3 py-2 dark:border-gray-700 dark:bg-gray-800/80">
	<button
		type="button"
		disabled={transcribing}
		aria-label={$i18n.t('echo.common.cancel', { defaultValue: 'Cancel' })}
		onclick={cancel}
		class="flex size-8 shrink-0 items-center justify-center rounded-full bg-gray-200 text-gray-700 hover:bg-gray-300 disabled:opacity-40 dark:bg-gray-700 dark:text-gray-200"
	>
		<Icon name="x" className="size-4" />
	</button>

	<div class="flex min-w-0 flex-1 items-center gap-2">
		<span class="size-2 shrink-0 rounded-full bg-red-500 {transcribing ? '' : 'animate-pulse'}"></span>
		<div class="h-2 flex-1 overflow-hidden rounded-full bg-gray-200 dark:bg-gray-700">
			<div
				class="h-full rounded-full bg-indigo-500 transition-all duration-75"
				style="width: {Math.round(level * 100)}%"
			></div>
		</div>
		<span class="shrink-0 font-mono text-xs text-gray-600 dark:text-gray-300">
			{transcribing
				? $i18n.t('echo.audio.transcribing', { defaultValue: 'Transcribing…' })
				: formatTime(elapsedSec)}
		</span>
	</div>

	<button
		type="button"
		disabled={transcribing}
		aria-label={$i18n.t('echo.audio.confirm_recording', { defaultValue: 'Confirm' })}
		onclick={confirm}
		class="flex size-8 shrink-0 items-center justify-center rounded-full bg-gray-900 text-white hover:bg-black disabled:opacity-40 dark:bg-gray-100 dark:text-gray-900"
	>
		<Icon name="check" className="size-4" />
	</button>
</div>
