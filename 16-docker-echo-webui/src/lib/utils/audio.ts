// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export const MIN_DECIBELS_STT = -45;
export const MIN_DECIBELS_VAD = -55;
export const VAD_SILENCE_DURATION_MS = 1200;

export const PREFERRED_AUDIO_RECORDING_MIME_TYPES = [
	'audio/webm; codecs=opus',
	'audio/webm',
	'audio/ogg; codecs=opus',
	'audio/mp4',
	'audio/wav'
] as const;

export function getSupportedAudioRecordingMimeType(): string | undefined {
	if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') {
		return undefined;
	}
	return PREFERRED_AUDIO_RECORDING_MIME_TYPES.find((type) => MediaRecorder.isTypeSupported(type));
}

export function resolveRecordedAudioMimeAndExt(
	chunks: Blob[],
	recorderMimeType?: string
): { mimeType: string; ext: string } {
	const mimeType = chunks[0]?.type || recorderMimeType || 'audio/webm';
	if (!mimeType.startsWith('audio/')) return { mimeType, ext: 'webm' };
	const subtype = mimeType.split('/')[1]?.split(';')[0]?.trim() || 'webm';
	return { mimeType, ext: subtype === 'mpeg' ? 'mp3' : subtype };
}

export function calculateRMS(data: Uint8Array): number {
	if (!data || data.length === 0) return 0;
	let sum = 0;
	for (let i = 0; i < data.length; i++) {
		const sample = (data[i] - 128) / 128;
		sum += sample * sample;
	}
	return Math.sqrt(sum / data.length);
}

export function normalizeRMS(rms: number, min = 0, max = 0.25): number {
	if (!Number.isFinite(rms) || max <= min) return 0;
	return Math.max(0, Math.min(1, (rms - min) / (max - min)));
}

export interface TtsRequestOptions {
	voiceId: string;
	serverOptions: {
		speed?: number;
		pitch?: string | number;
		extraParams?: Record<string, unknown>;
	};
	clientPlaybackRate: number;
}

export function buildTtsRequestOptions(
	userSettings: Record<string, unknown> | null | undefined,
	hostConfig: Record<string, unknown> | null | undefined,
	model?: Record<string, unknown> | null
): TtsRequestOptions {
	const settingsTts = (((userSettings?.audio ?? {}) as Record<string, unknown>).tts ?? {}) as Record<string, unknown>;
	const configTts = (((hostConfig?.audio ?? {}) as Record<string, unknown>).tts ?? {}) as Record<string, unknown>;
	const modelVoice = (
		((model?.info as Record<string, unknown> | undefined)?.meta as Record<string, unknown> | undefined)
			?.tts as Record<string, unknown> | undefined
	)?.voice;
	const voiceId = String(modelVoice ?? settingsTts.voice ?? configTts.voice ?? 'en-US-AvaMultilingualNeural');
	const rawSpeed = settingsTts.speed ?? settingsTts.playbackRate;
	const serverOptions: TtsRequestOptions['serverOptions'] = {};
	let clientPlaybackRate: number;
	if (Boolean(settingsTts.serverSpeedSupported) && typeof rawSpeed === 'number' && Number.isFinite(rawSpeed) && rawSpeed > 0) {
		serverOptions.speed = rawSpeed;
		clientPlaybackRate = 1;
	} else {
		clientPlaybackRate =
			typeof settingsTts.playbackRate === 'number' && Number.isFinite(settingsTts.playbackRate)
				? settingsTts.playbackRate
				: 1;
	}
	if (settingsTts.pitch !== undefined && settingsTts.pitch !== '') {
		serverOptions.pitch = settingsTts.pitch as string | number;
	}
	if (settingsTts.extraParams && typeof settingsTts.extraParams === 'object') {
		serverOptions.extraParams = settingsTts.extraParams as Record<string, unknown>;
	}
	return { voiceId, serverOptions, clientPlaybackRate };
}

export function getMessageContentParts(
	content: string,
	maxChunkLength = 250,
	minChunkLength = 40
): string[] {
	const cleaned = (content || '')
		.replace(/```[\s\S]*?```/g, ' ')
		.replace(/`([^`]+)`/g, '$1')
		.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
		.replace(/[*_~#>]+/g, '')
		.replace(/\s+/g, ' ')
		.trim();
	if (!cleaned) return [];
	if (cleaned.length <= maxChunkLength) return [cleaned];
	const sentences = cleaned.match(/[^.!?;:\n]+[.!?;:\n]*/g) ?? [cleaned];
	const parts: string[] = [];
	let current = '';
	for (const rawSentence of sentences) {
		const sentence = rawSentence.trim();
		if (!sentence) continue;
		if (!current) current = sentence;
		else if (current.length + 1 + sentence.length <= maxChunkLength || current.length < minChunkLength) {
			current = `${current} ${sentence}`;
		} else {
			parts.push(current);
			current = sentence;
		}
		while (current.length > maxChunkLength) {
			const splitAt = current.lastIndexOf(' ', maxChunkLength);
			const cut = splitAt > minChunkLength ? splitAt : maxChunkLength;
			parts.push(current.slice(0, cut).trim());
			current = current.slice(cut).trim();
		}
	}
	if (current) parts.push(current);
	return parts;
}

export class AudioQueue {
	private audio: HTMLAudioElement;
	private queue: string[] = [];
	private current: string | null = null;
	private readonly onEnded = () => this.next();
	onStopped: ((detail: { event: 'stop' | 'empty-queue' | 'error'; id: string | null }) => void) | null = null;
	id: string | null = null;

	constructor(audioElement: HTMLAudioElement) {
		this.audio = audioElement;
		this.audio.addEventListener('ended', this.onEnded);
	}
	setPlaybackRate(rate: number): void {
		this.audio.defaultPlaybackRate = rate;
		this.audio.playbackRate = rate;
	}
	enqueue(url: string): void {
		this.queue.push(url);
		if (this.audio.paused && !this.current) this.next();
	}
	next(): void {
		this.current = this.queue.shift() ?? null;
		if (!this.current) {
			this.halt();
			this.onStopped?.({ event: 'empty-queue', id: this.id });
			return;
		}
		const url = this.current;
		this.audio.src = url;
		this.audio.play().catch(() => {
			if (this.current !== url) return;
			this.halt();
			this.onStopped?.({ event: 'error', id: this.id });
		});
	}
	stop(): void { this.halt(); this.onStopped?.({ event: 'stop', id: this.id }); }
	destroy(): void { this.audio.removeEventListener('ended', this.onEnded); this.halt(); this.onStopped = null; }
	private halt(): void {
		this.audio.pause();
		this.audio.currentTime = 0;
		this.audio.removeAttribute('src');
		this.queue = [];
		this.current = null;
	}
}
