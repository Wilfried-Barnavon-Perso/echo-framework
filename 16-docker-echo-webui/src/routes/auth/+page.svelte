<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import { get, type Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { APP_NAME, WEBUI_BASE_URL } from '$lib/constants';
	import { config, user } from '$lib/stores';
	import { getSessionUser, ldapUserSignIn, userSignIn, userSignUp } from '$lib/apis/auths';
	import type { SessionUser } from '$lib/types';
	import { sanitizeRelativeRedirect } from '$lib/utils';
	import MfaChallenge from '$lib/components/auth/MfaChallenge.svelte';
	import SensitiveInput from '$lib/components/common/SensitiveInput.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let mode = $state<'signin' | 'signup' | 'ldap'>('signin');
	let name = $state('');
	let email = $state('');
	let password = $state('');
	let loading = $state(false);
	let errorMsg = $state('');
	let mfaToken = $state('');
	let showMfa = $state(false);

	const oauthProviders = $derived(Object.entries($config?.oauth?.providers ?? {}));
	const allowSignup = $derived($config?.features?.enable_signup !== false);
	const allowLdap = $derived($config?.features?.enable_ldap === true);
	const allowLocalForm = $derived($config?.features?.enable_login_form !== false);

	function resolveTargetPath(): string {
		const fromStorage =
			typeof sessionStorage !== 'undefined' ? sessionStorage.getItem('auth:continue') : null;
		if (fromStorage) {
			sessionStorage.removeItem('auth:continue');
			return sanitizeRelativeRedirect(fromStorage);
		}
		return sanitizeRelativeRedirect(get(page).url.searchParams.get('redirect'));
	}

	async function finalizeSession(session: SessionUser) {
		if (session.token && typeof localStorage !== 'undefined') {
			localStorage.setItem('token', session.token);
		}
		if (session.mfa_required && !session.mfa_verified) {
			mfaToken = session.challenge_token || session.token || '';
			showMfa = true;
			return;
		}
		user.set(session);
		await goto(resolveTargetPath());
	}

	onMount(async () => {
		const url = get(page).url;
		if (url.searchParams.has('mfa')) {
			mfaToken = localStorage.getItem('token') ?? '';
			showMfa = true;
			return;
		}
		const cfg = get(config);
		if (cfg?.features?.auth_trusted_header || cfg?.features?.auth === false) {
			loading = true;
			try {
				const session = await userSignIn('', '');
				await finalizeSession(session);
				return;
			} catch {
				// Fallback formulaire si SSO indisponible
			} finally {
				loading = false;
			}
		}
		if (get(user)) {
			await goto(resolveTargetPath());
		}
	});

	async function handleSubmit(event: SubmitEvent) {
		event.preventDefault();
		loading = true;
		errorMsg = '';
		try {
			let session: SessionUser;
			if (mode === 'signup') {
				session = await userSignUp(name.trim(), email.trim(), password);
			} else if (mode === 'ldap') {
				session = await ldapUserSignIn(email.trim(), password);
			} else {
				session = await userSignIn(email.trim(), password);
			}
			await finalizeSession(session);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.auth.signin_failed');
		} finally {
			loading = false;
		}
	}

	async function handleMfaVerified(res: SessionUser) {
		if (res.token && typeof localStorage !== 'undefined') {
			localStorage.setItem('token', res.token);
		}
		const session = res.id ? res : await getSessionUser(localStorage.getItem('token') ?? '');
		showMfa = false;
		user.set(session);
		await goto(resolveTargetPath());
	}
</script>

<main class="flex min-h-dvh items-center justify-center px-4 py-10">
	<div class="w-full max-w-sm rounded-2xl border border-gray-200 bg-white p-6 shadow-sm dark:border-gray-800 dark:bg-gray-900">
		<div class="mb-6 flex flex-col items-center gap-2 text-center">
			<img src="/static/splash.png" alt={APP_NAME} class="size-12 rounded-xl object-contain" />
			<h1 class="text-lg font-semibold text-gray-900 dark:text-gray-100">{APP_NAME}</h1>
		</div>

		{#if showMfa}
			<MfaChallenge
				token={mfaToken}
				onVerified={handleMfaVerified}
				onCancel={() => {
					showMfa = false;
					mfaToken = '';
				}}
			/>
		{:else}
			{#if errorMsg}
				<div class="mb-4 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-800 dark:bg-red-950/50 dark:text-red-300" role="alert">
					{errorMsg}
				</div>
			{/if}

			{#if allowLocalForm}
				<form class="flex flex-col gap-3" onsubmit={handleSubmit}>
					{#if mode === 'signup'}
						<label class="flex flex-col gap-1 text-xs font-medium">
							<span>{$i18n.t('echo.shell.auth.name')}</span>
							<input
		id="echo-routes-auth-page-1"
		name="echo-routes-auth-page-1"
								type="text"
								bind:value={name}
								required
								autocomplete="name"
								class="rounded-lg border border-gray-200 bg-transparent px-3 py-2 text-sm outline-none focus:border-gray-400 dark:border-gray-700"
							/>
						</label>
					{/if}
					<label class="flex flex-col gap-1 text-xs font-medium">
						<span>{mode === 'ldap' ? $i18n.t('echo.shell.auth.username') : $i18n.t('echo.shell.auth.email')}</span>
						<input
		id="echo-routes-auth-page-2"
		name="echo-routes-auth-page-2"
							type={mode === 'ldap' ? 'text' : 'email'}
							bind:value={email}
							required
							autocomplete="username"
							class="rounded-lg border border-gray-200 bg-transparent px-3 py-2 text-sm outline-none focus:border-gray-400 dark:border-gray-700"
						/>
					</label>
					<label class="flex flex-col gap-1 text-xs font-medium">
						<span>{$i18n.t('echo.shell.auth.password')}</span>
						<SensitiveInput bind:value={password} required autocomplete={mode === 'signup' ? 'new-password' : 'current-password'} />
					</label>
					<button
						type="submit"
						disabled={loading}
						class="mt-2 w-full rounded-lg bg-gray-900 py-2 text-sm font-medium text-white transition hover:bg-gray-800 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-100"
					>
						{#if loading}
							{$i18n.t('echo.shell.common.loading')}
						{:else if mode === 'signup'}
							{$i18n.t('echo.shell.auth.signup_button')}
						{:else}
							{$i18n.t('echo.shell.auth.signin_button')}
						{/if}
					</button>
				</form>
			{/if}

			{#if oauthProviders.length > 0}
				<div class="mt-4 flex flex-col gap-2">
					{#each oauthProviders as [provider, label] (provider)}
						<a
							href={`${WEBUI_BASE_URL}/oauth/${encodeURIComponent(provider)}/login`}
							class="w-full rounded-lg border border-gray-200 py-2 text-center text-xs font-medium hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
						>
							{$i18n.t('echo.shell.auth.continue_with', { provider: label || provider })}
						</a>
					{/each}
				</div>
			{/if}

			<div class="mt-4 flex items-center justify-center gap-4 text-xs text-gray-500 dark:text-gray-400">
				{#if allowSignup}
					<button type="button" class="hover:underline" onclick={() => (mode = mode === 'signup' ? 'signin' : 'signup')}>
						{mode === 'signup' ? $i18n.t('echo.shell.auth.switch_signin') : $i18n.t('echo.shell.auth.switch_signup')}
					</button>
				{/if}
				{#if allowLdap}
					<button type="button" class="hover:underline" onclick={() => (mode = mode === 'ldap' ? 'signin' : 'ldap')}>
						{mode === 'ldap' ? $i18n.t('echo.shell.auth.switch_signin') : 'LDAP'}
					</button>
				{/if}
			</div>
		{/if}
	</div>
</main>
