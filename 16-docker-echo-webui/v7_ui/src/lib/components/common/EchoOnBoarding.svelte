<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { APP_NAME, WEBUI_VERSION } from '$lib/constants';
	import BuildVersion from './BuildVersion.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false),
		onStart
	}: {
		show?: boolean;
		onStart?: () => void;
	} = $props();

	const pillars = [
		{ key: 'echo.onboarding.pillar_sovereign', fallback: 'Architecture auto-hébergée et données locales chiffrées.' },
		{ key: 'echo.onboarding.pillar_veracity', fallback: 'Vérification factuelle et traçabilité d’audit continue.' },
		{ key: 'echo.onboarding.pillar_autonomy', fallback: 'Orchestration multi-moteurs et exécution sandboxée.' }
	];

	function finish() {
		if (typeof localStorage !== 'undefined') {
			localStorage.setItem('echo_onboarding_seen_v7', '1');
		}
		show = false;
		onStart?.();
	}
</script>

{#if show}
	<div class="fixed inset-0 z-[170] flex items-center justify-center bg-black/60 p-4">
		<div
			role="dialog"
			aria-modal="true"
			aria-labelledby="echo-onboarding-title"
			class="w-full max-w-lg rounded-2xl border border-gray-200 bg-white p-6 shadow-2xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-4 flex items-center justify-between gap-2">
				<div>
					<h1 id="echo-onboarding-title" class="text-lg font-semibold text-gray-900 dark:text-gray-100">
						{$i18n.t('echo.onboarding.title', { defaultValue: 'Bienvenue dans ECHO Framework' })}
					</h1>
					<p class="text-xs text-gray-500 dark:text-gray-400">
						{APP_NAME} · v{WEBUI_VERSION}
					</p>
				</div>
				<BuildVersion compact />
			</div>

			<p class="mb-4 text-sm text-gray-600 dark:text-gray-300">
				{$i18n.t('echo.onboarding.subtitle', {
					defaultValue: 'Environnement souverain d’orchestration cognitive.'
				})}
			</p>

			<ul class="mb-5 space-y-2">
				{#each pillars as pillar (pillar.key)}
					<li class="rounded-xl border border-gray-200/80 bg-gray-50/70 px-3.5 py-2.5 text-xs text-gray-700 dark:border-gray-800 dark:bg-gray-800/50 dark:text-gray-200">
						{$i18n.t(pillar.key, { defaultValue: pillar.fallback })}
					</li>
				{/each}
			</ul>

			<div class="flex items-center justify-between">
				<span class="text-[11px] text-gray-400">Apache 2.0</span>
				<button
					type="button"
					onclick={finish}
					class="rounded-xl bg-gray-900 px-4 py-2 text-xs font-medium text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
				>
					{$i18n.t('echo.onboarding.start', { defaultValue: 'Commencer' })}
				</button>
			</div>
		</div>
	</div>
{/if}
