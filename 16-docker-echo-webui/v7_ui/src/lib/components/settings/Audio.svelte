<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { settings } from '$lib/stores';
	import { echoLlmCatalog } from '$lib/stores/echo';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		ttsCapabilitiesLoader,
		ttsPreviewFn,
		saveAudioSettings
	}: {
		ttsCapabilitiesLoader?: () => Promise<{ voices?: Array<{ id: string; name?: string }> } | null>;
		ttsPreviewFn?: (payload: { text: string; voice: string; rate: number; pitch: number }) => Promise<void>;
		saveAudioSettings?: (patch: Record<string, unknown>) => Promise<void> | void;
	} = $props();

	let sttLang = $state('fr');
	let autoSend = $state(false);
	let autoPlayback = $state(false);
	let ttsVoice = $state('');
	let ttsRate = $state(1);
	let ttsPitch = $state(1);
	let voices = $state<Array<{ id: string; name?: string }>>([]);
	let previewing = $state(false);

	const sttSummary = $derived(
		$echoLlmCatalog?.effective_bindings?.MODEL_HERMES?.model_id ||
			$echoLlmCatalog?.effective_bindings?.MODEL_HERMES?.engine_id ||
			'—'
	);
	const ttsSummary = $derived(
		$echoLlmCatalog?.effective_bindings?.MODEL_PEITHO?.model_id ||
			$echoLlmCatalog?.effective_bindings?.MODEL_PEITHO?.engine_id ||
			'—'
	);

	$effect(() => {
		const audioCfg = ($settings?.audio ?? {}) as Record<string, unknown>;
		const sttCfg = (audioCfg.stt ?? {}) as Record<string, unknown>;
		const ttsCfg = (audioCfg.tts ?? {}) as Record<string, unknown>;
		sttLang = String(sttCfg.language ?? 'fr');
		autoSend = Boolean(sttCfg.autoSend);
		autoPlayback = Boolean(ttsCfg.autoPlayback);
		ttsVoice = String(ttsCfg.voice ?? '');
		ttsRate = Number(ttsCfg.playbackRate ?? 1);
		ttsPitch = Number(ttsCfg.pitch ?? 1);
	});

	$effect(() => {
		if (!ttsCapabilitiesLoader) return;
		void ttsCapabilitiesLoader()
			.then((res) => {
				voices = Array.isArray(res?.voices) ? res.voices : [];
			})
			.catch(() => {
				voices = [];
			});
	});

	async function persist(patch: Record<string, unknown>) {
		const currentAudio = ($settings?.audio ?? {}) as Record<string, unknown>;
		const nextAudio = {
			...currentAudio,
			stt: {
				...((currentAudio.stt ?? {}) as Record<string, unknown>),
				language: sttLang,
				autoSend
			},
			tts: {
				...((currentAudio.tts ?? {}) as Record<string, unknown>),
				voice: ttsVoice,
				autoPlayback,
				playbackRate: ttsRate,
				pitch: ttsPitch
			},
			...patch
		};
		await saveAudioSettings?.({ audio: nextAudio });
	}

	async function previewTts() {
		if (!ttsPreviewFn) {
			toast.info(
				$i18n.t('echo.audio.tts_preview_unavailable', {
					defaultValue: 'Aperçu TTS disponible après raccordement du service audio.'
				})
			);
			return;
		}
		previewing = true;
		try {
			await ttsPreviewFn({
				text: $i18n.t('echo.audio.tts_preview_default_text', {
					defaultValue: 'Synthèse vocale ECHO opérationnelle.'
				}),
				voice: ttsVoice,
				rate: ttsRate,
				pitch: ttsPitch
			});
		} catch {
			toast.error($i18n.t('echo.audio.tts_preview_error', { defaultValue: 'Échec de l’aperçu vocal.' }));
		} finally {
			previewing = false;
		}
	}
</script>

<div class="space-y-4 text-xs text-gray-800 dark:text-gray-200">
	<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
		{$i18n.t('echo.settings.tab_audio', { defaultValue: 'Audio' })}
	</h3>

	<div class="grid gap-2 sm:grid-cols-2">
		<div class="rounded-xl border border-gray-200/80 p-3 dark:border-gray-800">
			<div class="text-[11px] text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.audio.stt_engine_label', { defaultValue: 'Moteur STT (Hermes)' })}
			</div>
			<div class="mt-0.5 truncate font-mono text-xs">{sttSummary}</div>
		</div>
		<div class="rounded-xl border border-gray-200/80 p-3 dark:border-gray-800">
			<div class="text-[11px] text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.audio.tts_engine_label', { defaultValue: 'Moteur TTS (Peitho)' })}
			</div>
			<div class="mt-0.5 truncate font-mono text-xs">{ttsSummary}</div>
		</div>
	</div>

	<section class="space-y-3 rounded-xl border border-gray-200/80 p-3.5 dark:border-gray-800">
		<div class="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
			<label for="settings-audio-stt-lang" class="font-medium">
				{$i18n.t('echo.audio.stt_language_label', { defaultValue: 'Langue STT' })}
			</label>
			<select
				id="settings-audio-stt-lang"
				name="sttLanguage"
				bind:value={sttLang}
				onchange={() => void persist({})}
				class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none sm:w-44 dark:border-gray-700 dark:bg-gray-800"
			>
				<option value="fr">Français</option>
				<option value="en">English</option>
				<option value="es">Español</option>
				<option value="de">Deutsch</option>
				<option value="it">Italiano</option>
				<option value="pt">Português</option>
			</select>
		</div>

		<label for="settings-audio-auto-send" class="flex cursor-pointer items-center justify-between gap-3">
			<span>{$i18n.t('echo.audio.stt_auto_send', { defaultValue: 'Envoi automatique après dictée' })}</span>
			<input
				id="settings-audio-auto-send"
				name="sttAutoSend"
				type="checkbox"
				bind:checked={autoSend}
				onchange={() => void persist({})}
				class="size-4 accent-gray-900 dark:accent-white"
			/>
		</label>

		<label for="settings-audio-auto-play" class="flex cursor-pointer items-center justify-between gap-3">
			<span>{$i18n.t('echo.audio.tts_auto_play', { defaultValue: 'Lecture automatique des réponses' })}</span>
			<input
				id="settings-audio-auto-play"
				name="ttsAutoPlayback"
				type="checkbox"
				bind:checked={autoPlayback}
				onchange={() => void persist({})}
				class="size-4 accent-gray-900 dark:accent-white"
			/>
		</label>

		{#if voices.length > 0}
			<div class="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
				<label for="settings-audio-voice" class="font-medium">
					{$i18n.t('echo.audio.tts_voice_label', { defaultValue: 'Voix TTS' })}
				</label>
				<select
					id="settings-audio-voice"
					name="ttsVoice"
					bind:value={ttsVoice}
					onchange={() => void persist({})}
					class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none sm:w-52 dark:border-gray-700 dark:bg-gray-800"
				>
					<option value="">—</option>
					{#each voices as voice (voice.id)}
						<option value={voice.id}>{voice.name || voice.id}</option>
					{/each}
				</select>
			</div>
		{/if}

		<div class="flex items-center justify-between gap-3">
			<label for="settings-audio-rate">
				{$i18n.t('echo.audio.tts_rate_label', { defaultValue: 'Vitesse' })} ({ttsRate.toFixed(2)}×)
			</label>
			<input
				id="settings-audio-rate"
				name="ttsRate"
				type="range"
				min="0.5"
				max="2"
				step="0.05"
				bind:value={ttsRate}
				onchange={() => void persist({})}
				class="w-36 accent-gray-900 dark:accent-white"
			/>
		</div>

		<div class="flex items-center justify-between gap-3">
			<label for="settings-audio-pitch">
				{$i18n.t('echo.audio.tts_pitch_label', { defaultValue: 'Hauteur' })} ({ttsPitch.toFixed(2)})
			</label>
			<input
				id="settings-audio-pitch"
				name="ttsPitch"
				type="range"
				min="0.5"
				max="1.5"
				step="0.05"
				bind:value={ttsPitch}
				onchange={() => void persist({})}
				class="w-36 accent-gray-900 dark:accent-white"
			/>
		</div>

		<div class="flex justify-end pt-1">
			<button
				type="button"
				disabled={previewing}
				onclick={() => void previewTts()}
				class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.audio.tts_preview_play', { defaultValue: 'Écouter un aperçu' })}
			</button>
		</div>
	</section>
</div>
