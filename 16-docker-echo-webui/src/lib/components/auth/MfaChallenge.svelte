<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { recoverMfaChallenge, verifyMfaChallenge } from '$lib/apis/auths/mfa';
	import type { SessionUser } from '$lib/types';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		token = '',
		onVerified,
		onCancel
	}: {
		token?: string;
		onVerified: (result: SessionUser & { verified?: boolean }) => void;
		onCancel?: () => void;
	} = $props();

	let code = $state('');
	let useRecovery = $state(false);
	let loading = $state(false);
	let errorMsg = $state('');

	async function handleSubmit(event: SubmitEvent) {
		event.preventDefault();
		const cleaned = code.trim();
		if (!cleaned) return;
		loading = true;
		errorMsg = '';
		try {
			const res = useRecovery
				? await recoverMfaChallenge(cleaned, token)
				: await verifyMfaChallenge(cleaned, token);
			onVerified(res);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.mfa.invalid_code');
		} finally {
			loading = false;
		}
	}
</script>

<form class="flex w-full flex-col gap-4" onsubmit={handleSubmit}>
	<div class="text-center">
		<h2 class="text-lg font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.shell.mfa.challenge_title')}
		</h2>
		<p class="mt-1 text-xs text-gray-500 dark:text-gray-400">
			{useRecovery
				? $i18n.t('echo.shell.mfa.recovery_prompt')
				: $i18n.t('echo.shell.mfa.totp_prompt')}
		</p>
	</div>

	{#if errorMsg}
		<div class="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-800 dark:bg-red-950/50 dark:text-red-300" role="alert">
			{errorMsg}
		</div>
	{/if}

	<input
		id="echo-lib-components-auth-mfachallenge-1"
		name="echo-lib-components-auth-mfachallenge-1"
		type="text"
		bind:value={code}
		autocomplete={useRecovery ? 'off' : 'one-time-code'}
		inputmode={useRecovery ? 'text' : 'numeric'}
		placeholder={useRecovery ? 'XXXX-XXXX-XXXX' : '123456'}
		required
		class="w-full rounded-lg border border-gray-300 bg-transparent px-3 py-2.5 text-center font-mono text-base tracking-widest outline-none focus:border-gray-500 dark:border-gray-700"
	/>

	<button
		type="submit"
		disabled={loading || !code.trim()}
		class="w-full rounded-lg bg-gray-900 py-2 text-sm font-medium text-white transition hover:bg-gray-800 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-100"
	>
		{loading ? $i18n.t('echo.shell.common.loading') : $i18n.t('echo.shell.mfa.verify_button')}
	</button>

	<div class="flex items-center justify-between text-xs">
		<button
			type="button"
			class="text-gray-600 underline hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-100"
			onclick={() => {
				useRecovery = !useRecovery;
				code = '';
				errorMsg = '';
			}}
		>
			{useRecovery
				? $i18n.t('echo.shell.mfa.use_totp')
				: $i18n.t('echo.shell.mfa.use_recovery')}
		</button>
		{#if onCancel}
			<button
				type="button"
				class="text-gray-500 hover:text-gray-800 dark:hover:text-gray-200"
				onclick={() => onCancel?.()}
			>
				{$i18n.t('echo.shell.common.cancel')}
			</button>
		{/if}
	</div>
</form>
