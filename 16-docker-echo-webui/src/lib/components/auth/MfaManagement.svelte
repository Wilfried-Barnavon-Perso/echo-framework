<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import {
		confirmMfaEnroll,
		getMfaStatus,
		regenerateMfaRecoveryCodes,
		replaceMfaAuthenticator,
		startMfaEnroll
	} from '$lib/apis/auths/mfa';
	import type { MfaEnrollResponse, MfaStatus } from '$lib/types';
	import MfaRecoveryCodes from './MfaRecoveryCodes.svelte';
	import Badge from '$lib/components/common/Badge.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let { token = '' }: { token?: string } = $props();

	let status = $state<MfaStatus | null>(null);
	let enrollData = $state<MfaEnrollResponse | null>(null);
	let recoveryCodes = $state<string[]>([]);
	let confirmCode = $state('');
	let actionCode = $state('');
	let loading = $state(false);
	let errorMsg = $state('');

	async function loadStatus() {
		loading = true;
		errorMsg = '';
		try {
			status = await getMfaStatus(token);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.errors.generic');
		} finally {
			loading = false;
		}
	}

	onMount(() => {
		void loadStatus();
	});

	async function handleStartEnroll() {
		loading = true;
		errorMsg = '';
		try {
			enrollData = await startMfaEnroll(token);
			confirmCode = '';
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.errors.generic');
		} finally {
			loading = false;
		}
	}

	async function handleConfirmEnroll(event: SubmitEvent) {
		event.preventDefault();
		if (!confirmCode.trim()) return;
		loading = true;
		errorMsg = '';
		try {
			const res = await confirmMfaEnroll(confirmCode.trim(), token);
			if (Array.isArray(res.recovery_codes) && res.recovery_codes.length > 0) {
				recoveryCodes = res.recovery_codes;
			}
			enrollData = null;
			confirmCode = '';
			await loadStatus();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.mfa.invalid_code');
		} finally {
			loading = false;
		}
	}

	async function handleRegenerateCodes() {
		if (!actionCode.trim()) return;
		loading = true;
		errorMsg = '';
		try {
			const res = await regenerateMfaRecoveryCodes(actionCode.trim(), token);
			recoveryCodes = res.recovery_codes ?? [];
			actionCode = '';
			await loadStatus();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.mfa.invalid_code');
		} finally {
			loading = false;
		}
	}

	async function handleReplaceAuthenticator() {
		if (!actionCode.trim()) return;
		loading = true;
		errorMsg = '';
		try {
			enrollData = await replaceMfaAuthenticator(actionCode.trim(), token);
			actionCode = '';
			confirmCode = '';
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.mfa.invalid_code');
		} finally {
			loading = false;
		}
	}
</script>

<section class="flex flex-col gap-4 rounded-xl border border-gray-200 p-4 dark:border-gray-800">
	<div class="flex items-center justify-between gap-2">
		<div>
			<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
				{$i18n.t('echo.shell.mfa.manage_title')}
			</h3>
			<p class="text-xs text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.shell.mfa.manage_description')}
			</p>
		</div>
		{#if status}
			<Badge tone={status.enabled ? 'success' : 'neutral'}>
				{status.enabled ? $i18n.t('echo.shell.mfa.enabled') : $i18n.t('echo.shell.mfa.disabled')}
			</Badge>
		{/if}
	</div>

	{#if errorMsg}
		<div class="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-800 dark:bg-red-950/50 dark:text-red-300" role="alert">
			{errorMsg}
		</div>
	{/if}

	{#if recoveryCodes.length > 0}
		<MfaRecoveryCodes codes={recoveryCodes} onConfirmed={() => (recoveryCodes = [])} />
	{:else if enrollData}
		<form class="flex flex-col gap-3 rounded-lg border border-gray-200 p-3 dark:border-gray-700" onsubmit={handleConfirmEnroll}>
			{#if enrollData.qr_code}
				<img src={enrollData.qr_code} alt="TOTP QR" class="mx-auto size-40 rounded-md bg-white p-2" />
			{/if}
			{#if enrollData.secret}
				<p class="text-center font-mono text-xs select-all text-gray-700 dark:text-gray-300">
					{enrollData.secret}
				</p>
			{/if}
			<input
		id="echo-lib-components-auth-mfamanagement-1"
		name="echo-lib-components-auth-mfamanagement-1"
				type="text"
				bind:value={confirmCode}
				inputmode="numeric"
				autocomplete="one-time-code"
				placeholder="123456"
				required
				class="w-full rounded-lg border border-gray-300 bg-transparent px-3 py-2 text-center font-mono text-sm tracking-widest outline-none dark:border-gray-700"
			/>
			<div class="flex justify-end gap-2">
				<button
					type="button"
					class="rounded-lg border border-gray-300 px-3 py-1.5 text-xs dark:border-gray-700"
					onclick={() => (enrollData = null)}
				>
					{$i18n.t('echo.shell.common.cancel')}
				</button>
				<button
					type="submit"
					disabled={loading || !confirmCode.trim()}
					class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50 dark:bg-white dark:text-gray-900"
				>
					{$i18n.t('echo.shell.mfa.confirm_enroll')}
				</button>
			</div>
		</form>
	{:else if status?.enabled}
		<div class="flex flex-col gap-2">
			{#if typeof status.recovery_codes_remaining === 'number'}
				<p class="text-xs text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.shell.mfa.remaining_codes', { count: status.recovery_codes_remaining })}
				</p>
			{/if}
			<input
		id="echo-lib-components-auth-mfamanagement-2"
		name="echo-lib-components-auth-mfamanagement-2"
				type="text"
				bind:value={actionCode}
				inputmode="numeric"
				autocomplete="one-time-code"
				placeholder={$i18n.t('echo.shell.mfa.totp_prompt')}
				class="w-full rounded-lg border border-gray-300 bg-transparent px-3 py-2 font-mono text-xs outline-none dark:border-gray-700"
			/>
			<div class="flex flex-wrap gap-2">
				<button
					type="button"
					disabled={loading || !actionCode.trim()}
					class="rounded-lg border border-gray-300 px-3 py-1.5 text-xs font-medium disabled:opacity-50 dark:border-gray-700"
					onclick={handleRegenerateCodes}
				>
					{$i18n.t('echo.shell.mfa.regenerate_codes')}
				</button>
				<button
					type="button"
					disabled={loading || !actionCode.trim()}
					class="rounded-lg border border-amber-400 px-3 py-1.5 text-xs font-medium text-amber-700 disabled:opacity-50 dark:border-amber-700 dark:text-amber-300"
					onclick={handleReplaceAuthenticator}
				>
					{$i18n.t('echo.shell.mfa.replace_authenticator')}
				</button>
			</div>
		</div>
	{:else}
		<button
			type="button"
			disabled={loading}
			class="self-start rounded-lg bg-gray-900 px-4 py-2 text-xs font-medium text-white disabled:opacity-50 dark:bg-white dark:text-gray-900"
			onclick={handleStartEnroll}
		>
			{$i18n.t('echo.shell.mfa.enable_button')}
		</button>
	{/if}
</section>
