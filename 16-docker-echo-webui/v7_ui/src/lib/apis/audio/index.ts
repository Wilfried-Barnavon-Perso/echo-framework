// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { AUDIO_API_BASE_URL, ECHO_API_BASE_URL } from '$lib/constants';
import { ApiError, apiRequest, buildAuthHeaders } from '../http';

export interface EchoTtsVoice {
	id: string;
	name: string;
	locale: string;
	gender: 'female' | 'male' | 'neutral' | 'unknown';
	multilingual: boolean;
}

export interface EchoTtsRangeSpec {
	min: number;
	max: number;
	step: number;
	default: number;
	unit: string;
}

export interface EchoTtsCapabilities {
	output_mime: string;
	supports_voice: boolean;
	voice_mode: 'enum' | 'freeform' | 'none';
	default_voice: string;
	speed: EchoTtsRangeSpec | null;
	pitch: EchoTtsRangeSpec | null;
	extra_options: Record<string, unknown>[];
	supports_voice_refresh?: boolean;
	voice_cache_ttl_default_sec?: number | null;
	voice_cache_ttl_choices_sec?: number[];
}

export interface EchoTtsCapabilitiesResponse {
	available: boolean;
	engine_id: string;
	engine_label: string;
	model_id: string;
	capabilities: EchoTtsCapabilities | null;
	voices: EchoTtsVoice[];
	voices_from_fallback?: boolean;
}

export interface TranscriptionResponse {
	text: string;
	[key: string]: unknown;
}

export interface SpeechSynthesisPayload {
	input: string;
	voice?: string;
	model?: string;
	speed?: number;
	pitch?: string | number;
	extraParams?: Record<string, unknown>;
}

export async function transcribeAudio(
	token: string,
	file: File | Blob,
	language?: string
): Promise<TranscriptionResponse> {
	const data = new FormData();
	if (file instanceof File) {
		data.append('file', file);
	} else {
		data.append('file', file, 'recording.webm');
	}
	if (language) {
		data.append('language', language);
	}
	return apiRequest<TranscriptionResponse>(`${AUDIO_API_BASE_URL}/transcriptions`, {
		method: 'POST',
		token,
		body: data
	});
}

export async function synthesizeOpenAISpeech(
	token: string,
	payload: SpeechSynthesisPayload,
	signal?: AbortSignal
): Promise<Response> {
	const { extraParams, input, voice = 'alloy', model, speed, pitch } = payload;
	const body: Record<string, unknown> = {
		...(extraParams ?? {}),
		input,
		voice
	};
	if (model) body.model = model;
	if (speed !== undefined) body.speed = speed;
	if (pitch !== undefined && pitch !== '') body.pitch = pitch;

	const res = await fetch(`${AUDIO_API_BASE_URL}/speech`, {
		method: 'POST',
		credentials: 'include',
		signal,
		headers: buildAuthHeaders(token, undefined, true),
		body: JSON.stringify(body)
	});
	if (!res.ok) {
		let detail: unknown = null;
		let message = `HTTP ${res.status}`;
		try {
			detail = await res.json();
			const maybeDetail = (detail as { detail?: unknown })?.detail;
			if (typeof maybeDetail === 'string' && maybeDetail) message = maybeDetail;
		} catch {
			// Preserve HTTP status error message when body is not JSON.
		}
		throw new ApiError(message, res.status, detail);
	}
	return res;
}

export async function getTtsCapabilities(
	token = '',
	opts?: { refresh?: boolean; cacheTtlSec?: number | null }
): Promise<EchoTtsCapabilitiesResponse | null> {
	const params = new URLSearchParams();
	if (opts?.refresh) params.set('refresh', 'true');
	if (opts?.cacheTtlSec !== undefined && opts?.cacheTtlSec !== null) {
		params.set('cache_ttl_sec', String(opts.cacheTtlSec));
	}
	const qs = params.toString();
	try {
		return await apiRequest<EchoTtsCapabilitiesResponse>(
			`${ECHO_API_BASE_URL}/audio/tts/capabilities${qs ? `?${qs}` : ''}`,
			{ method: 'GET', token }
		);
	} catch {
		return null;
	}
}
