<script lang="ts">
	import { createEventDispatcher, onDestroy, onMount, getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';

	import { config, settings } from '$lib/stores';
	import {
		getEchoTtsCapabilities,
		synthesizeOpenAISpeech,
		type EchoTtsCapabilitiesResponse,
		type EchoTtsVoice
	} from '$lib/apis/audio';
	import { echoLlmCatalog, refreshEchoLlmCatalog } from '$lib/stores/echo';

	import Switch from '$lib/components/common/Switch.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import ArrowPath from '$lib/components/icons/ArrowPath.svelte';
	import UserSettingRow from './UserSettingRow.svelte';
	import UserSettingSection from './UserSettingSection.svelte';
	import SchemaOptionsForm from './llm_auth/SchemaOptionsForm.svelte';
	const dispatch = createEventDispatcher();

	const i18n: Writable<i18nType> = getContext('i18n');

	export let saveSettings: Function;

	const ECHO_OFFICIAL_LANGS = ['fr', 'en', 'es', 'de', 'it', 'pt'];
	const MAX_PREVIEW_CHARS = 300;

	// Audio
	let speechAutoSend = false;
	let responseAutoPlayback = false;

	let STTLanguage = '';

	// Audio speed control & dynamic TTS capabilities
	let playbackRate = 1;
	let ttsCapData: EchoTtsCapabilitiesResponse | null = null;
	let ttsCapLoading = false;
	let ttsVoicesRefreshing = false;
	let voice = '';
	let voiceSearch = '';
	let voiceCacheTtlSec: number | null = null;
	let pitch: number | null = null;
	let extraParams: Record<string, any> = {};
	let lastLoadedTtsSig: string | null = null;
	let mounted = false;
	let ttsReqSeq = 0;

	// Aperçu / écoute rapide de la voix TTS
	let previewText = '';
	let previewLoading = false;
	let previewPlaying = false;
	let previewAudio: HTMLAudioElement | null = null;
	let previewObjectUrl: string | null = null;
	let previewAbortController: AbortController | null = null;
	let previewSeq = 0;
	let lastPreviewVoice: string | null = null;

	const clampNumber = (value: number, min: number, max: number): number =>
		Math.min(max, Math.max(min, value));

	const parseNumericPitch = (raw: unknown, fallback: number): number => {
		if (typeof raw === 'number' && Number.isFinite(raw)) return raw;
		if (typeof raw === 'string') {
			const m = raw.trim().match(/^[+-]?\d+(?:\.\d+)?/);
			if (m) {
				const parsed = parseFloat(m[0]);
				if (Number.isFinite(parsed)) return parsed;
			}
		}
		return fallback;
	};

	const getVoiceLangPrefix = (v: EchoTtsVoice): string =>
		(v.locale || '').split(/[-_]/)[0].toLowerCase();

	const formatLangLabel = (langCode: string, uiLang: string): string => {
		try {
			const dn = new Intl.DisplayNames([uiLang || 'en'], { type: 'language' });
			const label = dn.of(langCode);
			if (label) {
				return label.charAt(0).toLocaleUpperCase(uiLang || 'en') + label.slice(1);
			}
		} catch {
			// Repli sur le code ISO en majuscules si Intl.DisplayNames échoue
		}
		return langCode.toUpperCase();
	};

	const formatGenderLabel = (gender: EchoTtsVoice['gender'], t: i18nType['t']): string => {
		if (gender === 'female') return t('echo.audio.gender_female');
		if (gender === 'male') return t('echo.audio.gender_male');
		if (gender === 'neutral') return t('echo.audio.gender_neutral');
		return '';
	};

	const formatTtlLabel = (sec: number, t: i18nType['t']): string => {
		if (sec === 0) return t('echo.audio.tts_voice_cache_ttl_manual');
		if (sec % 86400 === 0 && sec >= 604800) {
			return t('echo.audio.tts_voice_cache_ttl_days', { count: sec / 86400 });
		}
		if (sec % 3600 === 0) {
			return t('echo.audio.tts_voice_cache_ttl_hours', { count: sec / 3600 });
		}
		return `${sec}s`;
	};

	const formatVoiceOptionLabel = (
		v: EchoTtsVoice,
		uiLang: string,
		t: i18nType['t']
	): string => {
		const localePart = v.multilingual
			? t('echo.audio.voice_group_multilingual')
			: v.locale || '';
		const genderPart = formatGenderLabel(v.gender, t);
		const base = localePart ? `${v.name} — ${localePart}` : v.name;
		return genderPart ? `${base} (${genderPart})` : base;
	};

	const buildVoiceGroups = (
		voices: EchoTtsVoice[],
		uiLang: string,
		t: i18nType['t']
	): { key: string; label: string; voices: EchoTtsVoice[] }[] => {
		const multilingual: EchoTtsVoice[] = [];
		const byOfficial = new Map<string, EchoTtsVoice[]>();
		const other: EchoTtsVoice[] = [];

		for (const v of voices) {
			if (v.multilingual) {
				multilingual.push(v);
				continue;
			}
			const lang = getVoiceLangPrefix(v);
			if (ECHO_OFFICIAL_LANGS.includes(lang)) {
				const bucket = byOfficial.get(lang) ?? [];
				bucket.push(v);
				byOfficial.set(lang, bucket);
			} else {
				other.push(v);
			}
		}

		const groups: { key: string; label: string; voices: EchoTtsVoice[] }[] = [];
		if (multilingual.length > 0) {
			groups.push({
				key: 'multilingual',
				label: t('echo.audio.voice_group_multilingual'),
				voices: multilingual
			});
		}
		for (const lang of ECHO_OFFICIAL_LANGS) {
			const bucket = byOfficial.get(lang);
			if (bucket && bucket.length > 0) {
				groups.push({
					key: `lang:${lang}`,
					label: formatLangLabel(lang, uiLang),
					voices: bucket
				});
			}
		}
		if (other.length > 0) {
			groups.push({
				key: 'other',
				label: t('echo.audio.voice_group_other'),
				voices: other
			});
		}
		return groups;
	};

	const stopPreview = () => {
		previewSeq += 1;
		if (previewAbortController) {
			previewAbortController.abort();
			previewAbortController = null;
		}
		if (previewAudio) {
			previewAudio.onended = null;
			previewAudio.onerror = null;
			previewAudio.pause();
			previewAudio.src = '';
			previewAudio = null;
		}
		if (previewObjectUrl) {
			URL.revokeObjectURL(previewObjectUrl);
			previewObjectUrl = null;
		}
		previewLoading = false;
		previewPlaying = false;
	};

	const togglePreview = async () => {
		if (previewPlaying || previewLoading) {
			stopPreview();
			return;
		}
		const text = previewText.trim().slice(0, MAX_PREVIEW_CHARS);
		if (!text) return;

		const mySeq = ++previewSeq;
		const controller = new AbortController();
		previewAbortController = controller;
		previewLoading = true;

		const effectiveVoice =
			voice || ttsCapabilities?.default_voice || $config?.audio?.tts?.voice || '';
		const clientRate = ttsCapabilities?.speed ? 1 : playbackRate;
		const serverOptions: {
			speed?: number;
			pitch?: string | number;
			extraParams?: Record<string, any>;
			signal?: AbortSignal;
		} = {
			...(ttsCapabilities?.speed ? { speed: playbackRate } : {}),
			...(ttsCapabilities?.pitch && pitch !== null && Number.isFinite(Number(pitch))
				? {
						pitch: `${Math.round(Number(pitch)) >= 0 ? '+' : ''}${Math.round(Number(pitch))}${ttsCapabilities.pitch.unit || 'Hz'}`
					}
				: {}),
			...(Object.keys(extraParams).length > 0 ? { extraParams } : {}),
			signal: controller.signal
		};

		try {
			const res = await synthesizeOpenAISpeech(
				localStorage.token,
				effectiveVoice,
				text,
				undefined,
				serverOptions
			);
			if (mySeq !== previewSeq || controller.signal.aborted) return;
			if (!res) {
				throw new Error('preview_failed');
			}
			const blob = await res.blob();
			if (mySeq !== previewSeq || controller.signal.aborted) return;

			const url = URL.createObjectURL(blob);
			previewObjectUrl = url;
			const audio = new Audio(url);
			audio.playbackRate = clientRate;
			audio.onended = () => {
				if (mySeq === previewSeq) stopPreview();
			};
			audio.onerror = () => {
				if (mySeq === previewSeq) {
					stopPreview();
					toast.error($i18n.t('echo.audio.tts_preview_error'));
				}
			};
			previewAudio = audio;
			previewAbortController = null;
			previewLoading = false;
			previewPlaying = true;
			await audio.play();
		} catch (err: any) {
			if (err?.name === 'AbortError' || mySeq !== previewSeq || controller.signal.aborted) {
				return;
			}
			stopPreview();
			toast.error($i18n.t('echo.audio.tts_preview_error'));
		}
	};

	const applyTtsCapabilities = (
		data: EchoTtsCapabilitiesResponse | null,
		preserveLocalTtl = false
	) => {
		if (!data) {
			pitch = null;
			extraParams = {};
			voiceCacheTtlSec = null;
			return;
		}
		const caps = data.capabilities;
		const voices = data.voices ?? [];
		const savedTts = $settings?.audio?.tts;
		const savedVoice = typeof savedTts?.voice === 'string' ? savedTts.voice : '';
		const sameEngine = Boolean(
			savedTts?.engineId && data.engine_id && savedTts.engineId === data.engine_id
		);
		const compatibleWithoutEngineId =
			!savedTts?.engineId &&
			Boolean(savedVoice) &&
			(caps?.voice_mode === 'freeform' || voices.some((v) => v.id === savedVoice));

		if (savedVoice && (sameEngine || compatibleWithoutEngineId)) {
			voice = savedVoice;
		} else {
			voice = caps?.default_voice || voices[0]?.id || '';
		}

		const ttlChoices = caps?.voice_cache_ttl_choices_sec ?? [];
		if (ttlChoices.length > 0) {
			const savedTtl = savedTts?.voiceCacheTtlSec;
			if (preserveLocalTtl && voiceCacheTtlSec !== null && ttlChoices.includes(voiceCacheTtlSec)) {
				// Conserve la durée TTL choisie avant enregistrement.
			} else if (typeof savedTtl === 'number' && ttlChoices.includes(savedTtl)) {
				voiceCacheTtlSec = savedTtl;
			} else if (
				typeof caps?.voice_cache_ttl_default_sec === 'number' &&
				ttlChoices.includes(caps.voice_cache_ttl_default_sec)
			) {
				voiceCacheTtlSec = caps.voice_cache_ttl_default_sec;
			} else {
				voiceCacheTtlSec = caps?.voice_cache_ttl_default_sec ?? ttlChoices[0];
			}
		} else {
			voiceCacheTtlSec = null;
		}

		if (caps?.speed) {
			const rawSpeed = savedTts?.speed ?? savedTts?.playbackRate ?? caps.speed.default;
			const numericSpeed =
				typeof rawSpeed === 'number' && Number.isFinite(rawSpeed)
					? rawSpeed
					: caps.speed.default;
			playbackRate = clampNumber(numericSpeed, caps.speed.min, caps.speed.max);
		} else {
			playbackRate = savedTts?.playbackRate ?? 1;
		}

		if (caps?.pitch) {
			const parsed = parseNumericPitch(savedTts?.pitch, caps.pitch.default);
			pitch = clampNumber(parsed, caps.pitch.min, caps.pitch.max);
		} else {
			pitch = null;
		}

		if ((caps?.extra_options ?? []).length > 0) {
			extraParams =
				savedTts?.extraParams && typeof savedTts.extraParams === 'object'
					? { ...savedTts.extraParams }
					: {};
		} else {
			extraParams = {};
		}
	};

	const loadTtsCapabilities = async (sig: string, opts?: { refresh?: boolean }) => {
		lastLoadedTtsSig = sig;
		const reqId = ++ttsReqSeq;
		const isRefresh = Boolean(opts?.refresh);
		if (isRefresh) {
			ttsVoicesRefreshing = true;
		} else {
			ttsCapLoading = true;
		}
		try {
			const data = await getEchoTtsCapabilities(localStorage.token, {
				refresh: isRefresh,
				cacheTtlSec: voiceCacheTtlSec
			});
			if (reqId !== ttsReqSeq) return;
			ttsCapData = data;
			applyTtsCapabilities(data, isRefresh);
			if (isRefresh && data?.voices_from_fallback) {
				toast.warning($i18n.t('echo.audio.tts_voice_refresh_fallback'));
			}
		} finally {
			if (reqId === ttsReqSeq) {
				ttsCapLoading = false;
				ttsVoicesRefreshing = false;
			}
		}
	};

	const setResponseAutoPlayback = async (enabled: boolean) => {
		responseAutoPlayback = enabled;
		saveSettings({ responseAutoPlayback: responseAutoPlayback });
	};

	const setSpeechAutoSend = async (enabled: boolean) => {
		speechAutoSend = enabled;
		saveSettings({ speechAutoSend: speechAutoSend });
	};

	onMount(async () => {
		playbackRate = $settings.audio?.tts?.playbackRate ?? 1;
		speechAutoSend = $settings.speechAutoSend ?? false;
		responseAutoPlayback = $settings.responseAutoPlayback ?? false;
		if (typeof $settings.audio?.tts?.voiceCacheTtlSec === 'number') {
			voiceCacheTtlSec = $settings.audio.tts.voiceCacheTtlSec;
		}
		previewText = $i18n.t('echo.audio.tts_preview_default_text');

		STTLanguage = $settings?.audio?.stt?.language ?? '';
		mounted = true;

		void refreshEchoLlmCatalog();
		await loadTtsCapabilities(ttsEngineSig);
	});

	onDestroy(() => {
		stopPreview();
	});

	$: sttSlot = ($echoLlmCatalog?.logical_models ?? []).find((m) => m.role === 'stt');
	$: sttSlotKey = sttSlot?.key ?? 'MODEL_HERMES';
	$: sttBinding = $echoLlmCatalog?.effective_bindings?.[sttSlotKey];
	$: sttModelId = sttBinding?.tech_model_id || sttBinding?.model_id || '';
	$: sttEngineLabel =
		($echoLlmCatalog?.engines ?? []).find((e) => e.engine_id === sttBinding?.engine_id)?.label ||
		sttBinding?.engine_id ||
		'';
	$: sttFallbackLabel = sttSlot?.label_i18n ? $i18n.t(sttSlot.label_i18n) : (sttSlot?.label || sttSlotKey);
	$: sttSummary = sttBinding
		? `${sttEngineLabel}${sttModelId ? ` · ${sttModelId}` : ''}`
		: sttFallbackLabel;

	$: ttsSlot = ($echoLlmCatalog?.logical_models ?? []).find((m) => m.role === 'tts');
	$: ttsSlotKey = ttsSlot?.key ?? 'MODEL_PEITHO';
	$: ttsBinding = $echoLlmCatalog?.effective_bindings?.[ttsSlotKey];
	$: ttsModelId = ttsBinding?.tech_model_id || ttsBinding?.model_id || '';
	$: ttsEngineLabel =
		($echoLlmCatalog?.engines ?? []).find((e) => e.engine_id === ttsBinding?.engine_id)?.label ||
		ttsBinding?.engine_id ||
		'';
	$: ttsFallbackLabel = ttsSlot?.label_i18n ? $i18n.t(ttsSlot.label_i18n) : (ttsSlot?.label || ttsSlotKey);
	$: ttsSummary = ttsBinding
		? `${ttsEngineLabel}${ttsModelId ? ` · ${ttsModelId}` : ''}`
		: ttsFallbackLabel;

	$: ttsEngineSig = `${ttsBinding?.engine_id ?? ''}:${ttsModelId}`;
	$: if (
		mounted &&
		!ttsCapLoading &&
		!ttsVoicesRefreshing &&
		lastLoadedTtsSig !== null &&
		ttsEngineSig !== lastLoadedTtsSig
	) {
		const sigEngine = ttsBinding?.engine_id ?? '';
		if (
			lastLoadedTtsSig === ':' &&
			ttsCapData &&
			ttsCapData.engine_id === sigEngine &&
			ttsCapData.model_id === ttsModelId
		) {
			lastLoadedTtsSig = ttsEngineSig;
		} else {
			void loadTtsCapabilities(ttsEngineSig);
		}
	}

	$: if (voice !== lastPreviewVoice) {
		if (lastPreviewVoice !== null && (previewPlaying || previewLoading)) {
			stopPreview();
		}
		lastPreviewVoice = voice;
	}

	$: ttsCapabilities = ttsCapData?.capabilities ?? null;
	$: voiceCacheTtlChoices = ttsCapabilities?.voice_cache_ttl_choices_sec ?? [];
	$: ttsVoices = ttsCapData?.voices ?? [];
	$: normalizedVoiceQuery = voiceSearch.trim().toLowerCase();
	$: filteredVoices = !normalizedVoiceQuery
		? ttsVoices
		: ttsVoices.filter((v) => {
				const langPrefix = getVoiceLangPrefix(v);
				const langLabel = langPrefix ? formatLangLabel(langPrefix, $i18n.language) : '';
				const genderLabel = formatGenderLabel(v.gender, $i18n.t);
				return (
					v.id.toLowerCase().includes(normalizedVoiceQuery) ||
					v.name.toLowerCase().includes(normalizedVoiceQuery) ||
					(v.locale || '').toLowerCase().includes(normalizedVoiceQuery) ||
					langLabel.toLowerCase().includes(normalizedVoiceQuery) ||
					genderLabel.toLowerCase().includes(normalizedVoiceQuery)
				);
			});
	$: voiceGroups = buildVoiceGroups(filteredVoices, $i18n.language, $i18n.t);
</script>

<form
	id="tab-audio"
	class="flex flex-col h-full justify-between text-sm"
	on:submit|preventDefault={async () => {
		const ttsPayload: Record<string, any> = {
			playbackRate: playbackRate,
			voice: voice || undefined,
			defaultVoice: $config?.audio?.tts?.voice,
			serverSpeedSupported: Boolean(ttsCapabilities?.speed),
			engineId: ttsCapData?.engine_id || undefined
		};
		if (ttsCapabilities?.speed) {
			ttsPayload.speed = playbackRate;
		}
		if (ttsCapabilities?.pitch && pitch !== null && Number.isFinite(Number(pitch))) {
			const rounded = Math.round(Number(pitch));
			ttsPayload.pitch = `${rounded >= 0 ? '+' : ''}${rounded}${ttsCapabilities.pitch.unit || 'Hz'}`;
		}
		if (Object.keys(extraParams).length > 0) {
			ttsPayload.extraParams = extraParams;
		}
		if (voiceCacheTtlSec !== null) {
			ttsPayload.voiceCacheTtlSec = voiceCacheTtlSec;
		}
		saveSettings({
			audio: {
				stt: {
					language: STTLanguage !== '' ? STTLanguage : undefined
				},
				tts: ttsPayload
			}
		});
		dispatch('save');
	}}
>
	<h2 class="text-sm font-medium text-gray-900 dark:text-white mb-4">
		{$i18n.t('settings.personal.audio.title')}
	</h2>

	<div class="flex-1 min-h-0 overflow-y-auto scrollbar-hover pr-1.5">
		<UserSettingSection title={$i18n.t('settings.personal.audio.sections.sttSettings.title')} first>
			<UserSettingRow
				label={$i18n.t('settings.personal.audio.language.label')}
				description={$i18n.t('settings.personal.audio.language.description')}
			>
				<Tooltip
					content={$i18n.t(
						'The language of the input audio. Supplying the input language in ISO-639-1 (e.g. en) format will improve accuracy and latency. Leave blank to automatically detect the language.'
					)}
					placement="top"
				>
					<input
						type="text"
						bind:value={STTLanguage}
						aria-label={$i18n.t('Speech-to-Text Language')}
						placeholder={$i18n.t('e.g. en')}
						class="h-7 w-24 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-right text-xs text-gray-700 outline-hidden transition-colors placeholder:text-gray-300 focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:placeholder:text-gray-700 dark:focus:border-blue-500"
					/>
				</Tooltip>
			</UserSettingRow>

			<UserSettingRow
				let:labelId
				label={$i18n.t('settings.personal.audio.instantAutoSendAfterVoiceTranscription.label')}
				description={$i18n.t(
					'settings.personal.audio.instantAutoSendAfterVoiceTranscription.description'
				)}
			>
				<Switch
					ariaLabelledbyId={labelId}
					state={speechAutoSend}
					ariaLabel={$i18n.t(
						'settings.personal.audio.instantAutoSendAfterVoiceTranscription.label'
					)}
					on:change={(event) => {
						setSpeechAutoSend(event.detail);
					}}
				/>
			</UserSettingRow>
		</UserSettingSection>

		<UserSettingSection title={$i18n.t('settings.personal.audio.sections.ttsSettings.title')}>
			<UserSettingRow
				let:labelId
				label={$i18n.t('settings.personal.audio.autoPlaybackResponse.label')}
				description={$i18n.t('settings.personal.audio.autoPlaybackResponse.description')}
			>
				<Switch
					ariaLabelledbyId={labelId}
					state={responseAutoPlayback}
					ariaLabel={$i18n.t('settings.personal.audio.autoPlaybackResponse.label')}
					on:change={(event) => {
						setResponseAutoPlayback(event.detail);
					}}
				/>
			</UserSettingRow>

			<UserSettingRow
				label={$i18n.t('echo.audio.tts_voice_label')}
				description={$i18n.t('echo.audio.tts_voice_description')}
			>
				{#if ttsCapLoading}
					<span class="text-xs text-gray-400 dark:text-gray-500">
						{$i18n.t('echo.audio.tts_voice_loading')}
					</span>
				{:else if !ttsCapData?.available}
					<span class="text-xs text-gray-400 dark:text-gray-500">
						{$i18n.t('echo.audio.tts_voice_unavailable')}
					</span>
				{:else if ttsCapabilities?.supports_voice && ttsCapabilities.voice_mode === 'enum'}
					<div class="flex flex-col items-end gap-1.5">
						{#if ttsVoices.length > 20}
							<input
								type="text"
								bind:value={voiceSearch}
								aria-label={$i18n.t('echo.audio.tts_voice_search_placeholder')}
								placeholder={$i18n.t('echo.audio.tts_voice_search_placeholder')}
								class="h-7 w-56 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-xs text-gray-700 outline-hidden transition-colors placeholder:text-gray-400 focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:placeholder:text-gray-600 dark:focus:border-blue-500"
							/>
						{/if}
						<div class="flex items-center gap-1.5">
							<select
								bind:value={voice}
								aria-label={$i18n.t('echo.audio.tts_voice_label')}
								class="h-7 w-56 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-xs text-gray-700 outline-hidden transition-colors focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:focus:border-blue-500"
							>
								{#each voiceGroups as group (group.key)}
									<optgroup label={group.label}>
										{#each group.voices as v (v.id)}
											<option value={v.id}>
												{formatVoiceOptionLabel(v, $i18n.language, $i18n.t)}
											</option>
										{/each}
									</optgroup>
								{/each}
							</select>
							{#if ttsCapabilities?.supports_voice_refresh}
								<Tooltip content={$i18n.t('echo.audio.tts_voice_refresh')} placement="top">
									<button
										type="button"
										disabled={ttsVoicesRefreshing || ttsCapLoading}
										aria-label={$i18n.t('echo.audio.tts_voice_refresh')}
										on:click={() => loadTtsCapabilities(ttsEngineSig, { refresh: true })}
										class="flex size-7 shrink-0 items-center justify-center rounded-full border border-gray-100/50 bg-gray-50/40 text-gray-600 transition-colors hover:border-blue-400 hover:text-gray-900 disabled:cursor-not-allowed disabled:opacity-50 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:hover:border-blue-500 dark:hover:text-white"
									>
										<ArrowPath className={ttsVoicesRefreshing ? 'size-3.5 animate-spin' : 'size-3.5'} />
									</button>
								</Tooltip>
							{/if}
						</div>
					</div>
				{:else if ttsCapabilities?.supports_voice && ttsCapabilities.voice_mode === 'freeform'}
					<div class="flex flex-col items-end">
						<div class="flex items-center gap-1.5">
							<input
								type="text"
								bind:value={voice}
								list="echo-tts-voice-options"
								aria-label={$i18n.t('echo.audio.tts_voice_label')}
								class="h-7 w-56 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-xs text-gray-700 outline-hidden transition-colors focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:focus:border-blue-500"
							/>
							{#if ttsCapabilities?.supports_voice_refresh}
								<Tooltip content={$i18n.t('echo.audio.tts_voice_refresh')} placement="top">
									<button
										type="button"
										disabled={ttsVoicesRefreshing || ttsCapLoading}
										aria-label={$i18n.t('echo.audio.tts_voice_refresh')}
										on:click={() => loadTtsCapabilities(ttsEngineSig, { refresh: true })}
										class="flex size-7 shrink-0 items-center justify-center rounded-full border border-gray-100/50 bg-gray-50/40 text-gray-600 transition-colors hover:border-blue-400 hover:text-gray-900 disabled:cursor-not-allowed disabled:opacity-50 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:hover:border-blue-500 dark:hover:text-white"
									>
										<ArrowPath className={ttsVoicesRefreshing ? 'size-3.5 animate-spin' : 'size-3.5'} />
									</button>
								</Tooltip>
							{/if}
						</div>
						<datalist id="echo-tts-voice-options">
							{#each ttsVoices as v (v.id)}
								<option value={v.id}>
									{formatVoiceOptionLabel(v, $i18n.language, $i18n.t)}
								</option>
							{/each}
						</datalist>
					</div>
				{/if}
			</UserSettingRow>

			{#if voiceCacheTtlChoices.length > 0}
				<UserSettingRow
					label={$i18n.t('echo.audio.tts_voice_cache_ttl_label')}
					description={$i18n.t('echo.audio.tts_voice_cache_ttl_description')}
				>
					<select
						bind:value={voiceCacheTtlSec}
						aria-label={$i18n.t('echo.audio.tts_voice_cache_ttl_label')}
						class="h-7 w-40 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-xs text-gray-700 outline-hidden transition-colors focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:focus:border-blue-500"
					>
						{#each voiceCacheTtlChoices as sec (sec)}
							<option value={sec}>
								{formatTtlLabel(sec, $i18n.t)}
							</option>
						{/each}
					</select>
				</UserSettingRow>
			{/if}

			{#if ttsCapData?.available}
				<UserSettingRow
					className="flex-col !items-stretch !gap-1.5"
					label={$i18n.t('echo.audio.tts_preview_label')}
					description={$i18n.t('echo.audio.tts_preview_description')}
				>
					<div class="flex flex-col gap-1.5">
						<textarea
							bind:value={previewText}
							maxlength={MAX_PREVIEW_CHARS}
							rows="2"
							aria-label={$i18n.t('echo.audio.tts_preview_label')}
							class="w-full resize-none rounded-lg border border-gray-100/50 bg-gray-50/40 px-2.5 py-1.5 text-xs text-gray-700 outline-hidden transition-colors placeholder:text-gray-400 focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:placeholder:text-gray-600 dark:focus:border-blue-500"
						></textarea>
						<div class="flex items-center justify-between gap-2">
							<span class="text-[0.6875rem] text-gray-400 dark:text-gray-500">
								{previewText.length}/{MAX_PREVIEW_CHARS}
							</span>
							<button
								type="button"
								disabled={!previewPlaying && !previewLoading && !previewText.trim()}
								on:click={togglePreview}
								class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg border border-gray-200 bg-white px-2.5 text-xs font-normal text-gray-700 transition hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-white/[0.08] dark:bg-white/[0.04] dark:text-gray-200 dark:hover:bg-white/[0.08]"
							>
								{#if previewPlaying || previewLoading}
									{$i18n.t('echo.audio.tts_preview_stop')}
								{:else}
									{$i18n.t('echo.audio.tts_preview_play')}
								{/if}
							</button>
						</div>
					</div>
				</UserSettingRow>
			{/if}

			<UserSettingRow
				label={$i18n.t('settings.personal.audio.speechPlaybackSpeed.label')}
				description={$i18n.t('settings.personal.audio.speechPlaybackSpeed.description')}
			>
				<div class="relative flex items-center gap-1.5 text-xs text-gray-400 dark:text-gray-600">
					<input
						type="number"
						min={ttsCapabilities?.speed?.min ?? 0.25}
						max={ttsCapabilities?.speed?.max ?? 4}
						step={ttsCapabilities?.speed?.step ?? 0.05}
						bind:value={playbackRate}
						aria-label={$i18n.t('settings.personal.audio.speechPlaybackSpeed.label')}
						class="h-7 w-16 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-right text-xs text-gray-700 outline-hidden transition-colors focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:focus:border-blue-500"
					/>
					{ttsCapabilities?.speed?.unit || 'x'}
				</div>
			</UserSettingRow>

			{#if ttsCapabilities?.pitch !== null && ttsCapabilities?.pitch !== undefined}
				<UserSettingRow
					label={$i18n.t('echo.audio.tts_pitch_label')}
					description={$i18n.t('echo.audio.tts_pitch_description')}
				>
					<div class="relative flex items-center gap-1.5 text-xs text-gray-400 dark:text-gray-600">
						<input
							type="number"
							min={ttsCapabilities.pitch.min}
							max={ttsCapabilities.pitch.max}
							step={ttsCapabilities.pitch.step}
							bind:value={pitch}
							aria-label={$i18n.t('echo.audio.tts_pitch_label')}
							class="h-7 w-16 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-right text-xs text-gray-700 outline-hidden transition-colors focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:focus:border-blue-500"
						/>
						{ttsCapabilities.pitch.unit || 'Hz'}
					</div>
				</UserSettingRow>
			{/if}

			{#if (ttsCapabilities?.extra_options ?? []).length > 0}
				<div class="mt-2">
					<SchemaOptionsForm
						options={ttsCapabilities?.extra_options ?? []}
						scope="model"
						values={extraParams}
						slotRole="tts"
						idPrefix="audio-tts-extra"
						onChange={(k, v) => (extraParams = { ...extraParams, [k]: v })}
					/>
				</div>
			{/if}
		</UserSettingSection>

		<UserSettingSection title={$i18n.t('echo.audio.engine_title')}>
			<UserSettingRow
				label={$i18n.t('echo.audio.voice_call_mode_label')}
				description={$i18n.t('echo.audio.voice_call_mode_description')}
			>
				<span class="font-mono text-xs text-gray-700 dark:text-gray-200">
					Standard — /echo/v1/audio
				</span>
			</UserSettingRow>
			<UserSettingRow label={$i18n.t('echo.audio.stt_engine_label')}>
				<span class="font-mono text-xs text-gray-700 dark:text-gray-200">
					{sttSummary}
				</span>
			</UserSettingRow>
			<UserSettingRow label={$i18n.t('echo.audio.tts_engine_label')}>
				<span class="font-mono text-xs text-gray-700 dark:text-gray-200">
					{ttsSummary}
				</span>
			</UserSettingRow>
			<p class="mt-2 text-[11px] text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.audio.voice_moved_hint')}
			</p>
		</UserSettingSection>
	</div>

	<div class="shrink-0 flex justify-end text-sm font-normal">
		<button
			class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
			type="submit"
		>
			{$i18n.t('Save')}
		</button>
	</div>
</form>
