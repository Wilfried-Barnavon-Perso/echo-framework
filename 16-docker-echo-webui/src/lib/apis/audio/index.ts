import { AUDIO_API_BASE_URL, WEBUI_BASE_URL } from '$lib/constants';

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
	extra_options: any[];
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

export const getEchoTtsCapabilities = async (
	token: string = '',
	opts?: { refresh?: boolean; cacheTtlSec?: number | null }
): Promise<EchoTtsCapabilitiesResponse | null> => {
	try {
		const params = new URLSearchParams();
		if (opts?.refresh) {
			params.set('refresh', 'true');
		}
		if (opts?.cacheTtlSec !== undefined && opts?.cacheTtlSec !== null) {
			params.set('cache_ttl_sec', String(opts.cacheTtlSec));
		}
		const qs = params.toString();
		const res = await fetch(`${WEBUI_BASE_URL}/echo/v1/audio/tts/capabilities${qs ? `?${qs}` : ''}`, {
			method: 'GET',
			headers: {
				Accept: 'application/json',
				...(token ? { Authorization: `Bearer ${token}` } : {})
			}
		});
		if (!res.ok) return null;
		return (await res.json()) as EchoTtsCapabilitiesResponse;
	} catch (err) {
		console.error(err);
		return null;
	}
};

export const buildTtsRequestOptions = (
	settings: any,
	config: any,
	model?: any
): {
	voiceId: string;
	serverOptions: { speed?: number; pitch?: string | number; extraParams?: Record<string, any> };
	clientPlaybackRate: number;
} => {
	const voiceId =
		model?.info?.meta?.tts?.voice ??
		(settings?.audio?.tts?.voice || config?.audio?.tts?.voice || 'en-US-AvaMultilingualNeural');

	const serverSpeedSupported = Boolean(settings?.audio?.tts?.serverSpeedSupported);
	const rawSpeed = settings?.audio?.tts?.speed ?? settings?.audio?.tts?.playbackRate;
	const serverOptions: {
		speed?: number;
		pitch?: string | number;
		extraParams?: Record<string, any>;
	} = {};

	let clientPlaybackRate: number;
	if (
		serverSpeedSupported &&
		typeof rawSpeed === 'number' &&
		Number.isFinite(rawSpeed) &&
		rawSpeed > 0
	) {
		serverOptions.speed = rawSpeed;
		// Évite la double accélération quand la vitesse est déjà appliquée côté serveur.
		clientPlaybackRate = 1;
	} else {
		clientPlaybackRate = settings?.audio?.tts?.playbackRate ?? 1;
	}

	if (settings?.audio?.tts?.pitch !== undefined && settings?.audio?.tts?.pitch !== '') {
		serverOptions.pitch = settings.audio.tts.pitch;
	}

	if (settings?.audio?.tts?.extraParams && typeof settings.audio.tts.extraParams === 'object') {
		serverOptions.extraParams = settings.audio.tts.extraParams;
	}

	return { voiceId, serverOptions, clientPlaybackRate };
};

export const getAudioConfig = async (token: string) => {
	let error = null;

	const res = await fetch(`${AUDIO_API_BASE_URL}/config`, {
		method: 'GET',
		headers: {
			'Content-Type': 'application/json',
			Authorization: `Bearer ${token}`
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			console.error(err);
			error = err.detail;
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export type RealtimeConfig = {
	ENABLED: boolean;
	PROVIDER: 'openai' | 'azure';
	AUTH_TYPE: 'api_key' | 'microsoft_entra_id';
	OPENAI_API_BASE_URL: string;
	OPENAI_API_KEY: string;
	MODEL: string;
	VOICE: string;
	TRANSCRIPTION_MODEL: string;
	INPUT_PARAMS: Record<string, unknown> | null;
	REALTIME_CALL_PROMPT_TEMPLATE: string | null;
};

type AudioConfigForm = {
	tts: Record<string, unknown>;
	stt: Record<string, unknown>;
	realtime?: Partial<RealtimeConfig>;
};

export const updateAudioConfig = async (token: string, payload: AudioConfigForm) => {
	let error = null;

	const res = await fetch(`${AUDIO_API_BASE_URL}/config/update`, {
		method: 'POST',
		headers: {
			'Content-Type': 'application/json',
			Authorization: `Bearer ${token}`
		},
		body: JSON.stringify({
			...payload
		})
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			console.error(err);
			error = err.detail;
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export const transcribeAudio = async (token: string, file: File, language?: string) => {
	const data = new FormData();
	data.append('file', file);
	if (language) {
		data.append('language', language);
	}

	let error = null;
	const res = await fetch(`${AUDIO_API_BASE_URL}/transcriptions`, {
		method: 'POST',
		headers: {
			Accept: 'application/json',
			authorization: `Bearer ${token}`
		},
		body: data
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);
			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export const synthesizeOpenAISpeech = async (
	token: string = '',
	speaker: string = 'alloy',
	text: string = '',
	model?: string,
	options?: {
		speed?: number;
		pitch?: string | number;
		extraParams?: Record<string, any>;
		signal?: AbortSignal;
	}
) => {
	let error = null;

	const res = await fetch(`${AUDIO_API_BASE_URL}/speech`, {
		method: 'POST',
		headers: {
			Authorization: `Bearer ${token}`,
			'Content-Type': 'application/json'
		},
		...(options?.signal ? { signal: options.signal } : {}),
		body: JSON.stringify({
			...(options?.extraParams ?? {}),
			input: text,
			voice: speaker,
			...(model && { model }),
			...(options?.speed !== undefined && { speed: options.speed }),
			...(options?.pitch !== undefined && options.pitch !== '' && { pitch: options.pitch })
		})
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res;
		})
		.catch((err) => {
			if (err?.name === 'AbortError') {
				throw err;
			}
			error = err.detail;
			console.error(err);

			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

interface AvailableModelsResponse {
	models: { name: string; id: string }[] | { id: string }[];
}

export const getModels = async (token: string = ''): Promise<AvailableModelsResponse> => {
	let error = null;

	const res = await fetch(`${AUDIO_API_BASE_URL}/models`, {
		method: 'GET',
		headers: {
			'Content-Type': 'application/json',
			Authorization: `Bearer ${token}`
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);

			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};

export const getVoices = async (token: string = '') => {
	let error = null;

	const res = await fetch(`${AUDIO_API_BASE_URL}/voices`, {
		method: 'GET',
		headers: {
			'Content-Type': 'application/json',
			Authorization: `Bearer ${token}`
		}
	})
		.then(async (res) => {
			if (!res.ok) throw await res.json();
			return res.json();
		})
		.catch((err) => {
			error = err.detail;
			console.error(err);

			return null;
		});

	if (error) {
		throw error;
	}

	return res;
};
