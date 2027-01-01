// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { afterEach, describe, expect, it, vi } from 'vitest';
import {
	MIN_DECIBELS_STT,
	MIN_DECIBELS_VAD,
	VAD_SILENCE_DURATION_MS,
	buildTtsRequestOptions,
	calculateRMS,
	getMessageContentParts,
	getSupportedAudioRecordingMimeType,
	normalizeRMS,
	resolveRecordedAudioMimeAndExt
} from '$lib/utils/audio';

describe('audio utils', () => {
	afterEach(() => {
		vi.unstubAllGlobals();
	});

	it('exports expected decibel and VAD silence constants', () => {
		expect(MIN_DECIBELS_STT).toBe(-45);
		expect(MIN_DECIBELS_VAD).toBe(-55);
		expect(VAD_SILENCE_DURATION_MS).toBe(1200);
	});

	it('selects preferred supported MIME type from MediaRecorder', () => {
		vi.stubGlobal('MediaRecorder', {
			isTypeSupported: (mime: string) => mime === 'audio/ogg; codecs=opus'
		});
		expect(getSupportedAudioRecordingMimeType()).toBe('audio/ogg; codecs=opus');

		vi.stubGlobal('MediaRecorder', undefined);
		expect(getSupportedAudioRecordingMimeType()).toBeUndefined();
	});

	it('resolves recorded MIME type and file extension', () => {
		expect(resolveRecordedAudioMimeAndExt([], 'audio/mpeg')).toEqual({
			mimeType: 'audio/mpeg',
			ext: 'mp3'
		});
		expect(
			resolveRecordedAudioMimeAndExt([new Blob(['x'], { type: 'audio/ogg; codecs=opus' })])
		).toEqual({
			mimeType: 'audio/ogg; codecs=opus',
			ext: 'ogg'
		});
		expect(resolveRecordedAudioMimeAndExt([], undefined)).toEqual({
			mimeType: 'audio/webm',
			ext: 'webm'
		});
	});

	it('calculates and normalizes RMS levels', () => {
		const silence = new Uint8Array(64).fill(128);
		expect(calculateRMS(silence)).toBe(0);
		expect(normalizeRMS(0)).toBe(0);

		const signal = new Uint8Array(64).fill(255);
		expect(calculateRMS(signal)).toBeGreaterThan(0.9);
		expect(normalizeRMS(calculateRMS(signal))).toBe(1);
		expect(normalizeRMS(0.125, 0, 0.25)).toBeCloseTo(0.5, 5);
	});

	it('splits long messages into clean TTS parts', () => {
		const text =
			'First sentence with **bold** text. Second sentence with `code`. ' +
			'Third sentence repeated for length! '.repeat(6);
		const parts = getMessageContentParts(text, 120, 20);
		expect(parts.length).toBeGreaterThan(1);
		expect(parts.every((p) => p.length > 0 && p.length <= 120)).toBe(true);
		expect(parts.join(' ')).not.toContain('**');
		expect(parts.join(' ')).not.toContain('`');
	});

	it('builds TTS request options without double speed scaling', () => {
		const opts = buildTtsRequestOptions(
			{
				audio: {
					tts: {
						voice: 'fr-FR-DeniseNeural',
						speed: 1.25,
						serverSpeedSupported: true,
						pitch: '+10Hz',
						extraParams: { format: 'mp3' }
					}
				}
			},
			{}
		);
		expect(opts.voiceId).toBe('fr-FR-DeniseNeural');
		expect(opts.serverOptions.speed).toBe(1.25);
		expect(opts.serverOptions.pitch).toBe('+10Hz');
		expect(opts.serverOptions.extraParams).toEqual({ format: 'mp3' });
		expect(opts.clientPlaybackRate).toBe(1);

		const clientSpeed = buildTtsRequestOptions(
			{ audio: { tts: { playbackRate: 1.5, serverSpeedSupported: false } } },
			{ audio: { tts: { voice: 'alloy' } } }
		);
		expect(clientSpeed.voiceId).toBe('alloy');
		expect(clientSpeed.serverOptions.speed).toBeUndefined();
		expect(clientSpeed.clientPlaybackRate).toBe(1.5);
	});
});
